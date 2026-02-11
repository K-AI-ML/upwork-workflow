# Upwork Workflow Automation

**Python microservice** that automates the Upwork freelancing workflow: discovers jobs via GraphQL API, evaluates alignment using Google Gemma/Gemini AI, drafts tailored proposals, and delivers everything through Slack notifications.

## Architecture

```
Scheduler / cron / manual run
    ↓
Upwork GraphQL API  →  Fetch job postings (10 per keyword)
    ↓
PostgreSQL (Supabase)  →  Deduplicate + recover pending jobs
    ↓
Gemma 3 27B / Gemini  →  Evaluate alignment (binary is_match)
    ↓
PostgreSQL (Supabase)  →  Store evaluations
    ↓
Gemma 3 27B / Gemini  →  Draft proposals for matched jobs
    ↓
PostgreSQL (Supabase)  →  Store proposals
    ↓
Slack Webhooks  →  Notify with job details + draft proposal
```

## Project Structure

```
├── config.py                # Pydantic settings from .env
├── log.py                   # Structured logging (structlog)
├── main.py                  # Entry point, scheduler setup
├── test.sh                  # Live pipeline + Slack webhook testing
├── setup_oauth.sh           # Upwork OAuth2 token setup
├── schema.sql               # Database schema reference
├── pyproject.toml            # Dependencies
├── Dockerfile
│
├── upwork/
│   ├── client.py            # OAuth2 + GraphQL client
│   ├── queries.py           # GraphQL query definitions
│   ├── jobs.py              # Job fetching across search keywords
│   ├── proposals.py         # Proposal submission
│   ├── contracts.py         # Contract monitoring
│   ├── messages.py          # Message polling
│   └── workdiary.py         # Work diary tracking
│
├── ai/
│   ├── __init__.py          # Pydantic schemas (JobEvaluation, ProposalDraft)
│   ├── evaluator.py         # Job evaluation (Gemma/Gemini, batch + realtime)
│   ├── drafter.py           # Proposal drafting (Gemma/Gemini, batch + realtime)
│   ├── rate_limiter.py      # Batch API rate limit enforcement
│   └── schemas.py           # Schema re-exports
│
├── db/
│   ├── client.py            # Async SQLAlchemy engine + session factory
│   ├── models.py            # ORM models (Job, Proposal, Contract, Message)
│   ├── repository.py        # CRUD with deduplication + status queries
│   └── migrate.py           # Table creation script
│
├── slack/
│   ├── notifier.py          # Incoming webhook via slack_sdk
│   └── formatters.py        # Block Kit message formatting
│
└── pipelines/
    ├── job_discovery.py     # Main pipeline orchestrator
    ├── contract_sync.py     # Contract + work diary sync
    └── message_sync.py      # Message polling pipeline
```

## Setup

### 1. Prerequisites

- Python 3.11+
- PostgreSQL database (Supabase free tier works — use Session pooler on port 5432 for IPv4)
- Upwork API credentials (OAuth 2.0 Desktop app)
- Google AI Studio API key (free tier)
- Slack workspace with incoming webhooks

### 2. Install

```bash
pip install -e .
```

### 3. Upwork OAuth Setup

```bash
chmod +x setup_oauth.sh
./setup_oauth.sh
```

Follow the prompts to authorize your Upwork app and obtain OAuth tokens. The script writes `UPWORK_ACCESS_TOKEN` and `UPWORK_REFRESH_TOKEN` to your `.env`.

### 4. Configure

```bash
cp .env.example .env
# Fill in credentials, profile, and webhook URLs
```

**Important for `.env` values with special characters:** wrap in single quotes:

```bash
PROFILE_SKILLS='["Python", "Machine Learning", "NLP"]'
PROFILE_BIO='Your bio with (parentheses) and special chars...'
PROFILE_SEARCH_KEYWORDS='["NLP engineer", "AI developer"]'
```

The freelancer profile is defined in `.env` and embedded directly into the AI prompt for evaluation. No database or Upwork profile fetch required.

### 5. Slack Webhooks

Create 5 incoming webhooks in your Slack app:

| Webhook Env Var | Channel Purpose |
|-----------------|-----------------|
| `SLACK_WEBHOOK_JOBS` | Job matches with cover letters |
| `SLACK_WEBHOOK_MESSAGES` | New client messages |
| `SLACK_WEBHOOK_CONTRACTS` | Contract status updates |
| `SLACK_WEBHOOK_OFFERS` | Offers received |
| `SLACK_WEBHOOK_ACTIVITY` | Work diary summaries |

## Deployment

### Cloud Run (recommended)

The app runs as a long-lived Cloud Run service with APScheduler handling cron schedules internally. A health check endpoint on `/` keeps the container alive.

```bash
gcloud run deploy upwork-workflow \
  --source . \
  --region us-central1 \
  --min-instances 1 \
  --max-instances 1 \
  --timeout 300 \
  --set-env-vars "SCHEDULE_HOUR=9"
```

The container starts, runs an initial job discovery, then APScheduler fires pipelines on schedule:

| Pipeline | Schedule | Upwork API calls/run |
|----------|----------|---------------------|
| Job discovery | Daily at `SCHEDULE_HOUR` | ~50 (8 searches + enrichment) |
| Contract sync | Every 4 hours | ~5 |
| Offer check | Every 2 hours | ~2 |
| Message sync | Every 30 minutes | ~3 |

With these defaults, daily Upwork API usage is roughly **~200 requests** — well within the 4,000 RPD limit.

### Local / Manual

```bash
# Run the full service with scheduler
python main.py

# One-off job discovery
./test.sh --live

# Test Slack webhooks
./test.sh --test-slack
```

### Cron (alternative to Cloud Run)

```bash
0 */2 * * * cd /path/to/project && ./test.sh --live >> /var/log/upwork.log 2>&1
```

## AI Model Configuration

### Default: Gemma 3 27B (free tier)

The default model is `gemma-3-27b-it`, which has generous free tier limits:

| Metric | Limit |
|--------|-------|
| RPM | 30 |
| TPM | 15K |
| RPD | 14,400 |

This comfortably handles hundreds of evaluations per run.

```env
GEMINI_MODEL=gemma-3-27b-it
GEMINI_RPM=29
GEMINI_USE_BATCH=false
```

### Alternative: Gemini 2.5 Flash-Lite (paid tier recommended)

If you enable billing (Tier 1), `gemini-2.5-flash-lite` offers native structured output and Batch API access (50% cost reduction). Free tier limits are too restrictive (20 RPD).

```env
GEMINI_MODEL=gemini-2.5-flash-lite
GEMINI_RPM=14
GEMINI_USE_BATCH=true   # Tier 1+ only
```

Tier 1 Flash-Lite pricing: ~$0.10/M input tokens, ~$0.40/M output. A typical run of 50 evaluations + 5 drafts costs ~$0.01-0.02.

## Pipeline Resilience

The pipeline recovers gracefully from failures. If a run is interrupted (rate limits, outage, partial failure), the next run automatically picks up where it left off — unevaluated jobs, undrafted matches, and rate-limited requests are all retried automatically. Running the pipeline multiple times is safe; all operations are idempotent.

### Rate Limiting

**Upwork GraphQL API:**
- Client-side RPM throttle — tracks request timestamps and sleeps when approaching the limit
- Daily request cap (4,000 RPD) — hard stop to prevent exceeding Upwork's daily limit
- HTTP 429 automatic retry with exponential backoff (up to 3 attempts via tenacity)
- OAuth token auto-refresh on 401 responses

**Google Gemini / Gemma API:**
- 429 / `RESOURCE_EXHAUSTED` — parses `retryDelay` from error response and waits before retrying (up to 3 attempts)
- 503 / `UNAVAILABLE` — progressive backoff (5s → 10s → 15s)
- RPM pacing between sequential requests (`60s / configured_rpm`)
- Batch API rate limiter — tracks concurrent jobs (max 100) and enqueued token budget via semaphore

### Job Detail Enrichment

Matched jobs are enriched with activity stats and client details via a secondary GraphQL query. If the full query fails (e.g., missing OAuth scope for bid statistics), it automatically falls back to a basic query without bid stats — enrichment is non-fatal and never blocks the pipeline.

## Upwork API

OAuth tokens from `setup_oauth.sh` are valid for 24 hours. The client handles token refresh automatically.

## Database

Uses Supabase PostgreSQL with async SQLAlchemy (psycopg3). Connect via Session pooler on port 5432 for IPv4 compatibility.

All failure states are handled programmatically — no manual database intervention is needed during normal operation.

## Key Design Decisions

- **Gemma 3 27B default**: 14,400 RPD free tier vs Gemini Flash-Lite's 20 RPD — no billing required
- **Dual model support**: Swap between Gemma and Gemini models via config
- **Profile from config**: Freelancer profile lives in `.env`, not in the database
- **Recovery-first pipeline**: Every failure mode leaves data in a retryable state
- **Async throughout**: All I/O uses `httpx` + `asyncio` + SQLAlchemy async
