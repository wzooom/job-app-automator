"""FastAPI backend for the job application dashboard."""

from __future__ import annotations

import json
from datetime import date, datetime, timedelta
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import HTMLResponse
from pydantic import BaseModel

from ..database import Database

app = FastAPI(title="Job Application Dashboard")

STATIC_DIR = Path(__file__).parent / "static"


def get_db() -> Database:
    db = Database()
    db.connect()
    return db


# --- Request/Response models ---

class StatusUpdate(BaseModel):
    status: str | None = None  # applied, rejected, interview, offer
    applied_date: str | None = None
    notes: str | None = None


class JobResponse(BaseModel):
    id: str
    title: str
    company: str
    location: str
    url: str
    source: str
    description: str
    match_score: float | None
    match_reasoning: str | None
    matching_skills: list[str]
    missing_skills: list[str]
    status: str
    priority: str
    scheduled_date: str | None
    resume_suggestions: str
    applied_date: str | None
    notes: str


class StatsResponse(BaseModel):
    total_jobs: int
    active_jobs: int
    qualified: int
    applied: int
    scheduled: int
    rejected: int
    interview: int
    offer: int
    daily_progress: dict[str, dict]  # date -> {total, applied}


class WeekInfo(BaseModel):
    week_start: str
    week_end: str
    has_prev: bool
    has_next: bool


# --- API Routes ---

@app.get("/", response_class=HTMLResponse)
def serve_frontend():
    """Serve the Vue SPA."""
    html_path = STATIC_DIR / "index.html"
    if not html_path.exists():
        raise HTTPException(404, "Frontend not found")
    return HTMLResponse(html_path.read_text())


@app.get("/api/jobs", response_model=list[JobResponse])
def get_jobs(week_start: str | None = None):
    """Get jobs for a specific week, or all scheduled jobs."""
    db = get_db()
    try:
        if week_start:
            jobs = db.get_scheduled_jobs_by_week(week_start)
        else:
            jobs = db.get_scheduled_jobs()
        return [_job_to_response(j) for j in jobs]
    finally:
        db.close()


@app.get("/api/jobs/{job_id}", response_model=JobResponse)
def get_job(job_id: str):
    """Get full details for a single job."""
    db = get_db()
    try:
        job = db.get_job(job_id)
        if not job:
            raise HTTPException(404, "Job not found")
        return _job_to_response(job)
    finally:
        db.close()


@app.patch("/api/jobs/{job_id}/status", response_model=JobResponse)
def update_status(job_id: str, body: StatusUpdate):
    """Update job status, applied_date, and/or notes."""
    db = get_db()
    try:
        job = db.get_job(job_id)
        if not job:
            raise HTTPException(404, "Job not found")

        if body.status == "applied":
            applied_date = body.applied_date or date.today().isoformat()
            db.update_job_applied(job_id, applied_date, body.notes or job.notes)
        elif body.status in ("rejected", "interview", "offer"):
            db.update_job_response(job_id, body.status)
        if body.notes is not None:
            db.update_job_notes(job_id, body.notes)

        updated = db.get_job(job_id)
        return _job_to_response(updated)
    finally:
        db.close()


@app.get("/api/stats", response_model=StatsResponse)
def get_stats():
    """Return summary statistics."""
    db = get_db()
    try:
        counts = db.get_status_counts()
        total = db.get_job_count()
        active = db.get_job_count(active_only=True)

        # Build daily progress
        scheduled_jobs = db.get_scheduled_jobs()
        daily: dict[str, dict] = {}
        for j in scheduled_jobs:
            d = str(j.scheduled_date) if j.scheduled_date else None
            if not d:
                continue
            if d not in daily:
                daily[d] = {"total": 0, "applied": 0}
            daily[d]["total"] += 1
            if j.status in ("applied", "interview", "offer"):
                daily[d]["applied"] += 1

        return StatsResponse(
            total_jobs=total,
            active_jobs=active,
            qualified=counts.get("qualified", 0) + counts.get("resume_tailored", 0) + counts.get("scheduled", 0),
            applied=counts.get("applied", 0),
            scheduled=counts.get("scheduled", 0),
            rejected=counts.get("rejected", 0),
            interview=counts.get("interview", 0),
            offer=counts.get("offer", 0),
            daily_progress=daily,
        )
    finally:
        db.close()


@app.get("/api/week-info", response_model=WeekInfo)
def get_week_info(week_start: str | None = None):
    """Get info about the current/requested week and navigation bounds."""
    db = get_db()
    try:
        min_date, max_date = db.get_schedule_date_range()
        if not min_date:
            today = date.today()
            ws = today - timedelta(days=today.weekday())
            return WeekInfo(
                week_start=ws.isoformat(),
                week_end=(ws + timedelta(days=4)).isoformat(),
                has_prev=False,
                has_next=False,
            )

        if week_start:
            ws = date.fromisoformat(week_start)
        else:
            # Default to the week containing the earliest unfinished scheduled job
            ws = date.fromisoformat(min_date)
            ws = ws - timedelta(days=ws.weekday())  # Move to Monday

        we = ws + timedelta(days=4)  # Friday
        min_monday = date.fromisoformat(min_date) - timedelta(days=date.fromisoformat(min_date).weekday())
        max_monday = date.fromisoformat(max_date) - timedelta(days=date.fromisoformat(max_date).weekday())

        return WeekInfo(
            week_start=ws.isoformat(),
            week_end=we.isoformat(),
            has_prev=ws > min_monday,
            has_next=ws < max_monday,
        )
    finally:
        db.close()


def _job_to_response(job) -> JobResponse:
    """Convert a Job model to API response."""
    return JobResponse(
        id=job.id,
        title=job.title,
        company=job.company,
        location=job.location,
        url=job.url,
        source=job.source.value if hasattr(job.source, "value") else str(job.source),
        description=job.description[:3000],  # Cap description length for API
        match_score=job.match_score,
        match_reasoning=job.match_reasoning,
        matching_skills=job.matching_skills if isinstance(job.matching_skills, list) else json.loads(job.matching_skills or "[]"),
        missing_skills=job.missing_skills if isinstance(job.missing_skills, list) else json.loads(job.missing_skills or "[]"),
        status=job.status.value if hasattr(job.status, "value") else str(job.status),
        priority=job.priority.value if hasattr(job.priority, "value") else str(job.priority),
        scheduled_date=str(job.scheduled_date) if job.scheduled_date else None,
        resume_suggestions=job.resume_suggestions if hasattr(job, "resume_suggestions") else "",
        applied_date=job.applied_date if hasattr(job, "applied_date") else None,
        notes=job.notes if hasattr(job, "notes") else "",
    )
