# upwork/client.py
"""
Upwork GraphQL Client – Architecture Document Section 3.

Handles:
  - OAuth 2.0 token management with automatic refresh (Section 3.1)
  - GraphQL request execution against https://api.upwork.com/graphql
  - Rate limit awareness (300 req/min per IP from Upwork docs)
  - X-Upwork-API-TenantId header (from Upwork docs)
  - GraphQL error handling (200 OK with error arrays)
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from typing import Any

import httpx
from sqlalchemy import func
from tenacity import retry, retry_if_exception_type, stop_after_attempt, wait_exponential

from config import Settings
from log import get_logger

log = get_logger(__name__)


class UpworkAuthError(Exception):
    """Raised when token refresh fails permanently."""


class UpworkRateLimitError(Exception):
    """Raised when Upwork returns HTTP 429."""


class UpworkGraphQLError(Exception):
    """Raised when GraphQL response contains errors."""

    def __init__(self, errors: list[dict[str, Any]]) -> None:
        self.errors = errors
        super().__init__(f"GraphQL errors: {errors}")


class UpworkClient:
    """
    Async Upwork GraphQL client with OAuth2 token management.

    Architecture Section 3:
      - Endpoint: https://api.upwork.com/graphql
      - Auth: OAuth 2.0 with refresh token grant
      - Rate limit: 300 requests/min per IP
      - Tokens persisted to DB so refresh tokens survive container restarts
    """

    def __init__(self, settings: Settings, db=None) -> None:
        self._settings = settings
        self._access_token = settings.upwork_access_token
        self._refresh_token = settings.upwork_refresh_token
        self._db = db  # Optional Database instance for token persistence
        self._token_expires_at: datetime | None = None
        self._http = httpx.AsyncClient(
            timeout=httpx.Timeout(30.0, connect=10.0),
            limits=httpx.Limits(max_connections=10),
            headers={"User-Agent": "UpworkWorkflow/1.0"},
        )
        # Simple in-memory rate limiter: track request timestamps
        self._request_times: list[float] = []
        self._rate_limit = settings.upwork_rate_limit_rpm
        # Daily request counter (resets on new UTC day)
        self._daily_request_count: int = 0
        self._daily_request_date: str = ""
        self._daily_request_limit: int = settings.upwork_rate_limit_rpd

    async def close(self) -> None:
        """Close the underlying HTTP client."""
        await self._http.aclose()

    async def load_tokens_from_db(self) -> None:
        """Load persisted tokens from DB, falling back to env vars."""
        if not self._db:
            return
        try:
            from sqlalchemy import select
            from db.models import KeyValue

            async with self._db.session() as session:
                result = await session.execute(
                    select(KeyValue).where(KeyValue.key == "upwork_refresh_token")
                )
                row = result.scalar_one_or_none()
                if row:
                    self._refresh_token = row.value
                    log.info("upwork_tokens_loaded_from_db")

                result = await session.execute(
                    select(KeyValue).where(KeyValue.key == "upwork_access_token")
                )
                row = result.scalar_one_or_none()
                if row:
                    self._access_token = row.value
        except Exception:
            log.warning("upwork_tokens_db_load_failed_using_env")

    async def _persist_tokens(self) -> None:
        """Save current tokens to DB for persistence across restarts."""
        if not self._db:
            return
        try:
            from sqlalchemy.dialects.postgresql import insert
            from db.models import KeyValue

            async with self._db.session() as session:
                for key, value in [
                    ("upwork_access_token", self._access_token),
                    ("upwork_refresh_token", self._refresh_token),
                ]:
                    stmt = insert(KeyValue).values(key=key, value=value)
                    stmt = stmt.on_conflict_do_update(
                        index_elements=["key"],
                        set_={"value": value, "updated_at": func.now()},
                    )
                    await session.execute(stmt)
                await session.commit()
            log.info("upwork_tokens_persisted_to_db")
        except Exception:
            log.warning("upwork_tokens_persist_failed")

    # ── Token Management ─────────────────────────────────────────────────

    async def _ensure_token(self) -> None:
        """Refresh the access token if expired or about to expire.

        On first call we assume the token from config is still valid and
        skip the refresh.  It will be refreshed on the next call after the
        estimated expiry, or reactively when a 401 is received.
        """
        if self._token_expires_at is None:
            # First call — trust the token from .env; assume it's valid
            # for 1 hour.  A 401 during execute() will trigger a retry
            # which will come back here after we reset _token_expires_at.
            self._token_expires_at = datetime.now(timezone.utc) + timedelta(hours=1)
            return

        if datetime.now(timezone.utc) < (
            self._token_expires_at - timedelta(minutes=5)
        ):
            return  # Token still valid

        log.info("upwork_token_refresh_start")
        try:
            response = await self._http.post(
                self._settings.upwork_token_url,
                data={
                    "grant_type": "refresh_token",
                    "refresh_token": self._refresh_token,
                    "client_id": self._settings.upwork_client_id,
                    "client_secret": self._settings.upwork_client_secret,
                },
                headers={"Content-Type": "application/x-www-form-urlencoded"},
            )
            response.raise_for_status()
            token_data = response.json()

            self._access_token = token_data["access_token"]
            self._refresh_token = token_data.get("refresh_token", self._refresh_token)
            expires_in = token_data.get("expires_in", 3600)
            self._token_expires_at = datetime.now(timezone.utc) + timedelta(seconds=expires_in)

            log.info(
                "upwork_token_refreshed",
                expires_in=expires_in,
                expires_at=self._token_expires_at.isoformat(),
            )
            await self._persist_tokens()
        except httpx.HTTPStatusError as exc:
            log.error("upwork_token_refresh_failed", status=exc.response.status_code)
            raise UpworkAuthError(f"Token refresh failed: {exc.response.status_code}") from exc

    # ── Rate Limiting ────────────────────────────────────────────────────

    async def _wait_for_rate_limit(self) -> None:
        """Sliding-window RPM limiter + daily request cap."""
        # Daily limit check
        today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        if today != self._daily_request_date:
            self._daily_request_count = 0
            self._daily_request_date = today
        if self._daily_request_count >= self._daily_request_limit:
            log.error(
                "upwork_daily_limit_reached",
                count=self._daily_request_count,
                limit=self._daily_request_limit,
            )
            raise UpworkRateLimitError(
                f"Daily request limit reached: {self._daily_request_count}/{self._daily_request_limit}"
            )
        self._daily_request_count += 1

        # Per-minute sliding window
        now = asyncio.get_event_loop().time()
        window_start = now - 60.0

        # Purge old entries
        self._request_times = [t for t in self._request_times if t > window_start]

        if len(self._request_times) >= self._rate_limit:
            sleep_time = 60.0 - (now - self._request_times[0])
            if sleep_time > 0:
                log.warning("upwork_rate_limit_throttle", sleep_seconds=round(sleep_time, 1))
                await asyncio.sleep(sleep_time)

        self._request_times.append(asyncio.get_event_loop().time())

    # ── GraphQL Execution ────────────────────────────────────────────────

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=1, min=2, max=30),
        retry=retry_if_exception_type(UpworkRateLimitError),
        reraise=True,
    )
    async def execute(
        self,
        query: str,
        variables: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """
        Execute a GraphQL query/mutation against Upwork.

        Handles:
          - Token refresh before each request
          - Rate limiting
          - HTTP 429 retry
          - GraphQL-level error detection (200 OK with error array)

        Returns the 'data' portion of the GraphQL response.
        """
        await self._ensure_token()
        await self._wait_for_rate_limit()

        headers: dict[str, str] = {
            "Authorization": f"Bearer {self._access_token}",
            "Content-Type": "application/json",
        }
        if self._settings.upwork_tenant_id:
            headers["X-Upwork-API-TenantId"] = self._settings.upwork_tenant_id

        payload: dict[str, Any] = {"query": query}
        if variables:
            payload["variables"] = variables

        log.debug("upwork_graphql_request", query_preview=query[:100])

        response = await self._http.post(
            self._settings.upwork_graphql_url,
            json=payload,
            headers=headers,
        )

        # HTTP 401 – token expired; force refresh and let tenacity retry
        if response.status_code == 401:
            log.warning("upwork_token_expired_401")
            self._token_expires_at = datetime.now(timezone.utc) - timedelta(hours=1)
            await self._ensure_token()
            raise UpworkRateLimitError("HTTP 401 — token refreshed, retrying")

        # HTTP 429 – rate limited by Upwork
        if response.status_code == 429:
            log.warning("upwork_rate_limited_429")
            raise UpworkRateLimitError("HTTP 429 from Upwork")

        response.raise_for_status()
        result = response.json()

        # GraphQL errors are returned inside a 200 response
        if "errors" in result and result["errors"]:
            raise UpworkGraphQLError(result["errors"])

        return result.get("data", {})
