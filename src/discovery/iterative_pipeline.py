"""Iterative discovery pipeline — discovers companies, probes ATS, scores until target reached."""

from __future__ import annotations

import asyncio
import logging

import httpx
from rich.console import Console

from ..config import AppConfig
from ..database import Database
from ..dedup.deduplicator import deduplicate_jobs
from ..matcher.scorer import score_jobs
from ..scraper.github_lists import GitHubListsScraper
from ..scraper.rate_limiter import RateLimiter
from .ats_prober import probe_company
from .company_discovery import discover_from_claude, extract_companies_from_jobs, get_category
from .job_enricher import enrich_jobs

logger = logging.getLogger(__name__)


async def run_iterative_pipeline(
    config: AppConfig,
    db: Database,
    console: Console,
) -> int:
    """Run the full iterative discovery pipeline. Returns count of qualified jobs."""
    target = config.discovery.target_qualified_jobs
    max_rounds = config.discovery.max_discovery_rounds

    rate_limiter = RateLimiter(
        delay_min=config.scraper.request_delay_min,
        delay_max=config.scraper.request_delay_max,
    )

    async with httpx.AsyncClient(timeout=20, follow_redirects=True) as client:
        # === SETUP PHASE ===

        # Step 1: Seed from GitHub lists
        console.rule("[bold blue]Seeding from GitHub lists")
        github_scraper = GitHubListsScraper(config)
        github_jobs = await github_scraper.scrape()
        new_count = 0
        for job in github_jobs:
            if db.upsert_job(job):
                new_count += 1
        console.print(f"  GitHub: {len(github_jobs)} jobs found, {new_count} new")
        db.log_scrape_run("github_lists", len(github_jobs), new_count)

        # Step 2: Extract companies from GitHub jobs into companies table
        companies_added = extract_companies_from_jobs(db)
        console.print(f"  Extracted {companies_added} companies from job listings")

        # Step 3: Enrich stub descriptions
        console.rule("[bold blue]Enriching job descriptions")
        stubs = db.get_jobs_with_stub_descriptions()
        if stubs:
            console.print(f"  Enriching {len(stubs)} jobs with full descriptions...")
            await enrich_jobs(stubs, config, db, console)
        else:
            console.print("  No jobs need enrichment")

        # Step 4: Initial dedup + score
        _dedup_and_score(config, db, console)

        qualified = db.count_qualified(config.user_profile.match_threshold * 100)
        console.print(f"\n  [cyan]Qualified so far: {qualified}/{target}[/cyan]")

        if qualified >= target:
            console.print(f"[green]Already have {qualified} qualified jobs![/green]")
            return qualified

        # === ITERATIVE DISCOVERY ===

        round_num = 0
        consecutive_zero_rounds = 0

        while round_num < max_rounds:
            console.rule(f"[bold blue]Discovery Round {round_num + 1}")

            # Phase A: Generate companies via Claude
            category = get_category(round_num)
            existing_names = db.get_all_company_names()
            console.print(f"  Category: {category[:60]}...")
            new_companies = discover_from_claude(config, category, existing_names)
            for c in new_companies:
                db.upsert_company(c)
            console.print(f"  Discovered {len(new_companies)} new companies")

            # Phase B: Probe unscraped companies
            batch = db.get_unscraped_companies(limit=config.discovery.ats_probe_batch_size)
            if not batch:
                console.print("  [yellow]No more companies to probe[/yellow]")
                if consecutive_zero_rounds >= 2:
                    break
                consecutive_zero_rounds += 1
                round_num += 1
                continue

            new_jobs = 0
            for company in batch:
                try:
                    result = await probe_company(client, company, config, rate_limiter)
                    for job in result.jobs:
                        if db.upsert_job(job):
                            new_jobs += 1
                    db.mark_company_scraped(
                        company.id, result.ats_platform, result.ats_slug, len(result.jobs)
                    )
                except Exception as e:
                    logger.debug(f"Probe failed for {company.name}: {e}")
                    db.mark_company_scraped(company.id, None, None, 0)

            console.print(f"  Probed {len(batch)} companies, found {new_jobs} new jobs")

            # Phase C: Enrich + Dedup + Score
            stubs = db.get_jobs_with_stub_descriptions()
            if stubs:
                console.print(f"  Enriching {len(stubs)} new job descriptions...")
                await enrich_jobs(stubs, config, db, console)
            _dedup_and_score(config, db, console)

            # Phase D: Check target
            qualified = db.count_qualified(config.user_profile.match_threshold * 100)
            console.print(f"\n  [cyan]Qualified: {qualified}/{target}[/cyan]")

            if qualified >= target:
                console.print(f"[green]Target reached! {qualified} qualified jobs.[/green]")
                break

            # Phase E: Track progress
            if new_jobs == 0:
                consecutive_zero_rounds += 1
                if consecutive_zero_rounds >= 3:
                    console.print(
                        "[yellow]3 rounds with no new jobs. Continuing with broader search...[/yellow]"
                    )
                    consecutive_zero_rounds = 0
            else:
                consecutive_zero_rounds = 0

            round_num += 1

    if qualified < target:
        console.print(
            f"\n[yellow]Reached {qualified}/{target} qualified jobs after {round_num + 1} rounds.[/yellow]"
        )
        console.print(
            "  Consider: lowering match_threshold, increasing max_discovery_rounds, "
            "or broadening target_roles in config.yaml."
        )

    return qualified


def _dedup_and_score(config: AppConfig, db: Database, console: Console):
    """Run deduplication and scoring on new jobs."""
    # Dedup
    all_active = db.get_all_jobs(active_only=True)
    merged = deduplicate_jobs(all_active, db)
    if merged > 0:
        console.print(f"  Dedup: merged {merged} duplicates")

    # Score
    unscored = db.get_unscored_jobs()
    if unscored:
        console.print(f"  Scoring {len(unscored)} new jobs...")
        score_jobs(unscored, config, db)
    else:
        console.print("  No new jobs to score")
