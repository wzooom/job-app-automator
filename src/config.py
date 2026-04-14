"""Configuration management — loads config.yaml into validated Pydantic models."""

from __future__ import annotations

import sys
from pathlib import Path

import yaml
from pydantic import BaseModel, Field, field_validator

CONFIG_PATH = Path(__file__).resolve().parent.parent / "config.yaml"
DATA_DIR = Path(__file__).resolve().parent.parent / "data"


class UserProfile(BaseModel):
    name: str
    target_roles: list[str]
    target_keywords: list[str]
    location: str
    remote_ok: bool = True
    min_company_size: int = 50
    experience_levels: list[str] = ["new grad", "entry level", "junior"]
    match_threshold: float = Field(default=0.50, ge=0.0, le=1.0)
    daily_application_target: int = Field(default=8, ge=1)
    schedule_days: int = Field(default=14, ge=1)


class ScraperConfig(BaseModel):
    github_repos: list[str] = ["SimplifyJobs/New-Grad-Positions"]
    request_delay_min: float = Field(default=2.0, ge=0.5)
    request_delay_max: float = Field(default=5.0, ge=1.0)
    github_pat: str | None = None

    @field_validator("request_delay_max")
    @classmethod
    def max_gte_min(cls, v: float, info) -> float:
        min_val = info.data.get("request_delay_min", 2.0)
        if v < min_val:
            raise ValueError("request_delay_max must be >= request_delay_min")
        return v


class DiscoveryConfig(BaseModel):
    target_qualified_jobs: int = Field(default=100, ge=1)
    max_discovery_rounds: int = Field(default=15, ge=1)
    companies_per_claude_call: int = Field(default=30, ge=5)
    ats_probe_batch_size: int = Field(default=50, ge=1)
    enrich_batch_size: int = Field(default=50, ge=1)
    max_claude_enrichment_calls: int = Field(default=30, ge=0)


class ClaudeConfig(BaseModel):
    model: str = "sonnet"
    timeout_seconds: int = Field(default=120, ge=30)
    min_delay_between_calls: float = Field(default=2.0, ge=0.5)


class AppConfig(BaseModel):
    user_profile: UserProfile
    scraper: ScraperConfig = ScraperConfig()
    claude: ClaudeConfig = ClaudeConfig()
    discovery: DiscoveryConfig = DiscoveryConfig()


def load_config(path: Path | None = None) -> AppConfig:
    """Load and validate config from YAML file."""
    path = path or CONFIG_PATH
    if not path.exists():
        print(
            f"Error: Config file not found at {path}\n"
            f"Copy config.example.yaml to config.yaml and fill in your details.",
            file=sys.stderr,
        )
        sys.exit(1)

    with open(path) as f:
        raw = yaml.safe_load(f)

    if not raw or not isinstance(raw, dict):
        print(f"Error: Config file {path} is empty or invalid.", file=sys.stderr)
        sys.exit(1)

    try:
        return AppConfig(**raw)
    except Exception as e:
        print(f"Error: Invalid config file:\n{e}", file=sys.stderr)
        sys.exit(1)
