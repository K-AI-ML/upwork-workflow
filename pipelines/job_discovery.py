# pipelines/job_discovery.py
"""
Job Discovery Pipeline – Architecture Document Section 2.1 & 7.

Main daily pipeline orchestrator.  Restructured for Gemini Batch API:

    Scheduler (daily)
        ↓
    Upwork GraphQL API  →  Fetch Job Postings
        ↓
    Supabase  →  Deduplicate (skip seen jobs)
        ↓
    Gemini Batch API  →  Evaluate ALL new jobs (binary is_match flag)
        ↓
    Supabase  →  Store evaluations, update statuses
        ↓
    Gemini Batch API  →  Draft proposals ONLY for matched jobs
        ↓
    Supabase  →  Store proposals
        ↓
    Slack Webhook  →  Notify for each matched job + draft

The key difference from the per-job approach:
  - Evaluation is ONE batch call for all new jobs (50% cost, async).
  - Drafting is ONE batch call for only the matched subset.
  - The pipeline waits for each batch to complete before proceeding.
"""

from __future__ import annotations

from typing import Any

from ai.drafter import ProposalDrafter
from ai.evaluator import JobEvaluator
from ai.priority import sort_by_priority
from ai.schemas import JobEvaluation
from config import Settings
from db.client import Database
from db.models import Job
from db.repository import Repository
from log import get_logger
from slack.notifier import SlackNotifier
from upwork.client import UpworkClient
from upwork.jobs import fetch_job_detail, fetch_jobs

log = get_logger(__name__)


def _job_model_to_dict(job: Job) -> dict[str, Any]:
    """Convert a Job ORM model to a plain dict for AI prompt building."""
    return {
        "upwork_id": job.upwork_id,
        "title": job.title,
        "description": job.description,
        "skills": job.skills,
        "category": job.category,
        "budget": job.budget,
        "client_info": job.client_info,
        "job_url": job.job_url,
        "total_applicants": job.total_applicants,
        "published_date_time": job.published_date_time,
        "relevance": job.relevance,
    }


async def run_job_discovery(
    settings: Settings,
    upwork: UpworkClient,
    db: Database,
    evaluator: JobEvaluator,
    drafter: ProposalDrafter,
    notifier: SlackNotifier,
) -> dict[str, int]:
    """
    Execute the full job discovery pipeline with batch Gemini calls.

    Returns a summary dict with counts for observability.
    """
    log.info("pipeline_job_discovery_start")
    stats: dict[str, int] = {
        "fetched": 0,
        "new": 0,
        "evaluated": 0,
        "matched": 0,
        "proposals_drafted": 0,
        "notifications_sent": 0,
        "errors": 0,
    }

    # ── Step 1: Load profile from config ────────────────────────────────
    # Profile is defined in environment variables / .env, NOT in the DB.
    # It is embedded into the Gemini prompt for evaluation.
    profile: dict[str, Any] = settings.get_profile_dict()
    search_keywords: list[str] = settings.get_search_keywords()

    if not profile.get("skills"):
        log.error("pipeline_no_profile_skills", msg="PROFILE_SKILLS is empty in config.")
        return stats

    # ── Step 2: Fetch jobs from Upwork ───────────────────────────────────
    try:
        raw_jobs = await fetch_jobs(
            client=upwork,
            search_keywords=search_keywords,
        )
        stats["fetched"] = len(raw_jobs)
    except Exception:
        log.exception("pipeline_fetch_jobs_failed")
        stats["errors"] += 1
        return stats

    if not raw_jobs:
        log.info("pipeline_no_jobs_found")
        return stats

    # ── Step 3: Deduplicate via Supabase ─────────────────────────────────
    async with db.session() as session:
        repo = Repository(session)
        new_jobs = await repo.upsert_jobs(raw_jobs)
        await session.commit()
    stats["new"] = len(new_jobs)

    # ── Step 3b: Recover unevaluated jobs from previous failed runs ──────
    # If a prior Gemini call failed, those jobs are still status="new".
    # Merge them in so they get evaluated this cycle.
    async with db.session() as session:
        repo = Repository(session)
        all_pending = await repo.get_jobs_by_status("new")

    seen_uids = {j.upwork_id for j in new_jobs}
    recovered = [j for j in all_pending if j.upwork_id not in seen_uids]
    if recovered:
        log.info("pipeline_recovered_unevaluated", count=len(recovered))
    all_new_jobs = list(new_jobs) + recovered

    if not all_new_jobs:
        log.info("pipeline_all_jobs_duplicates")
        return stats

    # ── Step 4: BATCH evaluate all new jobs ──────────────────────────────
    # Build dicts and a lookup map for later DB writes
    job_dicts = [_job_model_to_dict(j) for j in all_new_jobs]
    model_by_uid: dict[str, Job] = {j.upwork_id: j for j in all_new_jobs}

    try:
        evaluations: dict[str, JobEvaluation] = await evaluator.evaluate_batch(
            jobs=job_dicts,
            profile=profile,
        )
        stats["evaluated"] = len(evaluations)
    except Exception:
        log.exception("pipeline_batch_evaluation_failed")
        stats["errors"] += 1
        return stats

    # ── Step 5: Persist evaluations, separate matches from skips ─────────
    matched_job_dicts: list[dict[str, Any]] = []

    async with db.session() as session:
        repo = Repository(session)

        for jd in job_dicts:
            uid = jd["upwork_id"]
            jm = model_by_uid[uid]
            ev = evaluations.get(uid)

            if ev is None:
                log.warning("pipeline_eval_missing", upwork_id=uid)
                # Leave status="new" so the job is retried on the next run.
                stats["errors"] += 1
                continue

            status = "matched" if ev.is_match else "skipped"
            await repo.update_job_evaluation(
                job_id=jm.id,
                is_match=ev.is_match,
                evaluation=ev.model_dump(),
                status=status,
            )

            if ev.is_match:
                stats["matched"] += 1
                matched_job_dicts.append(jd)
                log.info("pipeline_job_matched", upwork_id=uid)
            else:
                log.info("pipeline_job_skipped", upwork_id=uid, reason=ev.reasoning[:120])

        await session.commit()

    if not matched_job_dicts:
        log.info("pipeline_no_matches")
    
    # ── Step 5b: Recover matched jobs from previous runs that lack drafts ─
    async with db.session() as session:
        repo = Repository(session)
        prev_matched = await repo.get_jobs_by_status("matched")
    
    for jm in prev_matched:
        uid = jm.upwork_id
        if uid in model_by_uid:
            continue  # already in this run's batch
        # Check if proposal already exists
        async with db.session() as session:
            repo = Repository(session)
            existing = await repo.get_proposal_by_job(jm.id)
        if existing:
            continue  # already drafted
        
        jd = _job_model_to_dict(jm)
        matched_job_dicts.append(jd)
        model_by_uid[uid] = jm
        # Reconstruct evaluation from stored data
        if jm.evaluation:
            try:
                evaluations[uid] = JobEvaluation.model_validate(jm.evaluation)
            except Exception:
                log.warning("pipeline_eval_reconstruct_failed", upwork_id=uid)
                continue
        log.info("pipeline_recovered_undrafted_match", upwork_id=uid)

    if not matched_job_dicts:
        log.info("pipeline_no_matches_to_draft")
        return stats

    # ── Step 5c: Enrich matched jobs with activity stats + client detail ──
    for jd in matched_job_dicts:
        uid = jd["upwork_id"]
        detail = await fetch_job_detail(upwork, uid)
        if detail:
            jd["activity"] = detail["activity"]
            jd["client_detail"] = detail["client_detail"]

    # ── Step 5d: Rank matched jobs by composite priority score ────────────
    # Combines relevance, recency, client spend, and client rating.
    # Highest-priority jobs are drafted and notified first.
    matched_job_dicts = sort_by_priority(matched_job_dicts)

    # ── Step 6: BATCH draft proposals for matched jobs ───────────────────
    try:
        drafts = await drafter.draft_batch(
            matched_jobs=matched_job_dicts,
            evaluations=evaluations,
            profile=profile,
        )
        stats["proposals_drafted"] = len(drafts)
    except Exception:
        log.exception("pipeline_batch_draft_failed")
        stats["errors"] += 1
        return stats

    # ── Step 7: Persist proposals + Notify via Slack ─────────────────────
    for jd in matched_job_dicts:
        uid = jd["upwork_id"]
        jm = model_by_uid[uid]
        ev = evaluations[uid]
        draft = drafts.get(uid)

        if draft is None:
            log.warning("pipeline_draft_missing", upwork_id=uid)
            stats["errors"] += 1
            continue

        # Persist
        async with db.session() as session:
            repo = Repository(session)
            await repo.create_proposal(
                job_id=jm.id,
                cover_letter=draft.cover_letter,
                proposed_rate=draft.proposed_rate,
            )
            await session.commit()

        # Notify
        try:
            await notifier.notify_job_match(
                job=jd,
                evaluation=ev.model_dump(),
                cover_letter=draft.cover_letter,
            )
            stats["notifications_sent"] += 1
        except Exception:
            log.exception("pipeline_slack_notify_failed", upwork_id=uid)
            stats["errors"] += 1

    log.info("pipeline_job_discovery_complete", **stats)
    return stats
