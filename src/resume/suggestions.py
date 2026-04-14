"""Resume suggestions — generates per-job tailoring advice stored as text in the DB."""

from __future__ import annotations

import logging

from rich.progress import Progress

from ..config import AppConfig, DATA_DIR
from ..database import Database
from ..matcher.claude_cli import ClaudeCLIError, call_claude
from ..matcher.prompts import SUGGESTIONS_SCHEMA, build_suggestions_prompt
from ..models import Job, ResumeData, SuggestionsResult
from .parser import load_cached_resume, parse_resume

logger = logging.getLogger(__name__)


def generate_suggestions(jobs: list[Job], config: AppConfig, db: Database):
    """Generate resume improvement suggestions for each job. Stored as markdown in DB."""
    if not jobs:
        return

    resume = load_cached_resume()
    if resume is None:
        resume_path = DATA_DIR / "master_resume.docx"
        if not resume_path.exists():
            logger.error("No parsed resume available. Run 'setup' first.")
            return
        resume = parse_resume(resume_path, config)

    done = 0
    failed = 0

    with Progress() as progress:
        task = progress.add_task("[cyan]Generating suggestions...", total=len(jobs))

        for job in jobs:
            progress.update(
                task, description=f"[cyan]Suggestions: {job.company} - {job.title[:35]}"
            )
            try:
                suggestions = _suggest_for_job(job, resume, config)
                markdown = suggestions.to_markdown()
                db.update_job_suggestions(job.id, markdown)
                db.log_event(job.id, "suggestions_generated", "Resume suggestions created")
                done += 1
            except ClaudeCLIError as e:
                logger.warning(f"Suggestions failed for {job.company} - {job.title}: {e}")
                failed += 1
            except Exception as e:
                logger.warning(f"Unexpected error for {job.company} - {job.title}: {e}")
                failed += 1
            progress.advance(task)

    logger.info(f"Suggestions complete: {done} done, {failed} failed out of {len(jobs)} jobs")


def _suggest_for_job(job: Job, resume: ResumeData, config: AppConfig) -> SuggestionsResult:
    """Call Claude CLI to get suggestions for a single job."""
    prompt = build_suggestions_prompt(resume, job.title, job.company, job.description)
    result = call_claude(prompt, json_schema=SUGGESTIONS_SCHEMA, config=config.claude)
    if not isinstance(result, dict):
        raise ClaudeCLIError(f"Expected dict from suggestions, got {type(result)}")
    return SuggestionsResult(**result)
