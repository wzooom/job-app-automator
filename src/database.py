"""SQLite database for job storage, audit logging, and scrape run tracking."""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime
from pathlib import Path

from .config import DATA_DIR
from .models import Job, JobStatus

DB_PATH = DATA_DIR / "jobs.db"

SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
    id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    company TEXT NOT NULL,
    location TEXT NOT NULL,
    url TEXT NOT NULL,
    source TEXT NOT NULL,
    description TEXT NOT NULL,
    requirements TEXT NOT NULL DEFAULT '[]',
    company_size TEXT,
    posted_date TEXT,
    scraped_at TEXT NOT NULL,
    is_active INTEGER NOT NULL DEFAULT 1,
    consecutive_fail_count INTEGER NOT NULL DEFAULT 0,
    match_score REAL,
    match_reasoning TEXT,
    matching_skills TEXT NOT NULL DEFAULT '[]',
    missing_skills TEXT NOT NULL DEFAULT '[]',
    status TEXT NOT NULL DEFAULT 'new',
    scheduled_date TEXT,
    resume_path TEXT,
    priority TEXT NOT NULL DEFAULT 'low',
    dedup_cluster_id TEXT,
    source_urls TEXT NOT NULL DEFAULT '[]',
    applied_date TEXT,
    notes TEXT NOT NULL DEFAULT '',
    resume_suggestions TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS companies (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    slug TEXT NOT NULL,
    domain TEXT,
    ats_platform TEXT,
    ats_slug TEXT,
    estimated_size TEXT,
    career_page_url TEXT,
    last_scraped TEXT,
    jobs_found INTEGER NOT NULL DEFAULT 0,
    source TEXT NOT NULL DEFAULT 'github_list',
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_companies_last_scraped ON companies(last_scraped);

CREATE TABLE IF NOT EXISTS scrape_runs (
    run_id INTEGER PRIMARY KEY AUTOINCREMENT,
    timestamp TEXT NOT NULL,
    source TEXT NOT NULL,
    jobs_found INTEGER NOT NULL DEFAULT 0,
    new_jobs INTEGER NOT NULL DEFAULT 0,
    dead_jobs INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS audit_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    timestamp TEXT NOT NULL,
    job_id TEXT,
    event TEXT NOT NULL,
    details TEXT
);
"""


class Database:
    def __init__(self, db_path: Path | None = None):
        self.db_path = db_path or DB_PATH
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn: sqlite3.Connection | None = None

    def connect(self) -> sqlite3.Connection:
        if self._conn is None:
            self._conn = sqlite3.connect(str(self.db_path))
            self._conn.row_factory = sqlite3.Row
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.execute("PRAGMA busy_timeout=5000")
            self._conn.executescript(SCHEMA)
            self._migrate()
        return self._conn

    def _migrate(self):
        """Add columns that may be missing from older databases."""
        conn = self._conn
        cursor = conn.execute("PRAGMA table_info(jobs)")
        existing_cols = {row["name"] for row in cursor.fetchall()}
        if "applied_date" not in existing_cols:
            conn.execute("ALTER TABLE jobs ADD COLUMN applied_date TEXT")
        if "notes" not in existing_cols:
            conn.execute("ALTER TABLE jobs ADD COLUMN notes TEXT NOT NULL DEFAULT ''")
        if "resume_suggestions" not in existing_cols:
            conn.execute("ALTER TABLE jobs ADD COLUMN resume_suggestions TEXT NOT NULL DEFAULT ''")
        conn.commit()

    def close(self):
        if self._conn:
            self._conn.close()
            self._conn = None

    def __enter__(self):
        self.connect()
        return self

    def __exit__(self, *args):
        self.close()

    # --- Job CRUD ---

    def upsert_job(self, job: Job) -> bool:
        """Insert or update a job. Returns True if this was a new insert."""
        conn = self.connect()
        cursor = conn.execute(
            """
            INSERT INTO jobs (
                id, title, company, location, url, source, description,
                requirements, company_size, posted_date, scraped_at, is_active,
                consecutive_fail_count, match_score, match_reasoning,
                matching_skills, missing_skills, status, scheduled_date,
                resume_path, priority, dedup_cluster_id, source_urls,
                applied_date, notes
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(id) DO UPDATE SET
                scraped_at = excluded.scraped_at,
                consecutive_fail_count = 0,
                is_active = 1
            """,
            (
                job.id,
                job.title,
                job.company,
                job.location,
                job.url,
                job.source.value,
                job.description,
                json.dumps(job.requirements),
                job.company_size,
                job.posted_date.isoformat() if job.posted_date else None,
                job.scraped_at.isoformat(),
                int(job.is_active),
                job.consecutive_fail_count,
                job.match_score,
                job.match_reasoning,
                json.dumps(job.matching_skills),
                json.dumps(job.missing_skills),
                job.status.value,
                job.scheduled_date.isoformat() if job.scheduled_date else None,
                job.resume_path,
                job.priority.value,
                job.dedup_cluster_id,
                json.dumps(job.source_urls),
                job.applied_date,
                job.notes,
            ),
        )
        conn.commit()
        return cursor.rowcount > 0 and cursor.lastrowid is not None

    def get_job(self, job_id: str) -> Job | None:
        conn = self.connect()
        row = conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
        if row is None:
            return None
        return self._row_to_job(row)

    def get_all_jobs(self, active_only: bool = False) -> list[Job]:
        conn = self.connect()
        query = "SELECT * FROM jobs"
        if active_only:
            query += " WHERE is_active = 1"
        query += " ORDER BY scraped_at DESC"
        rows = conn.execute(query).fetchall()
        return [self._row_to_job(r) for r in rows]

    def get_unscored_jobs(self) -> list[Job]:
        conn = self.connect()
        rows = conn.execute(
            "SELECT * FROM jobs WHERE match_score IS NULL AND is_active = 1 AND status = 'new'"
        ).fetchall()
        return [self._row_to_job(r) for r in rows]

    def get_jobs_needing_suggestions(self, threshold: float = 50.0) -> list[Job]:
        """Jobs that are qualified but don't have resume suggestions yet."""
        conn = self.connect()
        rows = conn.execute(
            "SELECT * FROM jobs WHERE match_score >= ? "
            "AND (resume_suggestions IS NULL OR resume_suggestions = '') "
            "AND is_active = 1 AND status IN ('scored', 'qualified', 'scheduled', 'resume_tailored') "
            "ORDER BY match_score DESC",
            (threshold,),
        ).fetchall()
        return [self._row_to_job(r) for r in rows]

    def update_job_suggestions(self, job_id: str, suggestions: str):
        """Store resume suggestions as markdown text."""
        conn = self.connect()
        conn.execute(
            "UPDATE jobs SET resume_suggestions = ? WHERE id = ?",
            (suggestions, job_id),
        )
        conn.commit()

    def get_scheduled_jobs(self) -> list[Job]:
        conn = self.connect()
        rows = conn.execute(
            "SELECT * FROM jobs WHERE scheduled_date IS NOT NULL AND is_active = 1 "
            "ORDER BY scheduled_date, match_score DESC"
        ).fetchall()
        return [self._row_to_job(r) for r in rows]

    def update_job_score(
        self,
        job_id: str,
        score: float,
        reasoning: str,
        matching_skills: list[str],
        missing_skills: list[str],
        priority: str = "low",
    ):
        conn = self.connect()
        new_status = "qualified" if score >= 50 else "scored"
        conn.execute(
            """
            UPDATE jobs SET match_score = ?, match_reasoning = ?,
            matching_skills = ?, missing_skills = ?,
            status = ?, priority = ?
            WHERE id = ?
            """,
            (
                score,
                reasoning,
                json.dumps(matching_skills),
                json.dumps(missing_skills),
                new_status,
                priority,
                job_id,
            ),
        )
        conn.commit()

    def update_job_status(self, job_id: str, status: JobStatus):
        conn = self.connect()
        conn.execute(
            "UPDATE jobs SET status = ? WHERE id = ?", (status.value, job_id)
        )
        conn.commit()

    def update_job_schedule(self, job_id: str, scheduled_date: str):
        conn = self.connect()
        conn.execute(
            "UPDATE jobs SET scheduled_date = ?, status = ? WHERE id = ?",
            (scheduled_date, JobStatus.SCHEDULED.value, job_id),
        )
        conn.commit()

    def mark_job_dead(self, job_id: str):
        conn = self.connect()
        conn.execute(
            "UPDATE jobs SET is_active = 0, status = ? WHERE id = ?",
            (JobStatus.DEAD.value, job_id),
        )
        conn.commit()
        self.log_event(job_id, "removed", "Job posting no longer active")

    def increment_fail_count(self, job_id: str) -> int:
        """Increment consecutive_fail_count and return new value."""
        conn = self.connect()
        conn.execute(
            "UPDATE jobs SET consecutive_fail_count = consecutive_fail_count + 1 WHERE id = ?",
            (job_id,),
        )
        conn.commit()
        row = conn.execute(
            "SELECT consecutive_fail_count FROM jobs WHERE id = ?", (job_id,)
        ).fetchone()
        return row["consecutive_fail_count"] if row else 0

    def reset_fail_count(self, job_id: str):
        conn = self.connect()
        conn.execute(
            "UPDATE jobs SET consecutive_fail_count = 0 WHERE id = ?", (job_id,)
        )
        conn.commit()

    def update_dedup_cluster(self, job_id: str, cluster_id: str):
        conn = self.connect()
        conn.execute(
            "UPDATE jobs SET dedup_cluster_id = ? WHERE id = ?",
            (cluster_id, job_id),
        )
        conn.commit()

    def get_job_count(self, active_only: bool = False) -> int:
        conn = self.connect()
        query = "SELECT COUNT(*) as cnt FROM jobs"
        if active_only:
            query += " WHERE is_active = 1"
        return conn.execute(query).fetchone()["cnt"]

    def get_status_counts(self) -> dict[str, int]:
        conn = self.connect()
        rows = conn.execute(
            "SELECT status, COUNT(*) as cnt FROM jobs WHERE is_active = 1 GROUP BY status"
        ).fetchall()
        return {row["status"]: row["cnt"] for row in rows}

    def update_job_applied(self, job_id: str, applied_date: str, notes: str = ""):
        """Mark a job as applied with date and optional notes."""
        conn = self.connect()
        conn.execute(
            "UPDATE jobs SET status = 'applied', applied_date = ?, notes = ? WHERE id = ?",
            (applied_date, notes, job_id),
        )
        conn.commit()
        self.log_event(job_id, "applied", f"Applied on {applied_date}")

    def update_job_notes(self, job_id: str, notes: str):
        """Update notes for a job without changing status."""
        conn = self.connect()
        conn.execute("UPDATE jobs SET notes = ? WHERE id = ?", (notes, job_id))
        conn.commit()

    def update_job_response(self, job_id: str, status: str):
        """Update job response status (rejected, interview, offer)."""
        conn = self.connect()
        conn.execute("UPDATE jobs SET status = ? WHERE id = ?", (status, job_id))
        conn.commit()
        self.log_event(job_id, "response", f"Status changed to {status}")

    def get_scheduled_jobs_by_week(self, week_start: str) -> list[Job]:
        """Get scheduled jobs for a specific week (Mon-Fri)."""
        conn = self.connect()
        rows = conn.execute(
            """
            SELECT * FROM jobs
            WHERE scheduled_date >= ? AND scheduled_date < date(?, '+7 days')
            AND is_active = 1
            ORDER BY scheduled_date,
                CASE priority WHEN 'high' THEN 0 WHEN 'medium' THEN 1 ELSE 2 END,
                match_score DESC
            """,
            (week_start, week_start),
        ).fetchall()
        return [self._row_to_job(r) for r in rows]

    def get_schedule_date_range(self) -> tuple[str | None, str | None]:
        """Get the earliest and latest scheduled dates."""
        conn = self.connect()
        row = conn.execute(
            "SELECT MIN(scheduled_date) as min_date, MAX(scheduled_date) as max_date "
            "FROM jobs WHERE scheduled_date IS NOT NULL AND is_active = 1"
        ).fetchone()
        return (row["min_date"], row["max_date"]) if row else (None, None)

    def get_jobs_with_stub_descriptions(self) -> list[Job]:
        """Get jobs that only have stub descriptions (need enrichment)."""
        conn = self.connect()
        rows = conn.execute(
            "SELECT * FROM jobs WHERE description LIKE 'Found on GitHub%' AND is_active = 1"
        ).fetchall()
        return [self._row_to_job(r) for r in rows]

    def update_job_description(self, job_id: str, description: str):
        """Update a job's description (for enrichment)."""
        conn = self.connect()
        conn.execute(
            "UPDATE jobs SET description = ? WHERE id = ?", (description, job_id)
        )
        conn.commit()

    def count_qualified(self, threshold: float = 50.0) -> int:
        """Count qualified active jobs above score threshold."""
        conn = self.connect()
        row = conn.execute(
            "SELECT COUNT(*) as cnt FROM jobs WHERE match_score >= ? AND is_active = 1",
            (threshold,),
        ).fetchone()
        return row["cnt"]

    # --- Company CRUD ---

    def upsert_company(self, company) -> bool:
        """Insert or update a company. Returns True if new."""
        from .models import CompanyRecord
        conn = self.connect()
        cursor = conn.execute(
            """
            INSERT INTO companies (
                id, name, slug, domain, ats_platform, ats_slug,
                estimated_size, career_page_url, last_scraped, jobs_found,
                source, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(id) DO UPDATE SET
                domain = COALESCE(excluded.domain, companies.domain),
                ats_platform = COALESCE(excluded.ats_platform, companies.ats_platform),
                ats_slug = COALESCE(excluded.ats_slug, companies.ats_slug),
                estimated_size = COALESCE(excluded.estimated_size, companies.estimated_size),
                career_page_url = COALESCE(excluded.career_page_url, companies.career_page_url)
            """,
            (
                company.id,
                company.name,
                company.slug,
                company.domain,
                company.ats_platform,
                company.ats_slug,
                company.estimated_size,
                company.career_page_url,
                company.last_scraped.isoformat() if company.last_scraped else None,
                company.jobs_found,
                company.source,
                company.created_at.isoformat(),
            ),
        )
        conn.commit()
        return cursor.rowcount > 0

    def get_unscraped_companies(self, limit: int = 50) -> list:
        """Get companies not yet scraped today."""
        from .models import CompanyRecord
        conn = self.connect()
        rows = conn.execute(
            """
            SELECT * FROM companies
            WHERE last_scraped IS NULL OR date(last_scraped) < date('now', 'localtime')
            ORDER BY
                CASE estimated_size
                    WHEN 'enterprise' THEN 0
                    WHEN 'large' THEN 1
                    WHEN 'mid' THEN 2
                    WHEN 'startup' THEN 3
                    ELSE 4
                END
            LIMIT ?
            """,
            (limit,),
        ).fetchall()
        return [self._row_to_company(r) for r in rows]

    def mark_company_scraped(
        self, company_id: str, ats_platform: str | None, ats_slug: str | None, jobs_found: int
    ):
        conn = self.connect()
        conn.execute(
            """
            UPDATE companies SET
                last_scraped = ?,
                ats_platform = COALESCE(?, companies.ats_platform),
                ats_slug = COALESCE(?, companies.ats_slug),
                jobs_found = ?
            WHERE id = ?
            """,
            (datetime.now().isoformat(), ats_platform, ats_slug, jobs_found, company_id),
        )
        conn.commit()

    def get_all_company_names(self) -> set[str]:
        conn = self.connect()
        rows = conn.execute("SELECT name FROM companies").fetchall()
        return {row["name"] for row in rows}

    def get_company_count(self) -> int:
        conn = self.connect()
        return conn.execute("SELECT COUNT(*) as cnt FROM companies").fetchone()["cnt"]

    @staticmethod
    def _row_to_company(row: sqlite3.Row):
        from .models import CompanyRecord
        return CompanyRecord(
            name=row["name"],
            slug=row["slug"],
            domain=row["domain"],
            ats_platform=row["ats_platform"],
            ats_slug=row["ats_slug"],
            estimated_size=row["estimated_size"],
            career_page_url=row["career_page_url"],
            last_scraped=datetime.fromisoformat(row["last_scraped"]) if row["last_scraped"] else None,
            jobs_found=row["jobs_found"],
            source=row["source"],
            created_at=datetime.fromisoformat(row["created_at"]),
        )

    # --- Scrape runs ---

    def log_scrape_run(self, source: str, jobs_found: int, new_jobs: int, dead_jobs: int = 0):
        conn = self.connect()
        conn.execute(
            "INSERT INTO scrape_runs (timestamp, source, jobs_found, new_jobs, dead_jobs) VALUES (?, ?, ?, ?, ?)",
            (datetime.now().isoformat(), source, jobs_found, new_jobs, dead_jobs),
        )
        conn.commit()

    # --- Audit log ---

    def log_event(self, job_id: str | None, event: str, details: str = ""):
        conn = self.connect()
        conn.execute(
            "INSERT INTO audit_log (timestamp, job_id, event, details) VALUES (?, ?, ?, ?)",
            (datetime.now().isoformat(), job_id, event, details),
        )
        conn.commit()

    # --- Helpers ---

    @staticmethod
    def _row_to_job(row: sqlite3.Row) -> Job:
        from .models import JobSource, PriorityLevel

        return Job(
            title=row["title"],
            company=row["company"],
            location=row["location"],
            url=row["url"],
            source=JobSource(row["source"]),
            description=row["description"],
            requirements=json.loads(row["requirements"]),
            company_size=row["company_size"],
            posted_date=row["posted_date"],
            scraped_at=datetime.fromisoformat(row["scraped_at"]),
            is_active=bool(row["is_active"]),
            consecutive_fail_count=row["consecutive_fail_count"],
            match_score=row["match_score"],
            match_reasoning=row["match_reasoning"],
            matching_skills=json.loads(row["matching_skills"]),
            missing_skills=json.loads(row["missing_skills"]),
            status=JobStatus(row["status"]),
            scheduled_date=row["scheduled_date"],
            resume_path=row["resume_path"],
            priority=PriorityLevel(row["priority"]),
            dedup_cluster_id=row["dedup_cluster_id"],
            source_urls=json.loads(row["source_urls"]),
            applied_date=row["applied_date"] if "applied_date" in row.keys() else None,
            notes=row["notes"] if "notes" in row.keys() else "",
            resume_suggestions=row["resume_suggestions"] if "resume_suggestions" in row.keys() else "",
        )
