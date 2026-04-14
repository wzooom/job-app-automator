"""GitHub curated lists scraper — parses HTML and markdown tables from repos like SimplifyJobs/New-Grad-Positions."""

from __future__ import annotations

import logging
import re
from datetime import datetime

import httpx
from bs4 import BeautifulSoup

from ..config import AppConfig
from ..models import Job, JobSource
from .base import BaseScraper
from .rate_limiter import RateLimiter

logger = logging.getLogger(__name__)

DEFAULT_REPOS = [
    "SimplifyJobs/New-Grad-Positions",
]

SF_BAY_AREA_KEYWORDS = [
    "sf", "san francisco", "bay area", "mountain view", "palo alto",
    "sunnyvale", "cupertino", "menlo park", "redwood city", "san jose",
    "san mateo", "santa clara", "oakland", "berkeley", "fremont",
    "south san francisco", "foster city", "san bruno", "milpitas",
    "daly city", "walnut creek", "pleasanton", "livermore", "hayward",
    "santa cruz", "campbell", "saratoga", "los gatos", "los altos",
    "burlingame", "belmont", "san carlos", "half moon bay",
    "california", " ca",
]
REMOTE_KEYWORDS = ["remote", "anywhere", "distributed"]

# Markdown table header patterns
HEADER_PATTERNS = [
    re.compile(r"company.*role.*location.*link", re.IGNORECASE),
    re.compile(r"company.*position.*location.*apply", re.IGNORECASE),
    re.compile(r"name.*role.*location.*application", re.IGNORECASE),
]


class GitHubListsScraper(BaseScraper):
    def __init__(self, config: AppConfig):
        super().__init__(config)
        self.rate_limiter = RateLimiter(delay_min=1.0, delay_max=2.0)
        self.repos = config.scraper.github_repos or DEFAULT_REPOS
        self.headers = {}
        if config.scraper.github_pat:
            self.headers["Authorization"] = f"token {config.scraper.github_pat}"

    async def scrape(self) -> list[Job]:
        jobs: list[Job] = []
        async with httpx.AsyncClient(headers=self.headers, timeout=30, follow_redirects=True) as client:
            for repo in self.repos:
                try:
                    repo_jobs = await self._scrape_repo(client, repo)
                    jobs.extend(repo_jobs)
                    logger.info(f"[{repo}] Found {len(repo_jobs)} jobs")
                except Exception as e:
                    logger.error(f"[{repo}] Failed to scrape: {e}")
        return jobs

    async def _scrape_repo(self, client: httpx.AsyncClient, repo: str) -> list[Job]:
        """Scrape a single GitHub repo for job listings."""
        for branch in ["dev", "main", "master"]:
            for path in ["README.md"]:
                url = f"https://raw.githubusercontent.com/{repo}/{branch}/{path}"
                await self.rate_limiter.wait(url)
                resp = await client.get(url)
                if resp.status_code == 200:
                    content = resp.text
                    self.rate_limiter.record_success(url)
                    # Try HTML tables first (SimplifyJobs format), then markdown tables
                    jobs = self._parse_html_tables(content, repo)
                    if not jobs:
                        jobs = self._parse_markdown_tables(content, repo)
                    if not jobs:
                        jobs = self._parse_links_fallback(content, repo)
                    return jobs

        logger.warning(f"[{repo}] Could not find README on any branch")
        return []

    def _parse_html_tables(self, content: str, repo: str) -> list[Job]:
        """Parse HTML <table> elements embedded in markdown (SimplifyJobs format)."""
        if "<table" not in content:
            return []

        soup = BeautifulSoup(content, "lxml")
        jobs: list[Job] = []

        for table in soup.find_all("table"):
            # Identify columns from <th> headers
            headers = [th.get_text(strip=True).lower() for th in table.find_all("th")]
            col_map = self._map_html_columns(headers)

            for row in table.find_all("tr"):
                cells = row.find_all("td")
                if len(cells) < 3:
                    continue

                job = self._parse_html_row(cells, col_map, repo)
                if job:
                    jobs.append(job)

        return jobs

    def _map_html_columns(self, headers: list[str]) -> dict[str, int]:
        """Map column indices from HTML table headers."""
        col_map: dict[str, int] = {}
        for i, h in enumerate(headers):
            if any(w in h for w in ["company", "name", "employer"]):
                col_map["company"] = i
            elif any(w in h for w in ["role", "position", "title", "job"]):
                col_map["title"] = i
            elif any(w in h for w in ["location", "loc"]):
                col_map["location"] = i
            elif any(w in h for w in ["application", "apply", "link"]):
                col_map["url"] = i
            elif any(w in h for w in ["date", "age"]):
                col_map["date"] = i
        return col_map

    def _parse_html_row(self, cells, col_map: dict[str, int], repo: str) -> Job | None:
        """Parse a single HTML <tr> row into a Job."""
        try:
            # Company: extract text from first <a> tag in company cell
            company_cell = cells[col_map.get("company", 0)]
            company_link = company_cell.find("a")
            company = company_link.get_text(strip=True) if company_link else company_cell.get_text(strip=True)

            # Title: plain text
            title_cell = cells[col_map.get("title", 1)]
            title = title_cell.get_text(strip=True)

            # Location: plain text (may contain <br> tags)
            location_cell = cells[col_map.get("location", 2)]
            # Replace <br> with comma for readability
            for br in location_cell.find_all("br"):
                br.replace_with(", ")
            location = location_cell.get_text(strip=True)

            # URL: find the first application link (not simplify.jobs links)
            url_cell = cells[col_map.get("url", 3)] if len(cells) > col_map.get("url", 3) else cells[-1]
            url = self._extract_application_url(url_cell)

            # Check for closed/locked positions
            cell_text = url_cell.get_text(strip=True)
            if "🔒" in cell_text or not url:
                return None

            if not company or not title:
                return None

            # Clean up company name — remove emojis and special markers
            company = re.sub(r"[🔥🛂🇺🇸🎓↳⬇️]", "", company).strip()

            # Skip rows where company is empty (sub-entries marked with ↳)
            if not company:
                return None

            # Location pre-filter: skip jobs clearly outside SF Bay Area
            if not self._is_location_relevant(location):
                return None

            return Job(
                title=title,
                company=company,
                location=location or "Unknown",
                url=url,
                source=JobSource.GITHUB_LIST,
                description=f"Found on GitHub ({repo}). Apply at: {url}",
                source_urls=[url],
            )
        except (IndexError, KeyError) as e:
            logger.debug(f"Failed to parse row: {e}")
            return None

    def _extract_application_url(self, cell) -> str | None:
        """Extract the actual application URL from an HTML cell (skip simplify.jobs tracking links)."""
        for link in cell.find_all("a", href=True):
            href = link["href"]
            # Skip Simplify tracking links and image-only links
            if "simplify.jobs" in href:
                continue
            if href.startswith("http"):
                return href
        # Fallback: return any href
        first_link = cell.find("a", href=True)
        if first_link and first_link["href"].startswith("http"):
            return first_link["href"]
        return None

    def _parse_markdown_tables(self, content: str, repo: str) -> list[Job]:
        """Parse standard markdown table format."""
        jobs: list[Job] = []
        lines = content.split("\n")
        in_table = False
        col_map: dict[str, int] = {}

        for line in lines:
            stripped = line.strip()

            if "|" in stripped and not in_table:
                cells = [c.strip() for c in stripped.split("|") if c.strip()]
                if len(cells) >= 3 and any(p.search(stripped) for p in HEADER_PATTERNS):
                    col_map = self._map_md_columns(cells)
                    in_table = True
                    continue

            if in_table and re.match(r"^\|[\s\-:|]+\|$", stripped):
                continue

            if in_table and "|" in stripped:
                cells = [c.strip() for c in stripped.split("|") if c.strip()]
                if len(cells) >= 3:
                    job = self._parse_md_row(cells, col_map, repo)
                    if job:
                        jobs.append(job)
                else:
                    in_table = False
            elif in_table and "|" not in stripped:
                in_table = False

        return jobs

    def _map_md_columns(self, headers: list[str]) -> dict[str, int]:
        col_map: dict[str, int] = {}
        for i, h in enumerate(headers):
            h_lower = h.lower()
            if any(w in h_lower for w in ["company", "name"]):
                col_map["company"] = i
            elif any(w in h_lower for w in ["role", "position", "title"]):
                col_map["title"] = i
            elif "location" in h_lower:
                col_map["location"] = i
            elif any(w in h_lower for w in ["link", "apply", "application"]):
                col_map["url"] = i
        return col_map

    def _parse_md_row(self, cells: list[str], col_map: dict[str, int], repo: str) -> Job | None:
        try:
            company = self._strip_md_formatting(cells[col_map.get("company", 0)])
            title = self._strip_md_formatting(cells[col_map.get("title", 1)])
            location = self._strip_md_formatting(cells[col_map.get("location", 2)])
            url_cell = cells[col_map.get("url", min(3, len(cells) - 1))]

            url = self._extract_md_url(url_cell)
            if not url:
                return None
            if any(m in url_cell.lower() for m in ["🔒", "closed"]):
                return None
            if not company or not title:
                return None

            return Job(
                title=title, company=company, location=location or "Unknown",
                url=url, source=JobSource.GITHUB_LIST,
                description=f"Found on GitHub ({repo}). Apply at: {url}",
                source_urls=[url],
            )
        except (IndexError, KeyError):
            return None

    def _strip_md_formatting(self, cell: str) -> str:
        text = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", cell)
        text = re.sub(r"[*_]+", "", text)
        text = re.sub(r"[🔒🛂↳⬇️🔥🇺🇸🎓]", "", text)
        return text.strip()

    def _extract_md_url(self, cell: str) -> str | None:
        md_match = re.search(r"\[([^\]]*)\]\(([^)]+)\)", cell)
        if md_match:
            url = md_match.group(2).strip()
            if url.startswith("http"):
                return url
        url_match = re.search(r"(https?://[^\s)<>]+)", cell)
        if url_match:
            return url_match.group(1)
        return None

    def _parse_links_fallback(self, content: str, repo: str) -> list[Job]:
        """Fallback: parse job links from non-table content."""
        jobs: list[Job] = []
        for line in content.split("\n"):
            if "http" not in line:
                continue
            urls = re.findall(r"(https?://[^\s)<>\"]+)", line)
            for url in urls:
                if any(d in url for d in [
                    "lever.co", "greenhouse.io", "workday", "jobs.", "careers.",
                    "ashbyhq.com", "indeed.com", "linkedin.com/jobs",
                ]):
                    text = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", line)
                    text = re.sub(r"https?://\S+", "", text).strip(" -|*")
                    parts = [p.strip() for p in re.split(r"[|\-–—]", text) if p.strip()]
                    company = parts[0] if parts else "Unknown"
                    title = parts[1] if len(parts) > 1 else "Software Engineer"
                    jobs.append(Job(
                        title=title, company=company, location="Unknown",
                        url=url, source=JobSource.GITHUB_LIST,
                        description=f"Found on GitHub ({repo}). Apply at: {url}",
                        source_urls=[url],
                    ))
        return jobs

    def _is_location_relevant(self, location: str) -> bool:
        """Check if a job location is in SF Bay Area, Remote, or Unknown."""
        if not location or location == "Unknown":
            return True  # Keep unknowns — might be relevant
        loc_lower = location.lower()
        if any(kw in loc_lower for kw in REMOTE_KEYWORDS):
            return True
        if any(kw in loc_lower for kw in SF_BAY_AREA_KEYWORDS):
            return True
        return False

    async def check_active(self, url: str) -> bool:
        async with httpx.AsyncClient(timeout=15, follow_redirects=True) as client:
            try:
                await self.rate_limiter.wait(url)
                resp = await client.get(url)
                self.rate_limiter.record_success(url)
                if resp.status_code in (404, 410):
                    return False
                text = resp.text.lower()
                closed_indicators = [
                    "no longer available", "position has been filled",
                    "this job has expired", "job not found", "this position is closed",
                ]
                return not any(i in text for i in closed_indicators)
            except Exception:
                return True
