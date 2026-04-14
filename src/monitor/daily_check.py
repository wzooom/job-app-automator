"""Daily monitor — liveness checks, re-scrape, backfill schedule, reporting."""

from __future__ import annotations

import asyncio
import logging
from collections import defaultdict
from urllib.parse import urlparse

import httpx
from rich.console import Console

from ..config import AppConfig
from ..database import Database
from ..dedup.deduplicator import deduplicate_jobs
from ..matcher.scorer import score_jobs
from ..models import Job
from ..scraper.base import get_scraper_classes
from ..scraper.rate_limiter import RateLimiter
from ..tracker.exporter import export_csv

logger = logging.getLogger(__name__)

# Text patterns that indicate a job posting is no longer active
DEAD_PATTERNS = [
    "no longer available",
    "position has been filled",
    "this job has expired",
    "job not found",
    "this position is closed",
    "this posting has been removed",
    "no longer accepting applications",
    "the role has been filled",
    "this job listing is no longer active",
]


async def run_monitor(config: AppConfig, db: Database, console: Console):
    """Run the full daily monitor pipeline."""
    stats = {"dead": 0, "new_found": 0, "new_qualified": 0, "backfilled": 0}

    # Step 1: Liveness checks
    console.print("[blue]  Checking liveness of active postings...[/blue]")
    dead_count = await _check_liveness(config, db)
    stats["dead"] = dead_count
    console.print(f"    Removed {dead_count} dead postings")

    # Step 2: Re-scrape for new jobs
    console.print("[blue]  Re-scraping for new postings...[/blue]")
    scraper_classes = get_scraper_classes(None)
    total_new = 0
    for name, cls in scraper_classes.items():
        try:
            s = cls(config)
            jobs = await s.scrape()
            new_count = sum(1 for j in jobs if db.upsert_job(j))
            db.log_scrape_run(name, len(jobs), new_count)
            total_new += new_count
            if new_count > 0:
                console.print(f"    [{name}] {new_count} new jobs")
        except Exception as e:
            console.print(f"    [{name}] [red]Error: {e}[/red]")

    stats["new_found"] = total_new

    # Step 3: Dedup new + existing
    console.print("[blue]  Deduplicating...[/blue]")
    all_jobs = db.get_all_jobs(active_only=True)
    merged = deduplicate_jobs(all_jobs, db)
    if merged > 0:
        console.print(f"    Merged {merged} duplicates")

    # Step 4: Score new unscored jobs
    unscored = db.get_unscored_jobs()
    if unscored:
        console.print(f"[blue]  Scoring {len(unscored)} new jobs...[/blue]")
        score_jobs(unscored, config, db)
        # Count newly qualified
        threshold = config.user_profile.match_threshold * 100
        stats["new_qualified"] = sum(
            1 for j in unscored
            if (db.get_job(j.id) or j).match_score is not None
            and (db.get_job(j.id) or j).match_score >= threshold
        )

    # Step 5: Backfill schedule if dead jobs were removed
    if dead_count > 0:
        console.print("[blue]  Backfilling schedule...[/blue]")
        backfilled = _backfill_schedule(config, db)
        stats["backfilled"] = backfilled
        if backfilled > 0:
            console.print(f"    Promoted {backfilled} jobs to fill schedule gaps")

    # Step 6: Export updated CSV
    path = export_csv(db)
    console.print(f"    Exported tracker to {path}")

    # Step 7: Report
    console.print("")
    console.rule("[bold green]Daily Monitor Summary")
    console.print(f"  Dead postings removed: {stats['dead']}")
    console.print(f"  New jobs found:        {stats['new_found']}")
    console.print(f"  New qualified jobs:    {stats['new_qualified']}")
    console.print(f"  Schedule backfills:    {stats['backfilled']}")

    status_counts = db.get_status_counts()
    total_active = db.get_job_count(active_only=True)
    console.print(f"  Total active jobs:     {total_active}")
    console.print(f"  Qualified:             {status_counts.get('qualified', 0)}")
    console.print(f"  Scheduled:             {status_counts.get('scheduled', 0)}")


async def _check_liveness(config: AppConfig, db: Database) -> int:
    """Check all active job URLs for liveness. Returns count of dead jobs."""
    active_jobs = db.get_all_jobs(active_only=True)
    if not active_jobs:
        return 0

    # Group by domain for rate limiting
    domain_groups: dict[str, list[Job]] = defaultdict(list)
    for job in active_jobs:
        domain = urlparse(job.url).netloc
        domain_groups[domain].append(job)

    rate_limiter = RateLimiter(
        delay_min=config.scraper.request_delay_min,
        delay_max=config.scraper.request_delay_max,
    )

    dead_count = 0
    semaphore = asyncio.Semaphore(10)  # Max 10 concurrent checks

    async def check_job(job: Job, client: httpx.AsyncClient):
        nonlocal dead_count
        async with semaphore:
            try:
                await rate_limiter.wait(job.url)
                resp = await client.get(job.url, follow_redirects=True)

                is_dead = False
                if resp.status_code in (404, 410):
                    is_dead = True
                elif resp.status_code in (301, 302):
                    # Check if redirected to homepage
                    final_url = str(resp.url)
                    parsed = urlparse(final_url)
                    if parsed.path in ("/", "") or "/careers" == parsed.path:
                        is_dead = True
                elif resp.status_code == 200:
                    text = resp.text.lower()
                    is_dead = any(pattern in text for pattern in DEAD_PATTERNS)

                if is_dead:
                    fail_count = db.increment_fail_count(job.id)
                    if fail_count >= 2:  # Grace period: 2 consecutive failures
                        db.mark_job_dead(job.id)
                        dead_count += 1
                else:
                    db.reset_fail_count(job.id)
                    rate_limiter.record_success(job.url)

            except Exception as e:
                # Network error — increment fail count but don't mark dead yet
                db.increment_fail_count(job.id)
                logger.debug(f"Liveness check failed for {job.url}: {e}")

    async with httpx.AsyncClient(timeout=15) as client:
        tasks = [check_job(job, client) for job in active_jobs]
        await asyncio.gather(*tasks, return_exceptions=True)

    return dead_count


def _backfill_schedule(config: AppConfig, db: Database) -> int:
    """Promote unscheduled qualified jobs to fill gaps left by dead postings."""
    conn = db.connect()

    # Find scheduled dates that lost jobs
    dead_scheduled = conn.execute(
        "SELECT scheduled_date FROM jobs WHERE status = 'dead' AND scheduled_date IS NOT NULL "
        "GROUP BY scheduled_date"
    ).fetchall()

    if not dead_scheduled:
        return 0

    # Get unscheduled qualified jobs
    threshold = config.user_profile.match_threshold * 100
    unscheduled = conn.execute(
        """
        SELECT id, match_score, priority FROM jobs
        WHERE is_active = 1
          AND match_score >= ?
          AND scheduled_date IS NULL
          AND status IN ('qualified', 'resume_tailored')
        ORDER BY
          CASE priority WHEN 'high' THEN 0 WHEN 'medium' THEN 1 ELSE 2 END,
          match_score DESC
        """,
        (threshold,),
    ).fetchall()

    backfilled = 0
    unscheduled_idx = 0

    for row in dead_scheduled:
        sched_date = row["scheduled_date"]
        # Count how many slots opened up on this date
        dead_on_date = conn.execute(
            "SELECT COUNT(*) as cnt FROM jobs WHERE status = 'dead' AND scheduled_date = ?",
            (sched_date,),
        ).fetchone()["cnt"]

        for _ in range(dead_on_date):
            if unscheduled_idx >= len(unscheduled):
                break
            job_row = unscheduled[unscheduled_idx]
            db.update_job_schedule(job_row["id"], sched_date)
            db.log_event(job_row["id"], "backfilled", f"Promoted to fill gap on {sched_date}")
            unscheduled_idx += 1
            backfilled += 1

    return backfilled
