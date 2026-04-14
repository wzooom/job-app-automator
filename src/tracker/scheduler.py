"""Application schedule generator — spreads qualified jobs across weekdays with priority ordering."""

from __future__ import annotations

from datetime import date, timedelta

from rich.console import Console

from ..config import AppConfig
from ..database import Database
from ..models import PriorityLevel


def generate_schedule(config: AppConfig, db: Database, console: Console):
    """Generate a 2-week application schedule based on priority and match score."""
    # Get qualified, active jobs that need scheduling
    conn = db.connect()
    rows = conn.execute(
        """
        SELECT id, company, title, match_score, priority
        FROM jobs
        WHERE is_active = 1
          AND match_score >= ?
          AND status IN ('qualified', 'resume_tailored')
        ORDER BY
          CASE priority
            WHEN 'high' THEN 0
            WHEN 'medium' THEN 1
            WHEN 'low' THEN 2
          END,
          match_score DESC
        """,
        (config.user_profile.match_threshold * 100,),
    ).fetchall()

    if not rows:
        console.print(
            "[yellow]No qualified jobs to schedule.[/yellow]\n"
            "Consider: lowering match_threshold in config.yaml, "
            "running more scrapers, or broadening target roles."
        )
        return

    # Generate weekdays within the schedule window
    weekdays = _get_weekdays(config.user_profile.schedule_days)
    daily_target = config.user_profile.daily_application_target

    # Assign jobs to dates
    job_index = 0
    scheduled_count = 0
    for day in weekdays:
        day_count = 0
        while job_index < len(rows) and day_count < daily_target:
            row = rows[job_index]
            db.update_job_schedule(row["id"], day.isoformat())
            db.log_event(row["id"], "scheduled", f"Scheduled for {day.isoformat()}")
            job_index += 1
            day_count += 1
            scheduled_count += 1

        if job_index >= len(rows):
            break

    # Report
    total_available = len(rows)
    days_used = min(len(weekdays), (scheduled_count + daily_target - 1) // daily_target)
    avg_per_day = scheduled_count / max(days_used, 1)

    console.print(f"[green]Scheduled {scheduled_count} jobs across {days_used} days (avg {avg_per_day:.1f}/day)[/green]")

    if scheduled_count < total_available:
        unscheduled = total_available - scheduled_count
        console.print(f"  [yellow]{unscheduled} qualified jobs could not fit in the schedule window.[/yellow]")
        console.print(f"  Increase schedule_days or daily_application_target in config.yaml.")

    # Summary by priority
    high = sum(1 for r in rows[:scheduled_count] if r["priority"] == "high")
    medium = sum(1 for r in rows[:scheduled_count] if r["priority"] == "medium")
    low = scheduled_count - high - medium
    console.print(f"  Priority breakdown: {high} high, {medium} medium, {low} low")


def _get_weekdays(schedule_days: int) -> list[date]:
    """Get a list of weekdays (Mon-Fri) within the schedule window starting tomorrow."""
    weekdays: list[date] = []
    current = date.today() + timedelta(days=1)
    end = current + timedelta(days=schedule_days)

    while current < end:
        if current.weekday() < 5:  # Mon=0, Fri=4
            weekdays.append(current)
        current += timedelta(days=1)

    return weekdays
