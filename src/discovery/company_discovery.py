"""Company discovery — generates company lists from Claude CLI and extracts from existing jobs."""

from __future__ import annotations

import logging

from ..config import AppConfig
from ..database import Database
from ..matcher.claude_cli import ClaudeCLIError, call_claude
from ..models import CompanyRecord, normalize_company_name
from .prompts import (
    COMPANY_LIST_SCHEMA,
    DISCOVERY_CATEGORIES,
    build_company_discovery_prompt,
)

logger = logging.getLogger(__name__)


def get_category(round_num: int) -> str:
    """Get the discovery category for a given round number."""
    if round_num < len(DISCOVERY_CATEGORIES):
        return DISCOVERY_CATEGORIES[round_num]
    # After exhausting categories, use a generic prompt
    return (
        "tech companies in the SF Bay Area that hire new grad software engineers "
        "(any industry, any size 50+ employees)"
    )


def discover_from_claude(
    config: AppConfig,
    category: str,
    existing_companies: set[str],
    count: int | None = None,
) -> list[CompanyRecord]:
    """Generate a list of companies using Claude CLI."""
    count = count or config.discovery.companies_per_claude_call
    prompt = build_company_discovery_prompt(
        category=category,
        existing_companies=existing_companies,
        count=count,
        location=config.user_profile.location,
    )

    try:
        result = call_claude(prompt, json_schema=COMPANY_LIST_SCHEMA, config=config.claude)
    except ClaudeCLIError as e:
        logger.error(f"Claude company discovery failed: {e}")
        return []

    if not isinstance(result, dict) or "companies" not in result:
        logger.warning(f"Unexpected Claude response format: {type(result)}")
        return []

    companies: list[CompanyRecord] = []
    existing_normalized = {normalize_company_name(n) for n in existing_companies}

    for entry in result["companies"]:
        name = entry.get("name", "").strip()
        if not name:
            continue

        # Check for duplicates against existing companies
        if normalize_company_name(name) in existing_normalized:
            continue

        domain = entry.get("domain", "").strip().lower()
        # Clean domain — remove http://, www., trailing slashes
        if domain:
            domain = domain.replace("https://", "").replace("http://", "").replace("www.", "").rstrip("/")

        ats = entry.get("ats_platform", "unknown")
        career_url = entry.get("career_page_url", "").strip()

        companies.append(CompanyRecord(
            name=name,
            domain=domain or None,
            ats_platform=ats if ats != "unknown" else None,
            estimated_size=entry.get("estimated_size"),
            career_page_url=career_url or None,
            source="claude",
        ))

    logger.info(f"Claude discovered {len(companies)} new companies for category: {category[:50]}...")
    return companies


def extract_companies_from_jobs(db: Database) -> int:
    """Extract unique company names from existing jobs and add to companies table."""
    jobs = db.get_all_jobs(active_only=True)
    seen_normalized: set[str] = set()
    existing_names = db.get_all_company_names()
    existing_normalized = {normalize_company_name(n) for n in existing_names}
    added = 0

    for job in jobs:
        normalized = normalize_company_name(job.company)
        if normalized in seen_normalized or normalized in existing_normalized:
            continue
        seen_normalized.add(normalized)

        # Try to infer ATS platform from the job URL
        ats = _infer_ats_from_url(job.url)
        ats_slug = _infer_slug_from_url(job.url)

        company = CompanyRecord(
            name=job.company,
            ats_platform=ats,
            ats_slug=ats_slug,
            source="github_list",
        )
        if db.upsert_company(company):
            added += 1

    logger.info(f"Extracted {added} companies from existing jobs")
    return added


def _infer_ats_from_url(url: str) -> str | None:
    """Infer which ATS platform a job URL belongs to."""
    url_lower = url.lower()
    if "greenhouse.io" in url_lower:
        return "greenhouse"
    if "lever.co" in url_lower:
        return "lever"
    if "ashbyhq.com" in url_lower:
        return "ashby"
    if "myworkdayjobs.com" in url_lower:
        return "workday"
    if "icims.com" in url_lower:
        return "other"
    return None


def _infer_slug_from_url(url: str) -> str | None:
    """Try to extract the ATS slug from a job URL."""
    import re
    # Greenhouse: boards.greenhouse.io/{slug}/jobs/...
    gh_match = re.search(r"greenhouse\.io/([^/]+)/jobs", url)
    if gh_match:
        return gh_match.group(1)
    # Lever: jobs.lever.co/{slug}/...
    lever_match = re.search(r"jobs\.lever\.co/([^/]+)", url)
    if lever_match:
        return lever_match.group(1)
    # Ashby: jobs.ashbyhq.com/{slug}/...
    ashby_match = re.search(r"jobs\.ashbyhq\.com/([^/]+)", url)
    if ashby_match:
        return ashby_match.group(1)
    return None
