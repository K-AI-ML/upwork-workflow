#!/usr/bin/env bash
# test.sh
#
# Usage:
#   ./test.sh --dry-run    Mock all external services, temp SQLite DB, auto-cleanup
#   ./test.sh --live       Run against real Upwork/Gemini/Slack (needs .env)

set -euo pipefail

MODE="${1:---dry-run}"

if [[ "$MODE" != "--dry-run" && "$MODE" != "--live" ]]; then
    echo "Usage: $0 [--dry-run|--live]"
    exit 1
fi

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

echo "Mode : $MODE"
echo "Dir  : $SCRIPT_DIR"
echo ""

check_dep() {
    python3 -c "import $1" 2>/dev/null || {
        echo "Missing: $1 — pip install $2"
        exit 1
    }
}

if [[ "$MODE" == "--dry-run" ]]; then
    check_dep aiosqlite aiosqlite
    check_dep pydantic pydantic
    check_dep sqlalchemy sqlalchemy
fi

# ═════════════════════════════════════════════════════════════════════════
# LIVE MODE
# ═════════════════════════════════════════════════════════════════════════

if [[ "$MODE" == "--live" ]]; then
    if [[ ! -f .env ]]; then
        echo "ERROR: .env not found. Copy .env.example → .env and fill in credentials."
        exit 1
    fi

    echo "Running live job discovery pipeline..."
    echo "───────────────────────────────────────"
    echo ""

    python3 <<'LIVE_EOF'
import asyncio, sys

from config import get_settings
from db.client import Database
from upwork.client import UpworkClient
from ai.evaluator import JobEvaluator
from ai.drafter import ProposalDrafter
from ai.rate_limiter import BatchRateLimiter
from slack.notifier import SlackNotifier
from pipelines.job_discovery import run_job_discovery

async def main():
    settings = get_settings()
    db = Database(settings)
    upwork = UpworkClient(settings)
    limiter = BatchRateLimiter(settings)
    evaluator = JobEvaluator(settings, limiter)
    drafter = ProposalDrafter(settings, limiter)
    notifier = SlackNotifier(settings)

    try:
        await db.create_tables()
        stats = await run_job_discovery(
            settings=settings, upwork=upwork, db=db,
            evaluator=evaluator, drafter=drafter, notifier=notifier,
        )
        print()
        print("══ Pipeline Results ══")
        for k, v in stats.items():
            print(f"  {k}: {v}")
        print()
        if stats.get("errors", 0) > 0:
            print("⚠  Completed with errors")
            sys.exit(1)
        else:
            print("✅ Pipeline completed successfully")
    finally:
        await upwork.close()
        await notifier.close()
        await db.close()

asyncio.run(main())
LIVE_EOF

    exit $?
fi

# ═════════════════════════════════════════════════════════════════════════
# DRY-RUN MODE
# ═════════════════════════════════════════════════════════════════════════

TEMP_DB=$(mktemp /tmp/dryrun_XXXXXX.sqlite3)
trap 'rm -f "$TEMP_DB"; echo ""; echo "Cleaned up: $TEMP_DB"' EXIT

echo "Dry-run — all external services mocked"
echo "Temp DB : $TEMP_DB"
echo "───────────────────────────────────────"
echo ""

python3 - "$TEMP_DB" <<'DRYRUN_EOF'
import asyncio, json, os, sys, uuid
from datetime import datetime, timezone
from unittest.mock import AsyncMock

TEMP_DB = sys.argv[1]

# ── Fake data ────────────────────────────────────────────────────────────

FAKE_JOBS = [
    {
        "upwork_id": "job-001",
        "title": "Build a FastAPI REST service",
        "description": "Python developer needed for REST API with FastAPI and PostgreSQL.",
        "skills": [{"id": "s1", "name": "Python"}, {"id": "s2", "name": "FastAPI"}, {"id": "s3", "name": "PostgreSQL"}],
        "category": "Web Development",
        "budget": {"hourly": {"min": 40, "max": 80}},
        "client_info": {"total_feedback": 4.8, "total_spent": 15000, "total_hires": 12, "country": "US"},
        "status": "new",
    },
    {
        "upwork_id": "job-002",
        "title": "WordPress theme customization",
        "description": "Need a WordPress developer. PHP and CSS required.",
        "skills": [{"id": "s4", "name": "WordPress"}, {"id": "s5", "name": "PHP"}, {"id": "s6", "name": "CSS"}],
        "category": "CMS Development",
        "budget": {"fixed": {"amount": 200, "currency": "USD"}},
        "client_info": {"total_feedback": 3.2, "total_spent": 500, "total_hires": 2, "country": "India"},
        "status": "new",
    },
    {
        "upwork_id": "job-003",
        "title": "Python async data pipeline",
        "description": "ETL pipeline with asyncio, SQLAlchemy, and PostgreSQL.",
        "skills": [{"id": "s1", "name": "Python"}, {"id": "s7", "name": "SQLAlchemy"}, {"id": "s3", "name": "PostgreSQL"}],
        "category": "Data Engineering",
        "budget": {"hourly": {"min": 50, "max": 100}},
        "client_info": {"total_feedback": 4.9, "total_spent": 50000, "total_hires": 30, "country": "UK"},
        "status": "new",
    },
]

FAKE_EVALS = {
    "job-001": {"is_match": True,  "reasoning": "Strong match — FastAPI, Python, PostgreSQL.", "matched_skills": ["Python", "FastAPI", "PostgreSQL"], "missing_skills": [], "suggested_rate": 60.0},
    "job-002": {"is_match": False, "reasoning": "No overlap — WordPress/PHP/CSS.", "matched_skills": [], "missing_skills": ["WordPress", "PHP", "CSS"], "suggested_rate": 0.0},
    "job-003": {"is_match": True,  "reasoning": "Excellent — Python, SQLAlchemy, PostgreSQL.", "matched_skills": ["Python", "SQLAlchemy", "PostgreSQL"], "missing_skills": [], "suggested_rate": 65.0},
}

FAKE_DRAFTS = {
    "job-001": {"cover_letter": "I have 8+ years building production FastAPI REST APIs.", "proposed_rate": 60.0, "key_selling_points": ["FastAPI", "PostgreSQL", "async"], "estimated_duration": "2-3 weeks"},
    "job-003": {"cover_letter": "Deep asyncio and SQLAlchemy experience for your ETL pipeline.", "proposed_rate": 65.0, "key_selling_points": ["ETL", "asyncio", "SQLAlchemy"], "estimated_duration": "3-4 weeks"},
}

# ── Imports ───────────────────────────────────────────────────────────────

from ai.schemas import JobEvaluation, ProposalDraft
from config import Settings
import pipelines.job_discovery as pipeline_mod

# ── Mock builders ────────────────────────────────────────────────────────

def mock_evaluator():
    ev = AsyncMock()
    async def evaluate_batch(jobs, profile):
        print(f"  [MOCK GEMINI] Evaluating {len(jobs)} jobs...")
        results = {}
        for j in jobs:
            uid = j["upwork_id"]
            data = FAKE_EVALS.get(uid)
            if data:
                results[uid] = JobEvaluation(**data)
                tag = "✅ MATCH" if data["is_match"] else "❌ SKIP "
                print(f"    {tag}  {j['title']}")
        return results
    ev.evaluate_batch = evaluate_batch
    return ev

def mock_drafter():
    dr = AsyncMock()
    async def draft_batch(matched_jobs, evaluations, profile):
        print(f"  [MOCK GEMINI] Drafting {len(matched_jobs)} proposals...")
        results = {}
        for j in matched_jobs:
            uid = j["upwork_id"]
            data = FAKE_DRAFTS.get(uid)
            if data:
                results[uid] = ProposalDraft(**data)
                print(f"    📝 {j['title']}")
        return results
    dr.draft_batch = draft_batch
    return dr

def mock_notifier():
    n = AsyncMock()
    async def notify(job, evaluation, cover_letter, job_url=None):
        print(f"  [MOCK SLACK] Notified: {job['title']}")
        return True
    n.notify_job_match = notify
    n.close = AsyncMock()
    return n

def mock_fetch():
    async def fetch(client, search_keywords):
        print(f"  [MOCK UPWORK] Search: {search_keywords}")
        print(f"  [MOCK UPWORK] Found {len(FAKE_JOBS)} jobs")
        return FAKE_JOBS
    return fetch

# ── SQLite tables ────────────────────────────────────────────────────────

from sqlalchemy import Table, Column, MetaData, String, Text, Boolean, Float, JSON, DateTime
from sqlalchemy.ext.asyncio import create_async_engine, AsyncSession, async_sessionmaker

meta = MetaData()

jobs_t = Table("jobs", meta,
    Column("id", String(36), primary_key=True),
    Column("upwork_id", String(100), unique=True, nullable=False),
    Column("title", Text, default=""), Column("description", Text, default=""),
    Column("skills", JSON), Column("category", String(200), default=""),
    Column("budget", JSON), Column("client_info", JSON),
    Column("is_match", Boolean, nullable=True), Column("evaluation", JSON, nullable=True),
    Column("status", String(50), default="new"), Column("created_at", DateTime),
)

proposals_t = Table("proposals", meta,
    Column("id", String(36), primary_key=True),
    Column("job_id", String(36)), Column("cover_letter", Text, default=""),
    Column("proposed_rate", Float, nullable=True),
    Column("status", String(50), default="draft"), Column("created_at", DateTime),
)

# ── Mock Repository ──────────────────────────────────────────────────────

class MockRepo:
    def __init__(self, session):
        self._s = session

    async def upsert_jobs(self, jobs_data):
        inserted = []
        for jd in jobs_data:
            r = await self._s.execute(jobs_t.select().where(jobs_t.c.upwork_id == jd["upwork_id"]))
            if r.fetchone():
                continue
            jid = str(uuid.uuid4())
            await self._s.execute(jobs_t.insert().values(
                id=jid, upwork_id=jd["upwork_id"], title=jd.get("title", ""),
                description=jd.get("description", ""), skills=json.dumps(jd.get("skills", [])),
                category=jd.get("category", ""), budget=json.dumps(jd.get("budget", {})),
                client_info=json.dumps(jd.get("client_info", {})), status="new",
                created_at=datetime.now(timezone.utc),
            ))
            class J: pass
            j = J()
            j.id = jid; j.upwork_id = jd["upwork_id"]; j.title = jd.get("title", "")
            j.description = jd.get("description", ""); j.skills = jd.get("skills", [])
            j.category = jd.get("category", ""); j.budget = jd.get("budget", {})
            j.client_info = jd.get("client_info", {}); j.status = "new"
            inserted.append(j)
        await self._s.flush()
        return inserted

    async def update_job_evaluation(self, job_id, is_match, evaluation, status):
        await self._s.execute(jobs_t.update().where(jobs_t.c.id == job_id).values(
            is_match=is_match, evaluation=json.dumps(evaluation), status=status,
        ))

    async def create_proposal(self, job_id, cover_letter, proposed_rate):
        await self._s.execute(proposals_t.insert().values(
            id=str(uuid.uuid4()), job_id=job_id, cover_letter=cover_letter,
            proposed_rate=proposed_rate, status="draft", created_at=datetime.now(timezone.utc),
        ))

# ── Run ──────────────────────────────────────────────────────────────────

async def main():
    print("══════════════════════════════════════")
    print("  DRY RUN — Job Discovery Pipeline")
    print("══════════════════════════════════════")
    print()

    engine = create_async_engine(f"sqlite+aiosqlite:///{TEMP_DB}", echo=False)
    sf = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)

    async with engine.begin() as conn:
        await conn.run_sync(meta.create_all)
    print("  SQLite tables created")

    os.environ.update({
        "UPWORK_CLIENT_ID": "fake", "UPWORK_CLIENT_SECRET": "fake",
        "UPWORK_ACCESS_TOKEN": "fake", "UPWORK_REFRESH_TOKEN": "fake",
        "GEMINI_API_KEY": "fake",
        "DATABASE_URL": f"sqlite+aiosqlite:///{TEMP_DB}",
        "SLACK_WEBHOOK_JOBS": "https://hooks.slack.com/services/F/F/F",
        "SLACK_WEBHOOK_MESSAGES": "https://hooks.slack.com/services/F/F/F",
        "SLACK_WEBHOOK_CONTRACTS": "https://hooks.slack.com/services/F/F/F",
        "SLACK_WEBHOOK_OFFERS": "https://hooks.slack.com/services/F/F/F",
        "SLACK_WEBHOOK_ACTIVITY": "https://hooks.slack.com/services/F/F/F",
        "PROFILE_SKILLS": '["Python","FastAPI","PostgreSQL","SQLAlchemy","asyncio"]',
        "PROFILE_CATEGORIES": '["Web Development","Backend Development"]',
        "PROFILE_HOURLY_RATE": "50.0",
        "PROFILE_BIO": "Senior Python backend engineer.",
        "PROFILE_SEARCH_KEYWORDS": '["python backend","fastapi"]',
    })
    settings = Settings()
    skills = json.loads(settings.profile_skills)
    print(f"  Profile: {len(skills)} skills, ${settings.profile_hourly_rate}/hr")
    print()

    # Monkey-patch pipeline to use mocks
    orig_repo = pipeline_mod.Repository
    orig_fetch = pipeline_mod.fetch_jobs
    pipeline_mod.Repository = MockRepo
    pipeline_mod.fetch_jobs = mock_fetch()

    class MockDB:
        def session(self):
            return sf()

    try:
        stats = await pipeline_mod.run_job_discovery(
            settings=settings, upwork=AsyncMock(), db=MockDB(),
            evaluator=mock_evaluator(), drafter=mock_drafter(), notifier=mock_notifier(),
        )

        print()
        print("══════════════════════════════════════")
        print("  Results")
        print("══════════════════════════════════════")
        for k, v in stats.items():
            print(f"  {k}: {v}")

        async with sf() as s:
            rows = (await s.execute(jobs_t.select())).fetchall()
            props = (await s.execute(proposals_t.select())).fetchall()
        print(f"  db_jobs: {len(rows)}")
        print(f"  db_proposals: {len(props)}")

        ok = True
        if stats.get("errors", 0) > 0:
            print("\n⚠  Errors reported"); ok = False
        if stats.get("matched", 0) != 2:
            print(f"\n⚠  Expected 2 matches, got {stats.get('matched', 0)}"); ok = False
        if stats.get("proposals_drafted", 0) != 2:
            print(f"\n⚠  Expected 2 drafts, got {stats.get('proposals_drafted', 0)}"); ok = False
        if len(props) != 2:
            print(f"\n⚠  Expected 2 proposals in DB, got {len(props)}"); ok = False

        if ok:
            print("\n✅ All assertions passed")
        else:
            sys.exit(1)

    finally:
        pipeline_mod.Repository = orig_repo
        pipeline_mod.fetch_jobs = orig_fetch
        await engine.dispose()

asyncio.run(main())
DRYRUN_EOF

EXIT_CODE=$?

echo ""
if [[ $EXIT_CODE -eq 0 ]]; then
    echo "═══════════════════"
    echo "  TESTS PASSED ✅"
    echo "═══════════════════"
else
    echo "═══════════════════"
    echo "  TEST FAILED ❌"
    echo "═══════════════════"
fi

exit $EXIT_CODE