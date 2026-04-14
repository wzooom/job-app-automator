"""Qualification scoring — evaluates jobs against the user's resume via Claude CLI."""

from __future__ import annotations

import logging
from datetime import date, timedelta

from rich.progress import Progress

from ..config import AppConfig, DATA_DIR
from ..database import Database
from ..models import Job, PriorityLevel, ResumeData
from ..resume.parser import load_cached_resume, parse_resume
from .claude_cli import ClaudeCLIError, call_claude
from .prompts import SCORING_SCHEMA, build_scoring_prompt

logger = logging.getLogger(__name__)


def score_jobs(jobs: list[Job], config: AppConfig, db: Database):
    """Score a list of jobs for qualification match. Stores results immediately."""
    resume = load_cached_resume()
    if resume is None:
        resume_path = DATA_DIR / "master_resume.docx"
        if not resume_path.exists():
            logger.error("No parsed resume available. Run 'setup' first.")
            return
        resume = parse_resume(resume_path, config)

    scored = 0
    failed = 0

    with Progress() as progress:
        task = progress.add_task("[cyan]Scoring jobs...", total=len(jobs))

        for job in jobs:
            progress.update(task, description=f"[cyan]Scoring: {job.company} - {job.title[:40]}")

            try:
                result = _score_single_job(job, resume, config)

                priority = _determine_priority(
                    score=result["score"],
                    posted_date=job.posted_date,
                    company_size=job.company_size,
                )

                db.update_job_score(
                    job_id=job.id,
                    score=result["score"],
                    reasoning=result["reasoning"],
                    matching_skills=result["matching_skills"],
                    missing_skills=result["missing_skills"],
                    priority=priority.value,
                )
                db.log_event(job.id, "scored", f"Score: {result['score']}, Priority: {priority.value}")
                scored += 1

            except ClaudeCLIError as e:
                logger.warning(f"Failed to score {job.company} - {job.title}: {e}")
                failed += 1
            except Exception as e:
                logger.warning(f"Unexpected error scoring {job.company} - {job.title}: {e}")
                failed += 1

            progress.advance(task)

    logger.info(f"Scoring complete: {scored} scored, {failed} failed out of {len(jobs)} jobs")


def _score_single_job(job: Job, resume: ResumeData, config: AppConfig) -> dict:
    """Score a single job. Returns the raw result dict."""
    prompt = build_scoring_prompt(resume, job.title, job.company, job.description)
    result = call_claude(prompt, json_schema=SCORING_SCHEMA, config=config.claude)

    if not isinstance(result, dict):
        raise ClaudeCLIError(f"Expected dict from scoring, got {type(result)}")

    # Validate score range
    score = result.get("score", 0)
    if not isinstance(score, (int, float)) or score < 0 or score > 100:
        result["score"] = max(0, min(100, int(score or 0)))

    return result


def _determine_priority(
    score: int,
    posted_date: date | None,
    company_size: str | None,
) -> PriorityLevel:
    """Determine job priority based on score, recency, and company size."""
    is_recent = False
    if posted_date:
        is_recent = (date.today() - posted_date).days <= 3

    is_large = company_size in ("large", "enterprise")

    if score >= 75 and is_recent and is_large:
        return PriorityLevel.HIGH
    elif score >= 75 or (score >= 60 and is_recent):
        return PriorityLevel.MEDIUM
    else:
        return PriorityLevel.LOW
