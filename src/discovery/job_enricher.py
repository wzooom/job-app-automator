"""Job enricher — fetches full descriptions from apply URLs for jobs with stub descriptions."""

from __future__ import annotations

import asyncio
import logging
import re
from urllib.parse import urlparse

import httpx
from bs4 import BeautifulSoup
from rich.progress import Progress

from ..config import AppConfig
from ..database import Database
from ..matcher.claude_cli import call_claude
from ..models import Job
from ..scraper.rate_limiter import RateLimiter

logger = logging.getLogger(__name__)

# Domain patterns for known ATS platforms
GREENHOUSE_PATTERNS = re.compile(
    r"(?:boards|job-boards)\.greenhouse\.io/([^/]+)/jobs/(\d+)"
)
LEVER_DOMAIN = "jobs.lever.co"
ASHBY_DOMAIN = "jobs.ashbyhq.com"
WORKDAY_PATTERN = re.compile(r"[\w-]+\.wd\d+\.myworkdayjobs\.com")

JOB_DESCRIPTION_EXTRACT_SCHEMA = {
    "type": "object",
    "properties": {
        "job_description": {"type": "string"},
        "requirements": {
            "type": "array",
            "items": {"type": "string"},
        },
    },
    "required": ["job_description"],
}


async def enrich_jobs(
    jobs: list[Job],
    config: AppConfig,
    db: Database,
    console=None,
):
    """Fetch full descriptions for jobs with stub descriptions."""
    if not jobs:
        return

    rate_limiter = RateLimiter(
        delay_min=config.scraper.request_delay_min,
        delay_max=config.scraper.request_delay_max,
    )
    semaphore = asyncio.Semaphore(10)
    claude_call_count = 0
    max_claude_calls = config.discovery.max_claude_enrichment_calls
    enriched = 0
    failed = 0

    async with httpx.AsyncClient(timeout=20, follow_redirects=True) as client:

        async def _enrich_one(job: Job):
            nonlocal enriched, failed, claude_call_count
            async with semaphore:
                try:
                    desc = await _fetch_description(
                        client, job.url, rate_limiter, config,
                        claude_call_count, max_claude_calls,
                    )
                    if desc and isinstance(desc, tuple):
                        description, used_claude = desc
                        if used_claude:
                            claude_call_count += 1
                    elif desc:
                        description = desc
                    else:
                        description = None

                    if description and len(description) > 50:
                        db.update_job_description(job.id, description)
                        enriched += 1
                    else:
                        failed += 1
                except Exception as e:
                    logger.debug(f"Enrich failed for {job.url}: {e}")
                    failed += 1

        # Process in batches for progress reporting
        batch_size = config.discovery.enrich_batch_size
        for i in range(0, len(jobs), batch_size):
            batch = jobs[i:i + batch_size]
            if console:
                console.print(f"    Enriching batch {i // batch_size + 1} ({len(batch)} jobs)...")
            await asyncio.gather(*[_enrich_one(j) for j in batch])

    logger.info(f"Enriched {enriched} jobs, {failed} failed, {claude_call_count} Claude calls used")


async def _fetch_description(
    client: httpx.AsyncClient,
    url: str,
    rate_limiter: RateLimiter,
    config: AppConfig,
    claude_call_count: int,
    max_claude_calls: int,
) -> tuple[str, bool] | None:
    """Fetch a job description from a URL. Returns (description, used_claude) or None."""
    # Check domain for known ATS patterns
    parsed = urlparse(url)
    domain = parsed.netloc.lower()

    # Greenhouse API — best case, pure JSON
    gh_match = GREENHOUSE_PATTERNS.search(url)
    if gh_match:
        slug, job_id = gh_match.groups()
        return await _fetch_greenhouse(client, slug, job_id, rate_limiter)

    # Lever
    if LEVER_DOMAIN in domain:
        return await _fetch_lever(client, url, rate_limiter)

    # Ashby
    if ASHBY_DOMAIN in domain:
        return await _fetch_ashby(client, url, rate_limiter)

    # Workday — try meta tags
    if WORKDAY_PATTERN.search(domain):
        return await _fetch_workday(client, url, rate_limiter)

    # Generic: fetch page, try to extract text, fallback to Claude
    return await _fetch_generic(
        client, url, rate_limiter, config,
        claude_call_count, max_claude_calls,
    )


async def _fetch_greenhouse(
    client: httpx.AsyncClient, slug: str, job_id: str, rate_limiter: RateLimiter
) -> tuple[str, bool] | None:
    """Fetch job description from Greenhouse API."""
    api_url = f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs/{job_id}"
    await rate_limiter.wait(api_url)
    try:
        resp = await client.get(api_url)
        if resp.status_code != 200:
            return None
        data = resp.json()
        raw_html = data.get("content", "")
        description = BeautifulSoup(raw_html, "lxml").get_text(separator="\n").strip()
        rate_limiter.record_success(api_url)
        return (description, False) if description else None
    except Exception:
        return None


async def _fetch_lever(
    client: httpx.AsyncClient, url: str, rate_limiter: RateLimiter
) -> tuple[str, bool] | None:
    """Fetch job description from Lever page."""
    await rate_limiter.wait(url)
    try:
        resp = await client.get(url)
        if resp.status_code != 200:
            return None
        soup = BeautifulSoup(resp.text, "lxml")
        # Lever job pages have the description in .posting-page .content or .section-wrapper
        content = soup.select_one(".posting-page .content, .section-wrapper .content")
        if content:
            description = content.get_text(separator="\n").strip()
            rate_limiter.record_success(url)
            return (description, False) if description else None
        # Fallback: get all text from main content area
        main = soup.select_one("main, .posting-page, .content")
        if main:
            return (main.get_text(separator="\n").strip(), False)
        return None
    except Exception:
        return None


async def _fetch_ashby(
    client: httpx.AsyncClient, url: str, rate_limiter: RateLimiter
) -> tuple[str, bool] | None:
    """Fetch job description from Ashby page."""
    await rate_limiter.wait(url)
    try:
        resp = await client.get(url)
        if resp.status_code != 200:
            return None
        soup = BeautifulSoup(resp.text, "lxml")
        # Ashby job description is usually in a div with class containing 'description'
        desc = soup.select_one('[class*="description"], [class*="job-posting-content"], main')
        if desc:
            description = desc.get_text(separator="\n").strip()
            rate_limiter.record_success(url)
            return (description, False) if description else None
        return None
    except Exception:
        return None


async def _fetch_workday(
    client: httpx.AsyncClient, url: str, rate_limiter: RateLimiter
) -> tuple[str, bool] | None:
    """Fetch job description from Workday — try meta tags and JSON-LD."""
    await rate_limiter.wait(url)
    try:
        resp = await client.get(url)
        if resp.status_code != 200:
            return None
        soup = BeautifulSoup(resp.text, "lxml")

        # Try JSON-LD structured data
        for script in soup.find_all("script", type="application/ld+json"):
            try:
                import json
                data = json.loads(script.string)
                if isinstance(data, dict) and "description" in data:
                    desc = BeautifulSoup(data["description"], "lxml").get_text(separator="\n")
                    if desc and len(desc) > 50:
                        rate_limiter.record_success(url)
                        return (desc.strip(), False)
            except Exception:
                continue

        # Try meta description
        meta = soup.find("meta", attrs={"name": "description"})
        if meta and meta.get("content"):
            desc = meta["content"].strip()
            if len(desc) > 50:
                rate_limiter.record_success(url)
                return (desc, False)

        # Try page title as minimal description
        title = soup.find("title")
        if title:
            return (title.get_text(strip=True), False)

        return None
    except Exception:
        return None


async def _fetch_generic(
    client: httpx.AsyncClient,
    url: str,
    rate_limiter: RateLimiter,
    config: AppConfig,
    claude_call_count: int,
    max_claude_calls: int,
) -> tuple[str, bool] | None:
    """Fetch description from an unknown page. Falls back to Claude CLI."""
    await rate_limiter.wait(url)
    try:
        resp = await client.get(url)
        if resp.status_code != 200:
            return None

        # Check final URL domain (after redirects)
        final_url = str(resp.url)
        final_domain = urlparse(final_url).netloc.lower()

        # Re-check for known ATS after redirect
        gh_match = GREENHOUSE_PATTERNS.search(final_url)
        if gh_match:
            slug, job_id = gh_match.groups()
            return await _fetch_greenhouse(client, slug, job_id, rate_limiter)
        if LEVER_DOMAIN in final_domain:
            return await _fetch_lever(client, final_url, rate_limiter)
        if ASHBY_DOMAIN in final_domain:
            return await _fetch_ashby(client, final_url, rate_limiter)

        soup = BeautifulSoup(resp.text, "lxml")

        # Remove nav, header, footer, script, style
        for tag in soup.find_all(["nav", "header", "footer", "script", "style", "noscript"]):
            tag.decompose()

        # Try to find the main content area
        main = soup.select_one("main, article, [role='main'], .job-description, #job-description")
        if main:
            text = main.get_text(separator="\n").strip()
            if len(text) > 100:
                rate_limiter.record_success(url)
                return (text[:5000], False)

        # Get all visible text
        body_text = soup.get_text(separator="\n").strip()
        if len(body_text) > 200:
            # If we have enough text, use it directly
            rate_limiter.record_success(url)
            return (body_text[:5000], False)

        # Claude CLI fallback — only if under the cap
        if claude_call_count < max_claude_calls and len(resp.text) > 100:
            try:
                html_snippet = resp.text[:4000]
                prompt = (
                    "Extract the job description and requirements from this HTML page. "
                    "Return the full job description text.\n\n"
                    f"HTML:\n{html_snippet}"
                )
                result = await asyncio.to_thread(
                    call_claude, prompt, JOB_DESCRIPTION_EXTRACT_SCHEMA, config.claude
                )
                if isinstance(result, dict) and result.get("job_description"):
                    return (result["job_description"], True)
            except Exception as e:
                logger.debug(f"Claude enrichment failed for {url}: {e}")

        return None
    except Exception:
        return None
