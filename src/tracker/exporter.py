"""CSV exporter — generates a human-readable spreadsheet tracker."""

from __future__ import annotations

import csv
from datetime import datetime
from pathlib import Path

from ..config import DATA_DIR
from ..database import Database

EXPORT_DIR = DATA_DIR / "exports"


def export_csv(db: Database) -> Path:
    """Export all active jobs to a CSV tracker file."""
    EXPORT_DIR.mkdir(parents=True, exist_ok=True)

    timestamp = datetime.now().strftime("%Y-%m-%d")
    path = EXPORT_DIR / f"tracker_{timestamp}.csv"

    conn = db.connect()
    rows = conn.execute(
        """
        SELECT
            scheduled_date,
            priority,
            company,
            title,
            location,
            url,
            match_score,
            matching_skills,
            status,
            resume_suggestions,
            source
        FROM jobs
        WHERE is_active = 1
        ORDER BY
            CASE WHEN scheduled_date IS NOT NULL THEN 0 ELSE 1 END,
            scheduled_date,
            CASE priority
                WHEN 'high' THEN 0
                WHEN 'medium' THEN 1
                WHEN 'low' THEN 2
            END,
            match_score DESC
        """
    ).fetchall()

    headers = [
        "Scheduled Date",
        "Priority",
        "Company",
        "Title",
        "Location",
        "URL",
        "Match Score",
        "Matching Skills",
        "Status",
        "Has Suggestions",
        "Source",
    ]

    with open(path, "w", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(headers)
        for row in rows:
            writer.writerow([
                row["scheduled_date"] or "",
                (row["priority"] or "").upper(),
                row["company"],
                row["title"],
                row["location"],
                row["url"],
                f"{row['match_score']:.0f}" if row["match_score"] is not None else "",
                row["matching_skills"] or "",
                row["status"],
                "Yes" if row["resume_suggestions"] else "No",
                row["source"],
            ])

    return path
