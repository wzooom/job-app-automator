"""ATS platform prober — probes Greenhouse API, Lever, and Ashby for job listings."""

from __future__ import annotations

import asyncio
import logging
import re
from dataclasses import dataclass, field
from urllib.parse import urlparse

import httpx
from bs4 import BeautifulSoup

from ..config import AppConfig
from ..matcher.claude_cli import call_claude
from ..models import CompanyRecord, Job, JobSource
from ..scraper.rate_limiter import RateLimiter
from .prompts import (
    CAREER_PAGE_JOBS_SCHEMA,
    CAREER_URL_SCHEMA,
    build_career_page_extract_prompt,
    build_career_url_prompt,
)

logger = logging.getLogger(__name__)

SF_BAY_AREA_KEYWORDS = [
    "sf", "san francisco", "bay area", "mountain view", "palo alto",
    "sunnyvale", "cupertino", "menlo park", "redwood city", "san jose",
    "san mateo", "santa clara", "oakland", "berkeley", "fremont",
    "south san francisco", "foster city", "san bruno", "milpitas",
    "california", " ca",
]
REMOTE_KEYWORDS = ["remote", "anywhere", "distributed"]

SENIOR_KEYWORDS = ["senior", "staff", "principal", "lead", "manager", "director", "vp", "head of"]

ROLE_KEYWORDS = ["engineer", "developer", "scientist", "analyst", "swe", "sde"]


@dataclass
class ProbeResult:
    jobs: list[Job] = field(default_factory=list)
    ats_platform: str | None = None
    ats_slug: str | None = None


async def probe_company(
    client: httpx.AsyncClient,
    company: CompanyRecord,
    config: AppConfig,
    rate_limiter: RateLimiter,
) -> ProbeResult:
    """Probe a company's ATS platforms for relevant job listings."""
    slugs = _slugs_from_company(company)

    # Try ATS platforms in priority order based on hint
    ats_order = _get_probe_order(company.ats_platform)

    for ats in ats_order:
        for slug in slugs:
            try:
                if ats == "greenhouse":
                    jobs = await _try_greenhouse(client, slug, company.name, config, rate_limiter)
                elif ats == "lever":
                    jobs = await _try_lever(client, slug, company.name, config, rate_limiter)
                elif ats == "ashby":
                    jobs = await _try_ashby(client, slug, company.name, config, rate_limiter)
                else:
                    continue

                if jobs:
                    return ProbeResult(jobs=jobs, ats_platform=ats, ats_slug=slug)
            except Exception as e:
                logger.debug(f"[{ats}] {company.name}/{slug}: {e}")
                continue

    # All ATS platforms failed — try Claude career URL fallback
    try:
        result = await _career_url_fallback(client, company, config, rate_limiter)
        if result.jobs:
            return result
    except Exception as e:
        logger.debug(f"[career_fallback] {company.name}: {e}")

    return ProbeResult()


def _slugs_from_company(company: CompanyRecord) -> list[str]:
    """Generate slug candidates from company info."""
    slugs: list[str] = []

    # From known ATS slug
    if company.ats_slug:
        slugs.append(company.ats_slug)

    # From domain: stripe.com → "stripe"
    if company.domain:
        domain_slug = company.domain.split(".")[0].lower()
        domain_slug = re.sub(r"[^a-z0-9]", "", domain_slug)
        if domain_slug:
            slugs.append(domain_slug)

    # From company name: "Palo Alto Networks" → "palo-alto-networks", "paloaltonetworks"
    name_slug = re.sub(r"[^a-z0-9\s-]", "", company.name.lower())
    name_slug = re.sub(r"\s+", "-", name_slug.strip())
    name_slug = re.sub(r"-+", "-", name_slug)
    if name_slug:
        slugs.append(name_slug)
        no_dash = name_slug.replace("-", "")
        if no_dash != name_slug:
            slugs.append(no_dash)

    # Deduplicate while preserving order
    return list(dict.fromkeys(slugs))


def _get_probe_order(ats_hint: str | None) -> list[str]:
    """Determine ATS probe order based on hint."""
    all_ats = ["greenhouse", "lever", "ashby"]
    if ats_hint and ats_hint in all_ats:
        # Put hinted ATS first
        return [ats_hint] + [a for a in all_ats if a != ats_hint]
    return all_ats


async def _try_greenhouse(
    client: httpx.AsyncClient,
    slug: str,
    company_name: str,
    config: AppConfig,
    rate_limiter: RateLimiter,
) -> list[Job]:
    """Try Greenhouse's public JSON API."""
    url = f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs"
    await rate_limiter.wait(url)
    resp = await client.get(url)
    if resp.status_code != 200:
        return []

    data = resp.json()
    jobs_data = data.get("jobs", [])
    rate_limiter.record_success(url)

    jobs: list[Job] = []
    for jd in jobs_data:
        title = jd.get("title", "")
        location_name = jd.get("location", {}).get("name", "")

        if not _is_relevant(title, location_name):
            continue

        # Fetch full description
        desc = ""
        job_id = jd.get("id")
        if job_id:
            try:
                desc_url = f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs/{job_id}"
                await rate_limiter.wait(desc_url)
                desc_resp = await client.get(desc_url)
                if desc_resp.status_code == 200:
                    desc_data = desc_resp.json()
                    raw_html = desc_data.get("content", "")
                    desc = BeautifulSoup(raw_html, "lxml").get_text(separator="\n").strip()
            except Exception:
                pass

        apply_url = jd.get("absolute_url", f"https://boards.greenhouse.io/{slug}/jobs/{job_id}")
        jobs.append(Job(
            title=title,
            company=company_name,
            location=location_name or "Unknown",
            url=apply_url,
            source=JobSource.GREENHOUSE,
            description=desc or f"{title} at {company_name}",
            source_urls=[apply_url],
        ))

    return jobs


async def _try_lever(
    client: httpx.AsyncClient,
    slug: str,
    company_name: str,
    config: AppConfig,
    rate_limiter: RateLimiter,
) -> list[Job]:
    """Try Lever's public job listings."""
    url = f"https://jobs.lever.co/{slug}"
    await rate_limiter.wait(url)
    resp = await client.get(url)
    if resp.status_code != 200:
        return []

    rate_limiter.record_success(url)
    soup = BeautifulSoup(resp.text, "lxml")

    jobs: list[Job] = []
    for posting in soup.select("div.posting"):
        title_el = posting.select_one("h5, a.posting-title")
        location_el = posting.select_one("span.sort-by-location, span.posting-categories .location")
        link_el = posting.select_one("a.posting-btn-submit, a.posting-title")

        if not title_el:
            continue

        title = title_el.get_text(strip=True)
        location_name = location_el.get_text(strip=True) if location_el else ""
        href = link_el.get("href", "") if link_el else ""

        if not _is_relevant(title, location_name):
            continue

        jobs.append(Job(
            title=title,
            company=company_name,
            location=location_name or "Unknown",
            url=href or url,
            source=JobSource.LEVER,
            description=f"{title} at {company_name}",  # Enricher will fetch full description later
            source_urls=[href or url],
        ))

    return jobs


async def _try_ashby(
    client: httpx.AsyncClient,
    slug: str,
    company_name: str,
    config: AppConfig,
    rate_limiter: RateLimiter,
) -> list[Job]:
    """Try Ashby's public job board."""
    url = f"https://jobs.ashbyhq.com/{slug}"
    await rate_limiter.wait(url)
    resp = await client.get(url)
    if resp.status_code != 200:
        return []

    rate_limiter.record_success(url)
    soup = BeautifulSoup(resp.text, "lxml")

    jobs: list[Job] = []
    for link in soup.select("a[href*='/jobs/']"):
        title = link.get_text(strip=True)
        href = link.get("href", "")
        if not href.startswith("http"):
            href = f"https://jobs.ashbyhq.com{href}"

        if not _is_relevant(title, ""):
            continue

        jobs.append(Job(
            title=title,
            company=company_name,
            location="Unknown",
            url=href,
            source=JobSource.ASHBY,
            description=f"{title} at {company_name}",
            source_urls=[href],
        ))

    return jobs


async def _career_url_fallback(
    client: httpx.AsyncClient,
    company: CompanyRecord,
    config: AppConfig,
    rate_limiter: RateLimiter,
) -> ProbeResult:
    """Ask Claude for the career page URL, then try to extract jobs."""
    # Use provided career_page_url if available
    career_url = company.career_page_url

    if not career_url:
        # Ask Claude — with 60s hard timeout to prevent hangs
        prompt = build_career_url_prompt(company.name, company.domain)
        try:
            result = await asyncio.wait_for(
                asyncio.to_thread(call_claude, prompt, CAREER_URL_SCHEMA, config.claude),
                timeout=60,
            )
            if isinstance(result, dict):
                career_url = result.get("career_url", "")
        except (asyncio.TimeoutError, Exception) as e:
            logger.debug(f"Claude career URL failed for {company.name}: {e}")
            return ProbeResult()

    if not career_url or not career_url.startswith("http"):
        return ProbeResult()

    # Validate the URL
    try:
        await rate_limiter.wait(career_url)
        resp = await client.get(career_url)
        if resp.status_code != 200:
            return ProbeResult()

        text_lower = resp.text.lower()
        # Validate it's actually a careers page
        career_indicators = ["career", "jobs", "openings", "positions", "apply", "hiring"]
        if not any(indicator in text_lower for indicator in career_indicators):
            return ProbeResult()

        # Extract jobs using Claude — with 60s hard timeout
        target_roles = config.user_profile.target_roles
        prompt = build_career_page_extract_prompt(resp.text[:4000], company.name, target_roles)
        result = await asyncio.wait_for(
            asyncio.to_thread(call_claude, prompt, CAREER_PAGE_JOBS_SCHEMA, config.claude),
            timeout=60,
        )

        if not isinstance(result, dict) or "jobs" not in result:
            return ProbeResult()

        jobs: list[Job] = []
        for entry in result["jobs"]:
            title = entry.get("title", "")
            location_name = entry.get("location", "Unknown")
            url = entry.get("url", "")

            if not title or not url:
                continue
            if not url.startswith("http"):
                # Try to make it absolute
                parsed = urlparse(career_url)
                url = f"{parsed.scheme}://{parsed.netloc}{url}"

            if not _is_relevant(title, location_name):
                continue

            jobs.append(Job(
                title=title,
                company=company.name,
                location=location_name,
                url=url,
                source=JobSource.COMPANY_DISCOVERY,
                description=f"{title} at {company.name}",
                source_urls=[url],
            ))

        return ProbeResult(jobs=jobs, ats_platform="career_page")

    except Exception as e:
        logger.debug(f"Career URL scraping failed for {company.name}: {e}")
        return ProbeResult()


def _is_relevant(title: str, location: str) -> bool:
    """Check if a job is relevant based on title and location."""
    title_lower = title.lower()
    location_lower = location.lower() if location else ""

    # Must be a technical role
    is_technical = any(kw in title_lower for kw in ROLE_KEYWORDS)
    if not is_technical:
        return False

    # Must not be senior
    is_senior = any(kw in title_lower for kw in SENIOR_KEYWORDS)
    if is_senior:
        return False

    # Check location
    if location_lower:
        is_remote = any(kw in location_lower for kw in REMOTE_KEYWORDS)
        is_bay_area = any(kw in location_lower for kw in SF_BAY_AREA_KEYWORDS)
        if not is_remote and not is_bay_area:
            return False

    return True
