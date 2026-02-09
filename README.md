<!-- README.md -->
# Upwork Workflow Automation

**Python microservice** — Slack integration & AI-powered proposal drafting.

Automates the Upwork freelancing workflow: discovers jobs, evaluates alignment using Google Gemini (Batch API), drafts tailored proposals, and surfaces everything through Slack.

## Architecture

```
Scheduler (daily @ configured hour)
    ↓
Upwork GraphQL API  →  Fetch Job Postings
    ↓
PostgreSQL (Supabase)  →  Deduplicate (skip seen jobs)
    ↓
Gemini Batch API  →  Evaluate alignment (binary match) + Draft proposals
    ↓
PostgreSQL (Supabase)  →  Store matched jobs + proposals
    ↓
Slack Incoming Webhook  →  Notify with job details + draft proposal
```

## Project Structure

```
app/
  main.py                  # Entry point, scheduler setup
  config.py                # Environment variables, settings
  logging.py               # Structured logging (structlog)
  upwork/
    client.py              # OAuth2 + GraphQL client wrapper
    queries.py             # GraphQL query definitions
    jobs.py                # Job fetching + Common Entities
    proposals.py           # Proposal submission
    contracts.py           # Contract monitoring
    messages.py            # Message polling
    workdiary.py           # Work diary tracking
  ai/
    __init__.py            # Pydantic schemas (JobEvaluation, ProposalDraft)
    evaluator.py           # Gemini batch job evaluation
    drafter.py             # Gemini batch proposal drafting
    rate_limiter.py        # Batch API rate limit enforcement
    schemas.py             # Schema re-exports
  db/
    client.py              # Async SQLAlchemy engine + session factory
    models.py              # ORM models (Job, Proposal, Contract, Message)
    repository.py          # CRUD operations with deduplication
    migrate.py             # Table creation script
  slack/
    notifier.py            # Incoming webhook via slack_sdk
    formatters.py          # Block Kit message formatting
  pipelines/
    job_discovery.py       # Main daily pipeline orchestrator
    contract_sync.py       # Contract + work diary sync
    message_sync.py        # Message polling pipeline
```

## Setup

### 1. Prerequisites

- Python 3.11+
- PostgreSQL database (Supabase free tier works)
- Upwork API key (Desktop project, OAuth 2.0)
- Google Gemini API key
- Slack workspace with incoming webhooks

### 2. Install

```bash
pip install -e .
```

### 3. Configure

```bash
cp .env.example .env
# Edit .env with your credentials and profile
```

The freelancer profile is defined in `.env` — it is embedded directly into the Gemini prompt for evaluation. No database or Upwork profile fetch required.

### 4. Create Database Tables

```bash
python -m app.db.migrate
```

### 5. Set Up Slack Incoming Webhooks

Create 5 incoming webhooks in your Slack app, one per channel:

| Webhook | Channel |
|---------|---------|
| Job Match | #upwork-matches |
| New Message | #upwork-messages |
| Contract Update | #upwork-contracts |
| Offer Received | #upwork-offers |
| Work Diary | #upwork-activity |

### 6. Run

```bash
python -m app.main
```

Or with Docker:

```bash
docker build -t myapp .
docker run --env-file .env myapp
```

## Schedules

| Pipeline | Frequency | Purpose |
|----------|-----------|---------|
| Job Discovery | Daily at configured hour | Fetch, evaluate, draft, notify |
| Contract Sync | Every 4 hours | Sync contract status changes |
| Offer Check | Every 2 hours | Detect new offers |
| Message Sync | Every 30 minutes | Poll for new messages |

## Key Design Decisions

- **Gemini Batch API**: All evaluations and drafts submitted as batches at 50% cost
- **Binary match flag**: `is_match` decided by LLM based on profile features in prompt
- **Profile from config**: Freelancer profile lives in `.env`, not in the database
- **Async throughout**: All I/O uses `httpx` + `asyncio` + SQLAlchemy async
- **slack_sdk**: Official `AsyncWebhookClient` with Block Kit messages
- **Batch rate limiting**: Concurrent jobs and enqueued token budget enforced client-side
- **Idempotent pipelines**: Jobs deduplicated by `upwork_id`, proposals by `job_id`
