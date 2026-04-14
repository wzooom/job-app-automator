"""Claude CLI prompts and schemas for company discovery."""

from __future__ import annotations

COMPANY_LIST_SCHEMA = {
    "type": "object",
    "properties": {
        "companies": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "name": {"type": "string"},
                    "domain": {"type": "string"},
                    "estimated_size": {
                        "type": "string",
                        "enum": ["startup", "mid", "large", "enterprise"],
                    },
                    "ats_platform": {
                        "type": "string",
                        "enum": ["greenhouse", "lever", "ashby", "workday", "other", "unknown"],
                    },
                    "career_page_url": {"type": "string"},
                },
                "required": ["name", "domain", "estimated_size", "ats_platform"],
            },
        },
    },
    "required": ["companies"],
}

CAREER_URL_SCHEMA = {
    "type": "object",
    "properties": {
        "career_url": {"type": "string"},
        "ats_platform": {"type": "string"},
    },
    "required": ["career_url"],
}

CAREER_PAGE_JOBS_SCHEMA = {
    "type": "object",
    "properties": {
        "jobs": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "title": {"type": "string"},
                    "location": {"type": "string"},
                    "url": {"type": "string"},
                },
                "required": ["title", "url"],
            },
        },
    },
    "required": ["jobs"],
}

DISCOVERY_CATEGORIES = [
    "Large tech companies (1000+ employees) headquartered in or with major offices in the SF Bay Area that hire new grad software engineers",
    "Mid-size tech companies (200-1000 employees) in the SF Bay Area that hire new grad software engineers",
    "Well-funded startups (Series B+, 50-200 employees) in the SF Bay Area that hire software engineers",
    "Enterprise SaaS and B2B software companies in the SF Bay Area",
    "Fintech and financial technology companies in the SF Bay Area",
    "AI, ML, and data infrastructure companies in the SF Bay Area",
    "Biotech, healthtech, and medtech companies with software engineering teams in the SF Bay Area",
    "Cloud infrastructure, DevOps, and cybersecurity companies in the SF Bay Area",
    "Consumer tech, social media, and e-commerce companies in the SF Bay Area",
    "Robotics, autonomous vehicles, and hardware-software companies in the SF Bay Area",
]


def build_company_discovery_prompt(
    category: str,
    existing_companies: set[str],
    count: int = 30,
    location: str = "SF Bay Area",
) -> str:
    """Build prompt to generate a list of companies."""
    # Limit exclusion list to last 50 names to save context
    existing_list = sorted(existing_companies)
    if len(existing_list) > 50:
        exclusion_note = (
            f"I already know {len(existing_list)} companies including: "
            + ", ".join(existing_list[-50:])
            + ". Generate companies NOT in this list or similar to ones listed."
        )
    elif existing_list:
        exclusion_note = (
            "Do NOT include any of these companies (already known): "
            + ", ".join(existing_list)
        )
    else:
        exclusion_note = ""

    return f"""List {count} {category}.

These companies should:
- Be based in or have offices in {location}, OR offer remote positions
- Have software engineering teams that hire entry-level / new grad engineers
- Be mid-size (50+ employees) or larger

{exclusion_note}

For each company provide:
- name: Official company name (no suffixes like Inc, Corp, LLC)
- domain: Company website domain (e.g., "stripe.com")
- estimated_size: One of "startup" (<200), "mid" (200-1000), "large" (1000-5000), "enterprise" (5000+)
- ats_platform: Which applicant tracking system they likely use for their careers page. One of "greenhouse", "lever", "ashby", "workday", "other", "unknown"
- career_page_url: Direct URL to their careers/jobs page if you know it (empty string if unknown)

Return as JSON."""


def build_career_url_prompt(company_name: str, domain: str | None) -> str:
    """Build prompt to find a company's career page URL."""
    domain_hint = f" ({domain})" if domain else ""
    return f"""What is the careers/jobs page URL for {company_name}{domain_hint}?

Return the most likely URL for their job listings page. If you're not sure, return your best guess.
Include both:
- career_url: The URL to their careers/jobs page
- ats_platform: Which ATS platform they use (greenhouse, lever, ashby, workday, other, unknown)"""


def build_career_page_extract_prompt(
    html_snippet: str,
    company_name: str,
    target_roles: list[str],
) -> str:
    """Build prompt to extract job listings from a career page HTML."""
    roles_str = ", ".join(target_roles)
    return f"""Extract job listings from this {company_name} careers page HTML.

Only extract technical roles relevant to a new grad CS student: {roles_str}, or similar.
Ignore senior/staff/lead/manager/director roles.
Ignore non-technical roles (marketing, sales, HR, finance, etc.).

For each job provide:
- title: Job title
- location: Job location (or "Unknown" if not shown)
- url: Application URL (full URL, not relative)

HTML snippet:
{html_snippet[:4000]}

Return as JSON."""
