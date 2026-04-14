"""Job deduplication — multi-signal matching to merge duplicate postings across sources."""

from __future__ import annotations

import hashlib
import logging
import re
from difflib import SequenceMatcher
from urllib.parse import urlparse, urlunparse, parse_qs, urlencode

from ..database import Database
from ..models import Job

logger = logging.getLogger(__name__)

# Role keywords that indicate distinct positions — never merge if both titles contain different keywords
ROLE_KEYWORDS = {
    "backend", "frontend", "fullstack", "full-stack", "full stack",
    "ml", "machine learning", "data", "ai", "devops", "sre",
    "mobile", "ios", "android", "embedded", "security", "infra",
    "infrastructure", "platform", "cloud", "systems",
}

FUZZY_THRESHOLD = 0.90


def deduplicate_jobs(jobs: list[Job], db: Database) -> int:
    """Find and merge duplicate job postings. Returns count of merges."""
    if len(jobs) < 2:
        return 0

    merged_count = 0
    # Group by normalized key for efficient comparison
    seen: dict[str, Job] = {}  # normalized_key -> canonical job
    url_index: dict[str, str] = {}  # normalized_url -> job_id

    for job in jobs:
        if not job.is_active:
            continue

        norm_url = _normalize_url(job.url)
        norm_key = _normalize_key(job.company, job.title, job.location)

        # Signal 1: Exact URL match
        if norm_url in url_index:
            existing_id = url_index[norm_url]
            if existing_id != job.id:
                _merge_jobs(job.id, existing_id, db, "exact_url")
                merged_count += 1
                continue

        # Signal 2: Exact normalized key match
        if norm_key in seen:
            existing = seen[norm_key]
            if existing.id != job.id:
                _merge_jobs(job.id, existing.id, db, "normalized_key")
                merged_count += 1
                continue

        # Signal 3: Fuzzy match
        matched = False
        for existing_key, existing in seen.items():
            if existing.id == job.id:
                continue

            # Skip if different role keywords
            if _has_distinct_role_keywords(job.title, existing.title):
                continue

            # Fuzzy compare on company + title + location
            candidate = f"{job.company} | {job.title} | {job.location}"
            reference = f"{existing.company} | {existing.title} | {existing.location}"
            similarity = SequenceMatcher(None, candidate.lower(), reference.lower()).ratio()

            if similarity >= FUZZY_THRESHOLD:
                _merge_jobs(job.id, existing.id, db, f"fuzzy_{similarity:.2f}")
                merged_count += 1
                matched = True
                break

        if not matched:
            # Signal 4: Description fingerprint (first 500 chars)
            desc_fp = _description_fingerprint(job.description)
            for existing_key, existing in seen.items():
                if existing.id == job.id:
                    continue
                existing_fp = _description_fingerprint(existing.description)
                if desc_fp and existing_fp and desc_fp == existing_fp:
                    if not _has_distinct_role_keywords(job.title, existing.title):
                        _merge_jobs(job.id, existing.id, db, "description_fingerprint")
                        merged_count += 1
                        matched = True
                        break

        if not matched:
            seen[norm_key] = job
            url_index[norm_url] = job.id

    return merged_count


def _normalize_url(url: str) -> str:
    """Normalize URL by removing tracking params and fragments."""
    parsed = urlparse(url)
    # Remove common tracking params
    params = parse_qs(parsed.query)
    tracking_params = {"utm_source", "utm_medium", "utm_campaign", "ref", "source", "gh_jid", "gh_src"}
    cleaned = {k: v for k, v in params.items() if k.lower() not in tracking_params}
    clean_query = urlencode(cleaned, doseq=True)
    return urlunparse((parsed.scheme, parsed.netloc, parsed.path, "", clean_query, "")).rstrip("/")


def _normalize_key(company: str, title: str, location: str) -> str:
    """Create a normalized comparison key."""
    def norm(s: str) -> str:
        s = s.lower().strip()
        s = re.sub(r"[^a-z0-9\s]", "", s)
        s = re.sub(r"\s+", " ", s)
        return s

    return f"{norm(company)}|{norm(title)}|{norm(location)}"


def _has_distinct_role_keywords(title1: str, title2: str) -> bool:
    """Check if two titles contain different role-specific keywords (meaning they're different roles)."""
    t1_lower = title1.lower()
    t2_lower = title2.lower()

    t1_keywords = {kw for kw in ROLE_KEYWORDS if kw in t1_lower}
    t2_keywords = {kw for kw in ROLE_KEYWORDS if kw in t2_lower}

    # If both have keywords and they're different, these are distinct roles
    if t1_keywords and t2_keywords and t1_keywords != t2_keywords:
        return True

    return False


def _description_fingerprint(description: str) -> str:
    """Create a fingerprint from the first 500 chars of a description."""
    if not description or len(description) < 100:
        return ""
    # Normalize whitespace and lowercase
    normalized = re.sub(r"\s+", " ", description[:500].lower().strip())
    return hashlib.md5(normalized.encode()).hexdigest()


def _merge_jobs(duplicate_id: str, canonical_id: str, db: Database, reason: str):
    """Mark a job as a duplicate of another by assigning the same cluster ID."""
    cluster_id = canonical_id  # Use canonical job's ID as the cluster ID
    db.update_dedup_cluster(duplicate_id, cluster_id)
    db.update_dedup_cluster(canonical_id, cluster_id)
    db.log_event(duplicate_id, "dedup_merged", f"Merged with {canonical_id} ({reason})")
    logger.debug(f"Dedup: merged {duplicate_id[:8]} -> {canonical_id[:8]} ({reason})")
