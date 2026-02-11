#!/usr/bin/env bash
# test.sh
#
# Usage:
#   ./test.sh              Run live job discovery pipeline (needs .env)
#   ./test.sh --test-slack Send test notifications to all Slack webhooks

set -euo pipefail

MODE="${1:---live}"

if [[ "$MODE" != "--live" && "$MODE" != "--test-slack" ]]; then
    echo "Usage: $0 [--live|--test-slack]"
    exit 1
fi

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

if [[ ! -f .env ]]; then
    echo "ERROR: .env not found. Copy .env.example → .env and fill in credentials."
    exit 1
fi

echo "Mode : $MODE"
echo "Dir  : $SCRIPT_DIR"
echo ""

# ═════════════════════════════════════════════════════════════════════════
# TEST-SLACK MODE
# ═════════════════════════════════════════════════════════════════════════

if [[ "$MODE" == "--test-slack" ]]; then
    echo "Sending test notifications to all Slack webhooks..."
    echo "───────────────────────────────────────"
    echo ""

    python3 - "$SCRIPT_DIR" <<'SLACK_EOF'
import asyncio, sys
from dotenv import load_dotenv
load_dotenv(f"{sys.argv[1]}/.env")

from config import get_settings
from slack.notifier import SlackNotifier

FAKE_JOB = {
    "title": "🧪 TEST: Senior Python AI/ML Engineer",
    "description": "We need a senior Python developer with experience in NLP, LLMs, and RAG pipelines to build an AI-powered document analysis platform.",
    "skills": [{"name": "Python"}, {"name": "NLP"}, {"name": "LLM"}, {"name": "RAG"}, {"name": "FastAPI"}],
    "category": "AI & Machine Learning",
    "budget": {"hourly": {"min": 60, "max": 100}},
    "client_info": {"total_feedback": 4.9, "total_spent": 85000, "total_hires": 45, "country": "US"},
    "upwork_id": "test-001",
}

FAKE_EVALUATION = {
    "is_match": True,
    "reasoning": "Excellent match — the freelancer has deep NLP, LLM, and RAG experience with Python and FastAPI. Client is high-quality with strong spend history.",
    "matched_skills": ["Python", "NLP", "LLM", "RAG", "FastAPI"],
    "missing_skills": [],
    "suggested_rate": 75.0,
}

FAKE_COVER_LETTER = (
    "Hi! I'm excited about your AI-powered document analysis platform. "
    "I have 8+ years building production NLP/LLM systems including RAG pipelines "
    "with FastAPI backends. My recent work includes semantic search engines and "
    "document extraction services processing 100K+ docs/day. "
    "I'd love to discuss your architecture needs — happy to share relevant examples."
)

async def main():
    settings = get_settings()
    notifier = SlackNotifier(settings)

    results = {}

    print("  📬 Sending job match notification...")
    results["job_match"] = await notifier.notify_job_match(
        job=FAKE_JOB,
        evaluation=FAKE_EVALUATION,
        cover_letter=FAKE_COVER_LETTER,
        job_url="https://www.upwork.com/jobs/~test001",
    )

    print("  💬 Sending new message notification...")
    results["new_message"] = await notifier.notify_new_message(
        sender="Sarah Chen (TechCorp Inc.)",
        content="Hi! Thanks for your proposal. Are you available for a quick call tomorrow to discuss the project scope?",
        thread_url="https://www.upwork.com/messages/rooms/test123",
    )

    print("  📋 Sending contract update notification...")
    results["contract_update"] = await notifier.notify_contract_update(
        contract_id="contract-test-456",
        client_name="TechCorp Inc.",
        status="active",
        total_earned=2400.00,
    )

    print("  🎉 Sending offer received notification...")
    results["offer_received"] = await notifier.notify_offer_received(
        client_name="DataFlow Systems",
        job_title="Lead ML Engineer - RAG Pipeline",
        rate=85.0,
        offer_url="https://www.upwork.com/offers/test789",
    )

    print("  ⏱️  Sending work diary notification...")
    results["work_diary"] = await notifier.notify_work_diary(
        contract_id="contract-test-456",
        hours_today=6.5,
        screenshots_count=39,
    )

    await notifier.close()

    print("")
    print("══════════════════════════════════════")
    print("  Results")
    print("══════════════════════════════════════")
    all_ok = True
    for name, ok in results.items():
        status = "✅" if ok else "❌"
        print(f"  {status} {name}")
        if not ok:
            all_ok = False

    if all_ok:
        print("\n  All notifications sent successfully!")
    else:
        print("\n  ⚠  Some notifications failed — check webhook URLs in .env")
        sys.exit(1)

asyncio.run(main())
SLACK_EOF

    EXIT_CODE=$?
    echo ""
    if [[ $EXIT_CODE -eq 0 ]]; then
        echo "═══════════════════"
        echo "  SLACK TEST DONE"
        echo "═══════════════════"
    else
        echo "═══════════════════"
        echo "  SLACK TEST FAILED ❌"
        echo "═══════════════════"
    fi
    exit $EXIT_CODE
fi

# ═════════════════════════════════════════════════════════════════════════
# LIVE MODE
# ═════════════════════════════════════════════════════════════════════════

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
