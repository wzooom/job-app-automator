"""CLI entry point — Click commands for all pipeline stages."""

from __future__ import annotations

import asyncio
import shutil
from datetime import datetime
from pathlib import Path

import click
from rich.console import Console
from rich.table import Table

from .config import DATA_DIR, load_config
from .database import Database

console = Console()


def ensure_data_dirs():
    """Create data directories if they don't exist."""
    for subdir in ["tailored_resumes", "backups", "exports", ".browser_state"]:
        (DATA_DIR / subdir).mkdir(parents=True, exist_ok=True)


def backup_db():
    """Backup jobs.db before destructive operations."""
    db_file = DATA_DIR / "jobs.db"
    if not db_file.exists():
        return
    backup_dir = DATA_DIR / "backups"
    backup_dir.mkdir(parents=True, exist_ok=True)
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    shutil.copy2(db_file, backup_dir / f"jobs_{timestamp}.db")
    # Keep only last 7 backups
    backups = sorted(backup_dir.glob("jobs_*.db"))
    for old in backups[:-7]:
        old.unlink()


@click.group()
def cli():
    """Job Application Automation Tool — scrape, score, suggest, and schedule."""
    ensure_data_dirs()


@cli.command()
def setup():
    """Parse master resume and validate config."""
    config = load_config()
    console.print("[green]Config loaded successfully.[/green]")
    console.print(f"  Name: {config.user_profile.name}")
    console.print(f"  Target roles: {', '.join(config.user_profile.target_roles)}")
    console.print(f"  Location: {config.user_profile.location}")
    console.print(f"  Match threshold: {config.user_profile.match_threshold:.0%}")

    resume_path = DATA_DIR / "master_resume.docx"
    if not resume_path.exists():
        console.print(
            f"\n[yellow]Warning: No master resume found at {resume_path}[/yellow]"
        )
        console.print("Place your master_resume.docx in the data/ directory.")
        return

    from .resume.parser import parse_resume

    console.print("\n[blue]Parsing master resume...[/blue]")
    resume_data = parse_resume(resume_path, config)
    console.print(f"[green]Resume parsed successfully.[/green]")
    console.print(f"  Education: {len(resume_data.education)} entries")
    console.print(f"  Experience: {len(resume_data.experiences)} entries")
    console.print(f"  Projects: {len(resume_data.projects)} entries")
    console.print(f"  Skills: {sum(len(v) for v in resume_data.skills.values())} total skills")


@cli.command()
@click.option("--scraper", type=str, default=None, help="Run a specific scraper only (e.g., github_lists)")
def scrape(scraper: str | None):
    """Run job scrapers to discover new postings."""
    config = load_config()

    from .scraper.base import get_scraper_classes

    scraper_classes = get_scraper_classes(scraper)
    if not scraper_classes:
        console.print(f"[red]Unknown scraper: {scraper}[/red]")
        return

    with Database() as db:
        total_found = 0
        total_new = 0
        for name, cls in scraper_classes.items():
            console.print(f"\n[blue]Running {name} scraper...[/blue]")
            try:
                s = cls(config)
                jobs = asyncio.run(s.scrape())
                new_count = 0
                for job in jobs:
                    was_new = db.upsert_job(job)
                    if was_new:
                        new_count += 1
                        db.log_event(job.id, "added", f"Source: {name}")
                db.log_scrape_run(name, len(jobs), new_count)
                total_found += len(jobs)
                total_new += new_count
                console.print(f"  Found {len(jobs)} jobs ({new_count} new)")
            except Exception as e:
                console.print(f"  [red]Error: {e}[/red]")

        if total_found == 0:
            console.print(
                "\n[yellow]No jobs found. Check your config, internet connection, "
                "or try running individual scrapers with --scraper.[/yellow]"
            )
        else:
            console.print(f"\n[green]Total: {total_found} jobs found, {total_new} new.[/green]")


@cli.command()
def dedup():
    """Deduplicate job postings across sources."""
    config = load_config()
    with Database() as db:
        from .dedup.deduplicator import deduplicate_jobs

        jobs = db.get_all_jobs(active_only=True)
        console.print(f"[blue]Deduplicating {len(jobs)} active jobs...[/blue]")
        merged_count = deduplicate_jobs(jobs, db)
        console.print(f"[green]Merged {merged_count} duplicate postings.[/green]")


@cli.command()
def score():
    """Score all unscored jobs for qualification match."""
    config = load_config()

    resume_path = DATA_DIR / "master_resume.docx"
    if not resume_path.exists():
        console.print("[red]Error: No master resume found. Run 'setup' first.[/red]")
        return

    with Database() as db:
        from .matcher.scorer import score_jobs

        unscored = db.get_unscored_jobs()
        if not unscored:
            console.print("[yellow]No unscored jobs found. Run 'scrape' first.[/yellow]")
            return

        console.print(f"[blue]Scoring {len(unscored)} jobs...[/blue]")
        score_jobs(unscored, config, db)


@cli.command()
def suggest():
    """Generate resume improvement suggestions for qualified jobs."""
    config = load_config()

    with Database() as db:
        from .resume.suggestions import generate_suggestions

        threshold = config.user_profile.match_threshold * 100
        jobs = db.get_jobs_needing_suggestions(threshold)
        if not jobs:
            console.print(
                "[yellow]No qualified jobs need suggestions. Run 'score' first.[/yellow]"
            )
            return

        console.print(f"[blue]Generating suggestions for {len(jobs)} jobs...[/blue]")
        generate_suggestions(jobs, config, db)


@cli.command()
def schedule():
    """Generate a 2-week application schedule."""
    config = load_config()

    with Database() as db:
        from .tracker.scheduler import generate_schedule

        generate_schedule(config, db, console)


@cli.command()
def export():
    """Export application tracker as CSV."""
    with Database() as db:
        from .tracker.exporter import export_csv

        path = export_csv(db)
        console.print(f"[green]Exported tracker to {path}[/green]")


@cli.command()
def monitor():
    """Daily re-run: check liveness, scrape new jobs, backfill schedule."""
    config = load_config()
    backup_db()
    console.print("[blue]Running daily monitor...[/blue]")

    with Database() as db:
        from .monitor.daily_check import run_monitor

        asyncio.run(run_monitor(config, db, console))


@cli.command()
def discover():
    """Discover companies and probe their ATS platforms for jobs."""
    config = load_config()
    with Database() as db:
        from .discovery.iterative_pipeline import run_iterative_pipeline

        qualified = asyncio.run(run_iterative_pipeline(config, db, console))
        console.print(f"\n[green]Discovery complete: {qualified} qualified jobs found.[/green]")


@cli.command()
def enrich():
    """Fetch full job descriptions for jobs with stub descriptions."""
    config = load_config()
    with Database() as db:
        from .discovery.job_enricher import enrich_jobs

        stubs = db.get_jobs_with_stub_descriptions()
        if not stubs:
            console.print("[yellow]No jobs need enrichment.[/yellow]")
            return

        console.print(f"[blue]Enriching {len(stubs)} jobs...[/blue]")
        asyncio.run(enrich_jobs(stubs, config, db, console))


@cli.command()
def run():
    """Full pipeline: discover -> enrich -> score -> schedule -> suggest -> export."""
    config = load_config()
    ensure_data_dirs()

    resume_path = DATA_DIR / "master_resume.docx"
    if not resume_path.exists():
        console.print("[red]Error: No master resume found. Run 'setup' first.[/red]")
        return

    from .discovery.iterative_pipeline import run_iterative_pipeline
    from .resume.suggestions import generate_suggestions
    from .tracker.scheduler import generate_schedule
    from .tracker.exporter import export_csv

    with Database() as db:
        # Phase 1: Iterative discovery (scrape + enrich + dedup + score)
        qualified = asyncio.run(run_iterative_pipeline(config, db, console))

        if qualified == 0:
            console.print("[red]No qualified jobs found. Cannot continue.[/red]")
            return

        # Phase 2: Schedule qualified jobs
        console.rule("[bold blue]Scheduling")
        generate_schedule(config, db, console)

        # Phase 3: Generate resume suggestions for scheduled jobs
        console.rule("[bold blue]Generating resume suggestions")
        threshold = config.user_profile.match_threshold * 100
        to_suggest = db.get_jobs_needing_suggestions(threshold)
        if not to_suggest:
            console.print("  [yellow]No jobs need suggestions.[/yellow]")
        else:
            console.print(f"  Generating suggestions for {len(to_suggest)} jobs...")
            generate_suggestions(to_suggest, config, db)

        # Phase 4: Export
        console.rule("[bold blue]Exporting CSV")
        path = export_csv(db)
        console.print(f"  Exported to {path}")

    console.rule("[bold green]Pipeline complete!")


@cli.command()
@click.option("--port", default=8000, help="Port to run the dashboard on")
def dashboard(port: int):
    """Start the interactive job application dashboard in your browser."""
    import uvicorn
    import webbrowser
    from .web.api import app

    console.print(f"[green]Dashboard running at http://localhost:{port}[/green]")
    console.print("[dim]Press Ctrl+C to stop[/dim]")
    webbrowser.open(f"http://localhost:{port}")
    uvicorn.run(app, host="127.0.0.1", port=port, log_level="warning")


@cli.command()
def status():
    """Show summary dashboard."""
    with Database() as db:
        total = db.get_job_count()
        active = db.get_job_count(active_only=True)
        counts = db.get_status_counts()

        table = Table(title="Job Application Tracker")
        table.add_column("Metric", style="cyan")
        table.add_column("Count", style="green", justify="right")

        table.add_row("Total jobs", str(total))
        table.add_row("Active jobs", str(active))
        table.add_row("Dead/removed", str(total - active))
        table.add_row("---", "---")

        for status_name in ["new", "scored", "qualified", "resume_tailored", "scheduled", "applied"]:
            table.add_row(status_name, str(counts.get(status_name, 0)))

        console.print(table)


if __name__ == "__main__":
    cli()
