"""Abstract base scraper and scraper registry."""

from __future__ import annotations

from abc import ABC, abstractmethod

from ..config import AppConfig
from ..models import Job


class BaseScraper(ABC):
    """Abstract base class for all job scrapers."""

    def __init__(self, config: AppConfig):
        self.config = config

    @abstractmethod
    async def scrape(self) -> list[Job]:
        """Scrape jobs and return a list of Job models."""
        ...

    @abstractmethod
    async def check_active(self, url: str) -> bool:
        """Check if a specific job URL is still active."""
        ...


def get_scraper_classes(name: str | None = None) -> dict[str, type[BaseScraper]]:
    """Get scraper classes by name, or all scrapers if name is None.

    Only imports scrapers that exist to avoid import errors for unbuilt modules.
    """
    registry: dict[str, type[BaseScraper]] = {}

    try:
        from .github_lists import GitHubListsScraper
        registry["github_lists"] = GitHubListsScraper
    except ImportError:
        pass

    try:
        from .career_pages import CareerPagesScraper
        registry["career_pages"] = CareerPagesScraper
    except ImportError:
        pass

    if name:
        if name in registry:
            return {name: registry[name]}
        return {}

    return registry
