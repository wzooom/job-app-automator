"""Resume parser — extracts structured data from .docx via python-docx + Claude CLI."""

from __future__ import annotations

import hashlib
import json
import logging
from pathlib import Path

from docx import Document

from ..config import AppConfig, DATA_DIR
from ..matcher.claude_cli import call_claude
from ..matcher.prompts import RESUME_PARSE_SCHEMA, build_resume_parse_prompt
from ..models import ResumeData

logger = logging.getLogger(__name__)

CACHE_PATH = DATA_DIR / "parsed_resume.json"


def parse_resume(docx_path: Path, config: AppConfig) -> ResumeData:
    """Parse a .docx resume into structured ResumeData.

    Caches the result in parsed_resume.json — only re-parses when the .docx file changes.
    """
    file_hash = _file_hash(docx_path)

    # Check cache
    if CACHE_PATH.exists():
        try:
            cached = json.loads(CACHE_PATH.read_text())
            if cached.get("_file_hash") == file_hash:
                logger.info("Using cached parsed resume")
                data = {k: v for k, v in cached.items() if not k.startswith("_")}
                return ResumeData(**data)
        except (json.JSONDecodeError, Exception) as e:
            logger.warning(f"Cache invalid, re-parsing: {e}")

    # Extract raw text
    raw_text = _extract_text(docx_path)
    if not raw_text.strip():
        raise ValueError(f"No text content found in {docx_path}")

    # Parse via Claude CLI
    prompt = build_resume_parse_prompt(raw_text)
    result = call_claude(prompt, json_schema=RESUME_PARSE_SCHEMA, config=config.claude)

    if not isinstance(result, dict):
        raise ValueError(f"Expected dict from Claude CLI, got {type(result)}")

    resume = ResumeData(**result)

    # Cache result with file hash
    cache_data = resume.model_dump()
    cache_data["_file_hash"] = file_hash
    CACHE_PATH.write_text(json.dumps(cache_data, indent=2, default=str))
    logger.info(f"Parsed resume cached to {CACHE_PATH}")

    return resume


def _extract_text(docx_path: Path) -> str:
    """Extract all text from a .docx file, including tables."""
    doc = Document(str(docx_path))
    lines: list[str] = []

    for para in doc.paragraphs:
        text = para.text.strip()
        if text:
            lines.append(text)

    for table in doc.tables:
        for row in table.rows:
            cells = [cell.text.strip() for cell in row.cells if cell.text.strip()]
            if cells:
                lines.append(" | ".join(cells))

    return "\n".join(lines)


def _file_hash(path: Path) -> str:
    """Get SHA256 hash of a file for cache invalidation."""
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(8192), b""):
            h.update(chunk)
    return h.hexdigest()[:16]


def load_cached_resume() -> ResumeData | None:
    """Load parsed resume from cache if available."""
    if not CACHE_PATH.exists():
        return None
    try:
        cached = json.loads(CACHE_PATH.read_text())
        data = {k: v for k, v in cached.items() if not k.startswith("_")}
        return ResumeData(**data)
    except Exception:
        return None
