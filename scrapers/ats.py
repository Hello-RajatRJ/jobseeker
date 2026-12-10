"""Modular ATS platform scrapers (Zoho Recruit, Greenhouse, Workday)."""

from __future__ import annotations

from scrapers.generic import GenericConfigScraper
from scrapers.models import JobListing


class ZohoRecruitScraper(GenericConfigScraper):
    """Scraper for Zoho Recruit career portals and embedded Zoho Recruit iframes."""

    DEFAULT_SELECTORS = {
        "job_card": ".cw-job-row, .rec-job-info, tr.jobDetailRow, .zoho-job-item",
        "title": ".cw-job-title, .rec-job-title, a.jobTitle, h3, h4",
        "department": ".cw-job-dept, .rec-department, .department",
        "experience": ".cw-job-exp, .rec-experience, .experience",
        "location": ".cw-job-location, .rec-location, .location",
        "apply_url": "a[href]",
    }

    async def scrape(self) -> list[JobListing]:
        for key, default_val in self.DEFAULT_SELECTORS.items():
            self.config.selectors.setdefault(key, default_val)
        return await super().scrape()


class GreenhouseScraper(GenericConfigScraper):
    """Scraper for Greenhouse job boards (boards.greenhouse.io or embedded)."""

    DEFAULT_SELECTORS = {
        "job_card": ".opening, div.opening, tr.job-post",
        "title": "a, .body--medium",
        "department": ".department, section h2, section h3",
        "location": ".location, .body--metadata",
        "apply_url": "a[href]",
    }

    async def scrape(self) -> list[JobListing]:
        for key, default_val in self.DEFAULT_SELECTORS.items():
            self.config.selectors.setdefault(key, default_val)
        return await super().scrape()


class WorkdayScraper(GenericConfigScraper):
    """Scraper for Workday JS-rendered career portals (myworkdayjobs.com)."""

    DEFAULT_SELECTORS = {
        "job_card": "li[data-automation-id='listItem'], li.css-1q2dra3",
        "title": "a[data-automation-id='jobTitle']",
        "location": "dd.css-129m7dg, [data-automation-id='locations']",
        "apply_url": "a[data-automation-id='jobTitle']",
    }

    async def scrape(self) -> list[JobListing]:
        for key, default_val in self.DEFAULT_SELECTORS.items():
            self.config.selectors.setdefault(key, default_val)
        self.config.wait_for_selector = (
            self.config.wait_for_selector or "li[data-automation-id='listItem']"
        )
        return await super().scrape()
