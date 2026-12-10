"""Scraper registry and factory for Mohali IT career portals."""

from __future__ import annotations

import asyncio
from typing import Any

from playwright.async_api import Browser

from scrapers.ats import GreenhouseScraper, WorkdayScraper, ZohoRecruitScraper
from scrapers.base import BaseScraper
from scrapers.companies import (
    BeboScraper,
    NetSolutionsScraper,
    SeasiaScraper,
    SignityScraper,
    SmartDataScraper,
    ZapbuildScraper,
)
from scrapers.generic import GenericConfigScraper
from scrapers.job_boards import JOB_BOARD_SCRAPERS, run_job_board_scrape
from scrapers.linkedin import LinkedInPublicScraper, run_linkedin_location_scrape
from scrapers.models import CompanyConfig, JobListing, ScrapeResult, ScraperSettings

SCRAPER_REGISTRY: dict[str, type[BaseScraper]] = {
    "generic": GenericConfigScraper,
    "zoho_recruit": ZohoRecruitScraper,
    "greenhouse": GreenhouseScraper,
    "workday": WorkdayScraper,
    "net_solutions": NetSolutionsScraper,
    "smartdata": SmartDataScraper,
    "signity": SignityScraper,
    "zapbuild": ZapbuildScraper,
    "bebo": BeboScraper,
    "seasia": SeasiaScraper,
}


def get_scraper(
    config: CompanyConfig,
    settings: ScraperSettings,
    semaphore: asyncio.Semaphore,
    browser: Browser | None = None,
    skills: list[str] | None = None,
    location_data: dict[str, Any] | None = None,
) -> BaseScraper:
    """Instantiate the appropriate scraper class for a given CompanyConfig."""
    scraper_cls = SCRAPER_REGISTRY.get(config.scraper_type.lower(), GenericConfigScraper)
    return scraper_cls(
        config=config,
        settings=settings,
        semaphore=semaphore,
        browser=browser,
        skills=skills,
        location_data=location_data,
    )


__all__ = [
    "BaseScraper",
    "CompanyConfig",
    "GenericConfigScraper",
    "GreenhouseScraper",
    "JOB_BOARD_SCRAPERS",
    "JobListing",
    "LinkedInPublicScraper",
    "ScrapeResult",
    "ScraperSettings",
    "WorkdayScraper",
    "ZohoRecruitScraper",
    "get_scraper",
    "run_job_board_scrape",
    "run_linkedin_location_scrape",
]
