"""Pydantic data models for jobs, resumes, and match results."""

from __future__ import annotations

import hashlib
import re
from datetime import date, datetime
from enum import Enum

from pydantic import BaseModel, Field, computed_field


class JobStatus(str, Enum):
    NEW = "new"
    SCORED = "scored"
    QUALIFIED = "qualified"
    RESUME_TAILORED = "resume_tailored"
    SCHEDULED = "scheduled"
    APPLIED = "applied"
    DEAD = "dead"


class PriorityLevel(str, Enum):
    HIGH = "high"
    MEDIUM = "medium"
    LOW = "low"


class JobSource(str, Enum):
    GITHUB_LIST = "github_list"
    INDEED = "indeed"
    LINKEDIN = "linkedin"
    GLASSDOOR = "glassdoor"
    CAREER_PAGE = "career_page"
    GREENHOUSE = "greenhouse"
    LEVER = "lever"
    ASHBY = "ashby"
    COMPANY_DISCOVERY = "company_discovery"


class Job(BaseModel):
    title: str
    company: str
    location: str
    url: str
    source: JobSource
    description: str
    requirements: list[str] = []
    company_size: str | None = None
    posted_date: date | None = None
    scraped_at: datetime = Field(default_factory=datetime.now)
    is_active: bool = True
    consecutive_fail_count: int = 0
    match_score: float | None = None
    match_reasoning: str | None = None
    matching_skills: list[str] = []
    missing_skills: list[str] = []
    status: JobStatus = JobStatus.NEW
    scheduled_date: date | None = None
    resume_path: str | None = None
    priority: PriorityLevel = PriorityLevel.LOW
    dedup_cluster_id: str | None = None
    source_urls: list[str] = []
    applied_date: str | None = None
    notes: str = ""
    resume_suggestions: str = ""

    @computed_field
    @property
    def id(self) -> str:
        """Deterministic ID from company + title + url."""
        raw = f"{self.company}|{self.title}|{self.url}"
        return hashlib.sha256(raw.encode()).hexdigest()[:16]


# --- Resume models ---


class Education(BaseModel):
    institution: str
    degree: str
    field_of_study: str = ""
    graduation_date: str = ""
    gpa: str = ""
    details: list[str] = []


class Experience(BaseModel):
    company: str
    title: str
    location: str = ""
    dates: str = ""
    bullets: list[str] = []


class Project(BaseModel):
    name: str
    description: str = ""
    technologies: list[str] = []
    bullets: list[str] = []
    url: str = ""


class ResumeData(BaseModel):
    name: str = ""
    email: str = ""
    phone: str = ""
    linkedin: str = ""
    github: str = ""
    website: str = ""
    education: list[Education] = []
    experiences: list[Experience] = []
    projects: list[Project] = []
    skills: dict[str, list[str]] = {}
    summary: str = ""


# --- Match result model ---


class MatchResult(BaseModel):
    score: int = Field(ge=0, le=100)
    matching_skills: list[str] = []
    missing_skills: list[str] = []
    reasoning: str = ""


# --- Tailoring result model ---


class ExperienceSuggestion(BaseModel):
    experience_name: str
    suggested_changes: list[str]


class ProjectSuggestion(BaseModel):
    project_name: str
    suggested_changes: list[str]


class SuggestionsResult(BaseModel):
    summary_suggestion: str = ""
    skills_to_emphasize: list[str] = []
    experience_suggestions: list[ExperienceSuggestion] = []
    project_suggestions: list[ProjectSuggestion] = []
    keywords_to_add: list[str] = []
    general_tips: list[str] = []

    def to_markdown(self) -> str:
        """Format as markdown for display in the UI."""
        lines = []
        if self.summary_suggestion:
            lines.append("### Summary / Objective")
            lines.append(self.summary_suggestion)
            lines.append("")
        if self.skills_to_emphasize:
            lines.append("### Skills to Emphasize")
            lines.append(", ".join(self.skills_to_emphasize))
            lines.append("")
        if self.keywords_to_add:
            lines.append("### Keywords to Weave In")
            lines.append(", ".join(self.keywords_to_add))
            lines.append("")
        if self.experience_suggestions:
            lines.append("### Experience Changes")
            for exp in self.experience_suggestions:
                lines.append(f"**{exp.experience_name}:**")
                for change in exp.suggested_changes:
                    lines.append(f"- {change}")
                lines.append("")
        if self.project_suggestions:
            lines.append("### Project Changes")
            for proj in self.project_suggestions:
                lines.append(f"**{proj.project_name}:**")
                for change in proj.suggested_changes:
                    lines.append(f"- {change}")
                lines.append("")
        if self.general_tips:
            lines.append("### General Tips")
            for tip in self.general_tips:
                lines.append(f"- {tip}")
        return "\n".join(lines)


# --- Company record model ---

COMPANY_SUFFIXES = re.compile(
    r"\s*,?\s*\b(inc\.?|corp\.?|llc|ltd\.?|co\.?|company|incorporated|corporation|limited)\s*$",
    re.IGNORECASE,
)


def normalize_company_name(name: str) -> str:
    """Normalize a company name for dedup: strip suffixes, lowercase, strip whitespace."""
    cleaned = COMPANY_SUFFIXES.sub("", name).strip()
    return cleaned.lower()


class CompanyRecord(BaseModel):
    name: str
    slug: str = ""
    domain: str | None = None
    ats_platform: str | None = None  # greenhouse, lever, ashby, workday, other, unknown
    ats_slug: str | None = None  # the slug that worked on that ATS
    estimated_size: str | None = None  # startup, mid, large, enterprise
    career_page_url: str | None = None
    last_scraped: datetime | None = None
    jobs_found: int = 0
    source: str = "github_list"  # github_list, claude, manual
    created_at: datetime = Field(default_factory=datetime.now)

    @computed_field
    @property
    def id(self) -> str:
        """Deterministic ID from normalized company name."""
        return hashlib.sha256(normalize_company_name(self.name).encode()).hexdigest()[:16]

    def model_post_init(self, __context):
        """Auto-generate slug from name if not provided."""
        if not self.slug:
            self.slug = _company_to_slug(self.name)


def _company_to_slug(name: str) -> str:
    """Convert company name to URL slug."""
    slug = name.lower()
    slug = re.sub(r"[^a-z0-9\s-]", "", slug)
    slug = re.sub(r"\s+", "-", slug.strip())
    slug = re.sub(r"-+", "-", slug)
    return slug
