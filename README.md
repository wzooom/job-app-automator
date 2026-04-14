# Job Application Automator

A self-hosted CLI + web dashboard that automates the soul-draining parts of a new-grad job search. It discovers 100+ qualified roles from company ATS platforms, scores each against your resume using Claude CLI, generates per-job resume tailoring suggestions, and produces a 2-week application schedule — so all you have to do is apply.

Built to run locally against an existing Claude Code subscription (no API costs).

## Features

- **Iterative company discovery** — seeds from curated GitHub lists (e.g., SimplifyJobs/New-Grad-Positions), then uses Claude CLI to generate more companies by industry category until a target number of qualified jobs is reached
- **ATS-first scraping** — probes public Greenhouse, Lever, and Ashby APIs/pages instead of brittle job-board scrapers. Falls back to Claude-guided career-page scraping for unknown ATS platforms
- **Full job descriptions** — enriches stub postings by fetching from the actual apply URLs (Greenhouse JSON API, Lever/Ashby HTML, Workday meta tags)
- **AI qualification scoring** — each job gets a 0–100 match score with reasoning, matching skills, and missing skills via Claude CLI
- **Resume tailoring suggestions** — per-job markdown-formatted suggestions (summary, skills to emphasize, keyword additions, bullet rewordings, strategic tips). No fragile PDF generation; you stay in control of resume formatting
- **Smart scheduling** — spreads qualified jobs across weekdays with priority ordering (high-match + recent + large company → earlier in the schedule)
- **Interactive dashboard** — dark-mode horizontal calendar (1 week at a time) with job cards showing match scores, skills, and inline resume suggestions. One-click apply links, mark-applied tracking, response tracking (rejected/interview/offer), and notes per job
- **Auto-refresh** — dashboard polls the backend every 5s, so running the pipeline in another terminal updates the UI live
- **Daily monitor** — re-checks liveness of scheduled jobs, removes dead postings, and backfills the schedule with new discoveries
- **CSV export** — full tracker spreadsheet for Google Sheets

## Tech Stack

- **Python 3.11+** · Click CLI · Rich terminal output
- **FastAPI + Uvicorn** backend · **Vue 3** frontend (CDN, no build step)
- **SQLite** (WAL mode) for persistence
- **httpx** (async) for ATS scraping · **BeautifulSoup + lxml** for HTML parsing
- **python-docx** for master resume parsing
- **Pydantic** for data models and config validation
- **Claude CLI** via subprocess (`--output-format json --json-schema`) for all AI tasks

## Pipeline Architecture

```
SETUP:
  Parse master_resume.docx → cached JSON

ITERATIVE DISCOVERY LOOP:
  1. Seed companies from GitHub lists (location-filtered to SF Bay Area + Remote)
  2. Enrich jobs with full descriptions (httpx + Claude fallback, capped)
  3. Dedup across sources (URL + normalized key + fuzzy match + description fingerprint)
  4. Score each unscored job against the resume via Claude CLI
  5. If qualified < target: use Claude to generate new companies by industry category
  6. Probe each company's ATS (Greenhouse → Lever → Ashby → Claude career-URL fallback)
  7. Repeat until target reached or max rounds exhausted

POST-LOOP:
  8. Schedule qualified jobs across weekdays (priority-first)
  9. Generate resume tailoring suggestions per scheduled job
  10. Export CSV tracker
```

## Getting Started

```bash
# Install dependencies
pip install -e .

# Copy and edit config
cp config.example.yaml config.yaml
# Fill in your name, target roles, location, etc.

# Place your resume
cp /path/to/your_resume.docx data/master_resume.docx

# Parse resume + validate config
python -m src.cli setup

# Run the full pipeline (discover, score, schedule, suggest, export)
python -m src.cli run

# Launch the dashboard
python -m src.cli dashboard
```

## CLI Commands

```
python -m src.cli setup        # Parse resume + validate config
python -m src.cli run          # Full pipeline end-to-end
python -m src.cli scrape       # Just the GitHub scraper
python -m src.cli discover     # Iterative company discovery + scoring
python -m src.cli enrich       # Fetch full descriptions for stub jobs
python -m src.cli score        # Score unscored jobs against resume
python -m src.cli suggest      # Generate resume tailoring suggestions
python -m src.cli schedule     # Build 2-week application schedule
python -m src.cli export       # Export CSV tracker
python -m src.cli dashboard    # Start interactive web dashboard
python -m src.cli monitor      # Daily re-check: liveness + backfill
python -m src.cli status       # Terminal summary dashboard
python -m src.cli dedup        # Run deduplication pass
```

## Configuration

`config.yaml` controls:

- `user_profile.target_roles` — list of role titles you're targeting
- `user_profile.target_keywords` — seniority keywords (new grad, entry level, etc.)
- `user_profile.location` — for filtering and company discovery
- `user_profile.match_threshold` — minimum score to be "qualified" (default 0.50)
- `user_profile.daily_application_target` — jobs per weekday (default 10)
- `user_profile.schedule_days` — calendar days for the schedule window (default 14)
- `discovery.target_qualified_jobs` — stop discovering when this many qualified jobs exist (default 100)
- `discovery.max_discovery_rounds` — safety cap on discovery iterations (default 15)
- `claude.model` — `sonnet` (fast) or `opus` (higher quality)

## Project Structure

```
src/
├── cli.py                     # Click CLI entry point
├── config.py                   # Pydantic config loaded from YAML
├── models.py                   # Job, CompanyRecord, ResumeData, etc.
├── database.py                 # SQLite wrapper with migrations
├── discovery/                  # Core iterative pipeline
│   ├── iterative_pipeline.py   # Main discover-until-target loop
│   ├── company_discovery.py    # Claude-powered company generation
│   ├── ats_prober.py           # Greenhouse/Lever/Ashby probing + career URL fallback
│   └── job_enricher.py         # Fetch full descriptions from apply URLs
├── scraper/                    # GitHub lists scraper + rate limiter
├── matcher/                    # Claude CLI wrapper + qualification scoring
├── resume/                     # Resume parsing + tailoring suggestions
├── dedup/                      # Multi-signal job deduplication
├── tracker/                    # Schedule generation + CSV export
├── monitor/                    # Daily liveness checks + backfill
└── web/                        # FastAPI backend + Vue 3 SPA
```

## Why not use job boards (Indeed, LinkedIn, Glassdoor)?

Because they all aggressively block bots. This tool deliberately targets company ATS platforms that expose public APIs or simple HTML pages, which makes it dramatically more reliable — and the job descriptions are usually more complete.

## License

MIT
