"""Career pages scraper — auto-discovers jobs from known ATS platforms (Greenhouse, Lever, Ashby)."""

from __future__ import annotations

import json
import logging
import re
from urllib.parse import quote_plus

import httpx
from bs4 import BeautifulSoup

from ..config import AppConfig
from ..models import Job, JobSource
from .base import BaseScraper
from .rate_limiter import RateLimiter

logger = logging.getLogger(__name__)


class CareerPagesScraper(BaseScraper):
    """Scrape jobs from company career pages using known ATS platform APIs/HTML."""

    def __init__(self, config: AppConfig):
        super().__init__(config)
        self.rate_limiter = RateLimiter(
            delay_min=config.scraper.request_delay_min,
            delay_max=config.scraper.request_delay_max,
        )
        self.location_keywords = [
            kw.lower() for kw in
            config.user_profile.location.replace(",", " ").split()
        ]
        self.role_keywords = [r.lower() for r in config.user_profile.target_roles]

    async def scrape(self) -> list[Job]:
        """Scrape jobs from companies discovered in the database."""
        from ..database import Database

        # Get unique companies from existing scraped jobs
        with Database() as db:
            all_jobs = db.get_all_jobs(active_only=True)
            companies = {j.company for j in all_jobs}

        if not companies:
            logger.info("[CareerPages] No companies discovered yet — run other scrapers first")
            return []

        jobs: list[Job] = []
        async with httpx.AsyncClient(timeout=20, follow_redirects=True) as client:
            for company in sorted(companies):
                try:
                    company_jobs = await self._scrape_company(client, company)
                    jobs.extend(company_jobs)
                except Exception as e:
                    logger.debug(f"[CareerPages] {company}: {e}")

        logger.info(f"[CareerPages] Found {len(jobs)} jobs from {len(companies)} companies")
        return jobs

    async def _scrape_company(self, client: httpx.AsyncClient, company: str) -> list[Job]:
        """Try to find and scrape a company's career page across known ATS platforms."""
        slug = self._company_to_slug(company)
        jobs: list[Job] = []

        # Try Greenhouse API (best — free JSON API)
        gh_jobs = await self._try_greenhouse(client, slug, company)
        if gh_jobs:
            return gh_jobs

        # Try Lever
        lever_jobs = await self._try_lever(client, slug, company)
        if lever_jobs:
            return lever_jobs

        # Try Ashby
        ashby_jobs = await self._try_ashby(client, slug, company)
        if ashby_jobs:
            return ashby_jobs

        return jobs

    async def _try_greenhouse(self, client: httpx.AsyncClient, slug: str, company: str) -> list[Job]:
        """Try Greenhouse's public JSON API."""
        url = f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs"
        await self.rate_limiter.wait(url)

        try:
            resp = await client.get(url)
            if resp.status_code != 200:
                # Try alternate slugs
                for alt_slug in self._slug_variants(slug):
                    alt_url = f"https://boards-api.greenhouse.io/v1/boards/{alt_slug}/jobs"
                    await self.rate_limiter.wait(alt_url)
                    resp = await client.get(alt_url)
                    if resp.status_code == 200:
                        break
                else:
                    return []

            data = resp.json()
            jobs_data = data.get("jobs", [])
            self.rate_limiter.record_success(url)

            jobs: list[Job] = []
            for jd in jobs_data:
                title = jd.get("title", "")
                location_name = jd.get("location", {}).get("name", "")

                if not self._is_relevant(title, location_name):
                    continue

                # Get full description
                desc_url = f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs/{jd['id']}"
                desc = ""
                try:
                    await self.rate_limiter.wait(desc_url)
                    desc_resp = await client.get(desc_url)
                    if desc_resp.status_code == 200:
                        desc_data = desc_resp.json()
                        # Description is HTML, strip tags
                        raw_html = desc_data.get("content", "")
                        desc = BeautifulSoup(raw_html, "lxml").get_text(separator="\n").strip()
                except Exception:
                    pass

                jobs.append(Job(
                    title=title,
                    company=company,
                    location=location_name or "Unknown",
                    url=jd.get("absolute_url", f"https://boards.greenhouse.io/{slug}/jobs/{jd['id']}"),
                    source=JobSource.GREENHOUSE,
                    description=desc or f"{title} at {company}",
                    source_urls=[jd.get("absolute_url", "")],
                ))

            return jobs
        except Exception as e:
            logger.debug(f"[Greenhouse] {company} ({slug}): {e}")
            return []

    async def _try_lever(self, client: httpx.AsyncClient, slug: str, company: str) -> list[Job]:
        """Try Lever's public job listings page."""
        url = f"https://jobs.lever.co/{slug}"
        await self.rate_limiter.wait(url)

        try:
            resp = await client.get(url)
            if resp.status_code != 200:
                return []

            self.rate_limiter.record_success(url)
            soup = BeautifulSoup(resp.text, "lxml")

            jobs: list[Job] = []
            postings = soup.select("div.posting")
            for posting in postings:
                title_el = posting.select_one("h5, a.posting-title")
                location_el = posting.select_one("span.sort-by-location, span.posting-categories .location")
                link_el = posting.select_one("a.posting-btn-submit, a.posting-title")

                if not title_el:
                    continue

                title = title_el.get_text(strip=True)
                location_name = location_el.get_text(strip=True) if location_el else ""
                href = link_el.get("href", "") if link_el else ""

                if not self._is_relevant(title, location_name):
                    continue

                jobs.append(Job(
                    title=title,
                    company=company,
                    location=location_name or "Unknown",
                    url=href or url,
                    source=JobSource.LEVER,
                    description=f"{title} at {company}",
                    source_urls=[href or url],
                ))

            return jobs
        except Exception as e:
            logger.debug(f"[Lever] {company} ({slug}): {e}")
            return []

    async def _try_ashby(self, client: httpx.AsyncClient, slug: str, company: str) -> list[Job]:
        """Try Ashby's public job board."""
        url = f"https://jobs.ashbyhq.com/{slug}"
        await self.rate_limiter.wait(url)

        try:
            resp = await client.get(url)
            if resp.status_code != 200:
                return []

            self.rate_limiter.record_success(url)
            soup = BeautifulSoup(resp.text, "lxml")

            jobs: list[Job] = []
            # Ashby renders job listings in the HTML
            for link in soup.select("a[href*='/jobs/']"):
                title = link.get_text(strip=True)
                href = link.get("href", "")
                if not href.startswith("http"):
                    href = f"https://jobs.ashbyhq.com{href}"

                if not self._is_relevant(title, ""):
                    continue

                jobs.append(Job(
                    title=title,
                    company=company,
                    location="Unknown",
                    url=href,
                    source=JobSource.CAREER_PAGE,
                    description=f"{title} at {company}",
                    source_urls=[href],
                ))

            return jobs
        except Exception as e:
            logger.debug(f"[Ashby] {company} ({slug}): {e}")
            return []

    def _company_to_slug(self, company: str) -> str:
        """Convert company name to URL slug."""
        slug = company.lower()
        slug = re.sub(r"[^a-z0-9\s-]", "", slug)
        slug = re.sub(r"\s+", "-", slug.strip())
        slug = re.sub(r"-+", "-", slug)
        return slug

    def _slug_variants(self, slug: str) -> list[str]:
        """Generate alternative slug variants for ATS platforms."""
        variants = [
            slug.replace("-", ""),  # "my-company" -> "mycompany"
            slug.replace("-", ""),  # same
        ]
        # If slug has common suffixes, try without
        for suffix in ["-inc", "-co", "-labs", "-io", "-ai", "-hq"]:
            if slug.endswith(suffix):
                variants.append(slug[:-len(suffix)])
        return [v for v in variants if v and v != slug]

    def _is_relevant(self, title: str, location: str) -> bool:
        """Check if a job posting is relevant based on title and location keywords."""
        title_lower = title.lower()
        location_lower = location.lower()

        # Check if the role is relevant
        role_match = any(kw in title_lower for kw in self.role_keywords) or any(
            kw in title_lower for kw in ["engineer", "developer", "scientist", "analyst"]
        )

        # Check location (or accept if location is unknown/remote)
        location_match = (
            not location
            or "remote" in location_lower
            or any(kw in location_lower for kw in self.location_keywords)
        )

        # Filter out senior/staff roles
        is_senior = any(kw in title_lower for kw in ["senior", "staff", "principal", "lead", "manager", "director", "vp"])

        return role_match and location_match and not is_senior

    async def check_active(self, url: str) -> bool:
        async with httpx.AsyncClient(timeout=15, follow_redirects=True) as client:
            try:
                await self.rate_limiter.wait(url)
                resp = await client.get(url)
                return resp.status_code not in (404, 410)
            except Exception:
                return True
