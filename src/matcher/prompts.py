"""Prompt templates for Claude CLI — scoring and tailoring."""

from __future__ import annotations

from ..models import ResumeData

SCORING_SCHEMA = {
    "type": "object",
    "properties": {
        "score": {"type": "integer", "minimum": 0, "maximum": 100},
        "matching_skills": {
            "type": "array",
            "items": {"type": "string"},
        },
        "missing_skills": {
            "type": "array",
            "items": {"type": "string"},
        },
        "reasoning": {"type": "string"},
    },
    "required": ["score", "matching_skills", "missing_skills", "reasoning"],
}

SUGGESTIONS_SCHEMA = {
    "type": "object",
    "properties": {
        "summary_suggestion": {"type": "string"},
        "skills_to_emphasize": {
            "type": "array",
            "items": {"type": "string"},
        },
        "experience_suggestions": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "experience_name": {"type": "string"},
                    "suggested_changes": {
                        "type": "array",
                        "items": {"type": "string"},
                    },
                },
                "required": ["experience_name", "suggested_changes"],
            },
        },
        "project_suggestions": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "project_name": {"type": "string"},
                    "suggested_changes": {
                        "type": "array",
                        "items": {"type": "string"},
                    },
                },
                "required": ["project_name", "suggested_changes"],
            },
        },
        "keywords_to_add": {
            "type": "array",
            "items": {"type": "string"},
        },
        "general_tips": {
            "type": "array",
            "items": {"type": "string"},
        },
    },
    "required": [
        "summary_suggestion",
        "skills_to_emphasize",
        "experience_suggestions",
        "project_suggestions",
        "keywords_to_add",
        "general_tips",
    ],
}

RESUME_PARSE_SCHEMA = {
    "type": "object",
    "properties": {
        "name": {"type": "string"},
        "email": {"type": "string"},
        "phone": {"type": "string"},
        "linkedin": {"type": "string"},
        "github": {"type": "string"},
        "website": {"type": "string"},
        "education": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "institution": {"type": "string"},
                    "degree": {"type": "string"},
                    "field_of_study": {"type": "string"},
                    "graduation_date": {"type": "string"},
                    "gpa": {"type": "string"},
                    "details": {"type": "array", "items": {"type": "string"}},
                },
                "required": ["institution", "degree"],
            },
        },
        "experiences": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "company": {"type": "string"},
                    "title": {"type": "string"},
                    "location": {"type": "string"},
                    "dates": {"type": "string"},
                    "bullets": {"type": "array", "items": {"type": "string"}},
                },
                "required": ["company", "title"],
            },
        },
        "projects": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "name": {"type": "string"},
                    "description": {"type": "string"},
                    "technologies": {"type": "array", "items": {"type": "string"}},
                    "bullets": {"type": "array", "items": {"type": "string"}},
                    "url": {"type": "string"},
                },
                "required": ["name"],
            },
        },
        "skills": {
            "type": "object",
            "additionalProperties": {
                "type": "array",
                "items": {"type": "string"},
            },
        },
        "summary": {"type": "string"},
    },
    "required": ["name", "education", "experiences", "projects", "skills"],
}


def build_scoring_prompt(resume: ResumeData, job_title: str, company: str, description: str) -> str:
    """Build the prompt for scoring a candidate's match to a job."""
    resume_summary = _format_resume_summary(resume)
    return f"""You are evaluating whether a new CS graduate is qualified for a job posting.

## Candidate Profile
{resume_summary}

## Job Posting
Title: {job_title}
Company: {company}
Description:
{description[:6000]}

## Task
Score this candidate's match to the job on a 0-100 scale. Be LENIENT — this candidate is a new grad and is casting a wide net.

Scoring guidelines:
- 70-100: Strong match — meets most listed requirements, relevant experience/projects
- 50-69: Reasonable match — meets core requirements, has transferable skills
- 30-49: Stretch — meets some requirements, would need to learn on the job
- 0-29: Poor match — missing fundamental requirements

A candidate who meets ~50% of listed requirements should score around 50.
Consider transferable skills, adjacent technologies, and learning potential.
Ignore "years of experience" requirements — new grads don't have them but can still be qualified.

Return your analysis as JSON."""


def build_suggestions_prompt(resume: ResumeData, job_title: str, company: str, description: str) -> str:
    """Build the prompt for generating resume improvement suggestions for a specific job."""
    resume_detail = _format_resume_detail(resume)
    return f"""You are a resume coach helping a new CS graduate tailor their resume for a specific job application.

## Candidate's Current Resume
{resume_detail}

## Target Job
Title: {job_title}
Company: {company}
Description:
{description[:6000]}

## Task
Give the candidate specific, actionable suggestions for how to modify their resume before submitting to this job. Be concise and specific — the candidate will manually apply these changes.

Provide:
1. summary_suggestion: A tailored 1-2 sentence summary/objective for this application (or empty if their current resume doesn't need one).
2. skills_to_emphasize: From their ACTUAL skills list, which 5-8 skills should they highlight prominently. Never invent skills they don't have.
3. experience_suggestions: For the 2-3 most relevant experiences, provide specific bullet-point rewording suggestions that align with the job. Reference the experience by company or role name.
4. project_suggestions: For the 1-2 most relevant projects, suggest specific description changes.
5. keywords_to_add: Important keywords/technologies from the job description that the candidate should weave into their resume where truthful.
6. general_tips: 2-4 overall strategic tips (e.g., "emphasize your distributed systems project", "move Skills section above Projects").

Focus on changes that are TRUTHFUL and REALISTIC — don't suggest fabricating experience.

Return as JSON."""


def build_resume_parse_prompt(raw_text: str) -> str:
    """Build the prompt for parsing a resume from raw text."""
    return f"""Extract structured data from this resume text. Parse all sections carefully.

## Resume Text
{raw_text}

## Instructions
- Extract the candidate's name, email, phone, LinkedIn URL, GitHub URL, and website.
- Extract all education entries with institution, degree, field of study, graduation date, GPA, and any relevant details/honors.
- Extract all work/internship experiences with company, title, location, dates, and bullet points.
- Extract all projects with name, description, technologies used, bullet points, and URLs.
- Extract all skills, grouped by category (e.g., "languages", "frameworks", "tools", "databases", etc.).
- If there's a summary or objective statement, extract it.
- Use empty strings for missing fields, not null.

Return the structured data as JSON."""


def _format_resume_summary(resume: ResumeData) -> str:
    """Format resume data into a concise summary for scoring prompts."""
    lines = [f"Name: {resume.name}"]

    if resume.education:
        edu = resume.education[0]
        lines.append(f"Education: {edu.degree} in {edu.field_of_study} from {edu.institution}")

    if resume.skills:
        all_skills = []
        for category, skills in resume.skills.items():
            all_skills.extend(skills)
        lines.append(f"Skills: {', '.join(all_skills[:30])}")

    if resume.experiences:
        exp_summary = [f"  - {e.title} at {e.company}" for e in resume.experiences[:4]]
        lines.append("Experience:\n" + "\n".join(exp_summary))

    if resume.projects:
        proj_summary = [f"  - {p.name}" for p in resume.projects[:4]]
        lines.append("Projects:\n" + "\n".join(proj_summary))

    return "\n".join(lines)


def _format_resume_detail(resume: ResumeData) -> str:
    """Format resume data with full detail for tailoring prompts."""
    lines = [f"Name: {resume.name}"]

    if resume.summary:
        lines.append(f"\nSummary: {resume.summary}")

    if resume.education:
        lines.append("\n## Education")
        for edu in resume.education:
            lines.append(f"- {edu.degree} in {edu.field_of_study}, {edu.institution} ({edu.graduation_date})")
            if edu.gpa:
                lines.append(f"  GPA: {edu.gpa}")
            for d in edu.details:
                lines.append(f"  - {d}")

    if resume.experiences:
        lines.append("\n## Experience")
        for i, exp in enumerate(resume.experiences):
            lines.append(f"\n[Index {i}] {exp.title} at {exp.company} ({exp.dates})")
            for b in exp.bullets:
                lines.append(f"  - {b}")

    if resume.projects:
        lines.append("\n## Projects")
        for i, proj in enumerate(resume.projects):
            techs = f" ({', '.join(proj.technologies)})" if proj.technologies else ""
            lines.append(f"\n[Index {i}] {proj.name}{techs}")
            if proj.description:
                lines.append(f"  {proj.description}")
            for b in proj.bullets:
                lines.append(f"  - {b}")

    if resume.skills:
        lines.append("\n## Skills")
        for category, skills in resume.skills.items():
            lines.append(f"  {category}: {', '.join(skills)}")

    return "\n".join(lines)
