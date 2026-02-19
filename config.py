# config.py
"""
Configuration – Architecture Document Section 8.

All configuration is managed through environment variables.
Uses pydantic-settings for type-safe validation at startup.

The freelancer profile is defined here in config — NOT stored in the DB
and NOT fetched from Upwork.  The profile fields are embedded directly
into the Gemini prompt so the LLM can evaluate jobs against them.

Gemini rate limits are configured for the **free tier** of
Gemini 2.5 Flash-Lite (as of the Dec 2025 update):
  - 15 RPM  (requests per minute)
  - 250,000 TPM  (tokens per minute, input)
  - 4,000 RPD  (requests per day)
"""

from __future__ import annotations

import json
from typing import Any

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Application settings loaded from environment / .env file."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    # --- Upwork API (Section 3.1) ---
    upwork_client_id: str
    upwork_client_secret: str
    upwork_access_token: str
    upwork_refresh_token: str
    upwork_tenant_id: str = ""
    upwork_freelancer_id: str = ""

    # --- Google Gemini (Section 4.3) ---
    gemini_api_key: str

    # --- Database (Section 5) ---
    database_url: str  # Supabase connection string; auto-converted to psycopg async

    @field_validator("database_url")
    @classmethod
    def _force_psycopg(cls, v: str) -> str:
        """Accept any PostgreSQL URL and ensure it uses the psycopg3 async driver."""
        # Strip existing driver specs
        for prefix in ("postgresql+asyncpg://", "postgresql+psycopg2://", "postgresql+psycopg://", "postgres://"):
            if v.startswith(prefix):
                v = "postgresql+psycopg://" + v[len(prefix):]
                return v
        if v.startswith("postgresql://"):
            v = "postgresql+psycopg://" + v[len("postgresql://"):]
        return v

    # --- Slack Webhooks (Section 6.1) ---
    slack_webhook_jobs: str
    slack_webhook_messages: str
    slack_webhook_contracts: str
    slack_webhook_offers: str
    slack_webhook_activity: str

    # --- Upwork API constants (from Upwork docs) ---
    upwork_graphql_url: str = "https://api.upwork.com/graphql"
    upwork_token_url: str = "https://www.upwork.com/api/v3/oauth2/token"
    upwork_rate_limit_rpm: int = 300
    upwork_rate_limit_rpd: int = 4000  # 4K requests/day limit

    # --- AI model config ---
    # Default model: gemma-3-27b-it (free tier, 14.4K RPD, 30 RPM)
    # Alternative: gemini-2.5-flash-lite (free tier, 20 RPD, 10 RPM)
    gemini_model: str = "gemma-3-27b-it"
    gemini_temperature: float = 1.0
    gemini_use_batch: bool = Field(
        default=False,
        description="Use Batch API (50% cheaper, needs Tier 1+). False = real-time sequential.",
    )
    gemini_rpm: int = Field(
        default=29,
        description="Real-time requests per minute (Gemma 3 27B free tier: 30 RPM).",
    )

    # --- Gemini Batch API rate limits (separate from standard API) ---
    # See: https://ai.google.dev/gemini-api/docs/rate-limits#batch-mode
    # Concurrent batch requests: 100 (hard limit, all tiers)
    # Enqueued tokens per model: varies by tier
    #   Free / Tier 1 Flash-Lite 2.5: 10,000,000
    #   Tier 2 Flash-Lite 2.5: 500,000,000
    #   Tier 3 Flash-Lite 2.5: 1,000,000,000
    gemini_batch_enqueued_tokens: int = Field(
        default=10_000_000,
        description="Max enqueued tokens across all active batch jobs for this model",
    )

    # --- Freelancer Profile (provided in prompt, not from DB/Upwork) ---
    # The profile is embedded into the Gemini evaluation prompt so the LLM
    # can make a binary match decision against each job posting.
    profile_name: str = Field(
        default="",
        description="Freelancer's full name for proposal sign-off",
    )
    profile_title: str = Field(
        default="",
        description="Professional title, e.g. 'AI & Full-Stack Engineer'",
    )
    profile_tagline: str = Field(
        default="",
        description="Short tagline for sign-off, e.g. 'RAG • NLP • Data Pipelines • Claude/OpenAI'",
    )
    profile_skills: str = Field(
        default="[]",
        description='JSON array of skills, e.g. \'["Python", "FastAPI", "PostgreSQL"]\'',
    )
    profile_categories: str = Field(
        default="[]",
        description='JSON array of job categories, e.g. \'["Web Development", "Backend"]\'',
    )
    profile_hourly_rate: float = Field(
        default=50.0,
        ge=0,
        description="Desired hourly rate in USD",
    )
    profile_bio: str = Field(
        default="",
        description="Professional overview / bio text for LLM context",
    )
    profile_search_keywords: str = Field(
        default="[]",
        description='JSON array of Upwork search keywords, e.g. \'["python backend", "api development"]\'',
    )

    # ── Derived profile helpers ──────────────────────────────────────────

    def get_profile_dict(self) -> dict[str, Any]:
        """
        Return the profile as a plain dict ready for prompt embedding.

        Parses the JSON string fields into Python lists.
        """
        return {
            "name": self.profile_name,
            "title": self.profile_title,
            "tagline": self.profile_tagline,
            "skills": json.loads(self.profile_skills),
            "categories": json.loads(self.profile_categories),
            "hourly_rate": self.profile_hourly_rate,
            "bio": self.profile_bio,
            "search_keywords": json.loads(self.profile_search_keywords),
        }

    def get_search_keywords(self) -> list[str]:
        """Return parsed search keywords list."""
        return json.loads(self.profile_search_keywords)


def get_settings() -> Settings:
    """Instantiate and return validated settings. Fails fast on missing vars."""
    return Settings()  # type: ignore[call-arg]
