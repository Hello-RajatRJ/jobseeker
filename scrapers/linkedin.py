"""Logged-out public LinkedIn Jobs scraper with two-stage JD & email extraction."""

from __future__ import annotations

import asyncio
import logging
from typing import Any
from urllib.parse import quote_plus

from bs4 import BeautifulSoup
from playwright.async_api import Browser

from scrapers.base import BaseScraper
from scrapers.models import CompanyConfig, JobListing, ScrapeResult, ScraperSettings

LINKEDIN_GUEST_SEARCH_URL = "https://www.linkedin.com/jobs-guest/jobs/api/seeMoreJobPostings/search"
LINKEDIN_PUBLIC_SEARCH_URL = "https://www.linkedin.com/jobs/search"


class LinkedInPublicScraper(BaseScraper):
    """Scrapes public (logged-out) LinkedIn Jobs by State -> City -> Area without credentials."""

    def __init__(
        self,
        state: str,
        city: str,
        areas: list[str],
        keywords: str,
        settings: ScraperSettings,
        semaphore: asyncio.Semaphore,
        browser: Browser | None = None,
        skills: list[str] | None = None,
        location_data: dict[str, Any] | None = None,
    ) -> None:
        dummy_cfg = CompanyConfig(
            id=f"linkedin_{city.lower().replace(' ', '_')}",
            name=f"LinkedIn Public ({city})",
            state=state,
            city=city,
            area=areas[0] if len(areas) == 1 else "Multiple Areas",
            location_hub=f"{city}, {state}",
            career_url=LINKEDIN_PUBLIC_SEARCH_URL,
            scraper_type="linkedin_public",
            engine="playwright" if browser else "httpx",
        )
        super().__init__(
            config=dummy_cfg,
            settings=settings,
            semaphore=semaphore,
            browser=browser,
            skills=skills,
            location_data=location_data,
        )
        self.state = state
        self.city = city
        self.areas = areas
        self.keywords = keywords
        self.logger = logging.getLogger(f"scraper.linkedin.{city.lower().replace(' ', '_')}")

    def build_location_queries(self) -> list[tuple[str, str]]:
        """Build dynamic (area_label, location_query) pairs for LinkedIn search."""
        if self.state.lower() == "global" or self.city.lower() == "remote":
            return [
                ("Worldwide / International Remote", "Worldwide"),
                ("Remote", "United States"),
                ("Remote", "Europe"),
            ]
        if self.city.lower() == "india":
            return [("Pan-India", "India")]

        queries: list[tuple[str, str]] = []
        for area in self.areas:
            queries.append((area, f"{area}, {self.city}, {self.state}"))
        city_query = f"{self.city}, {self.state}"
        queries.append(("Not Specified", city_query))
        return queries

    async def scrape(self) -> list[JobListing]:
        """Stage 1: Discover public LinkedIn job URLs; Stage 2: Extract full JD & emails."""
        discovered: dict[str, JobListing] = {}
        max_jobs = self.settings.max_detail_pages_per_source

        # Stage 1: Listing discovery across area & city queries
        for area_label, loc_query in self.build_location_queries():
            if len(discovered) >= max_jobs:
                break
            cards = await self._fetch_public_search_cards(loc_query, area_label)
            for job in cards:
                dedup_key = job.apply_url or f"{job.company_name}:{job.job_title}"
                if dedup_key not in discovered:
                    discovered[dedup_key] = job
                if len(discovered) >= max_jobs:
                    break

        jobs = list(discovered.values())
        self.logger.info(
            "LinkedIn Stage 1 (%s, %s): discovered %d candidate job(s).",
            self.city,
            self.state,
            len(jobs),
        )

        # Stage 2: Visit public job detail pages concurrently to parse full JD & emails
        detail_sem = asyncio.Semaphore(4)

        async def _enrich_one(job: JobListing) -> None:
            if not job.apply_url:
                return
            async with detail_sem:
                jd_text, jd_html = await self.fetch_detail_page_text(
                    job.apply_url,
                    jd_selector=".show-more-less-html__markup, .description__text",
                )
                self.enrich_job_from_jd(
                    job,
                    jd_text,
                    jd_html=jd_html,
                    allow_external_org_domains=True,
                )

        if jobs:
            await asyncio.gather(*[_enrich_one(j) for j in jobs])

        return jobs

    async def _fetch_public_search_cards(
        self,
        location_query: str,
        default_area: str,
    ) -> list[JobListing]:
        """Fetch multiple pages of logged-out public LinkedIn job cards."""
        all_cards: list[JobListing] = []
        seen_urls: set[str] = set()

        for start in (0, 25, 50, 75):
            params = f"?keywords={quote_plus(self.keywords)}&location={quote_plus(location_query)}&start={start}"
            guest_url = f"{LINKEDIN_GUEST_SEARCH_URL}{params}"

            await self.polite_delay(multiplier=0.5)
            html = ""
            try:
                soup = await self.fetch_static_html(guest_url)
                html = str(soup)
            except Exception as exc:
                self.logger.debug("LinkedIn guest API fetch failed (%s); trying Playwright.", exc)
                if self.browser is not None and start == 0:
                    public_url = f"{LINKEDIN_PUBLIC_SEARCH_URL}{params}"
                    try:
                        context, page = await self.open_page(public_url)
                        try:
                            await self.auto_scroll(page, max_scrolls=3)
                            html = await page.content()
                        finally:
                            await context.close()
                    except Exception as pw_exc:
                        self.logger.warning(
                            "LinkedIn public search failed for '%s': %s",
                            location_query,
                            pw_exc,
                        )
                        break

            page_cards = self.parse_linkedin_search_html(html, default_area=default_area)
            if not page_cards:
                break
            for card in page_cards:
                if card.apply_url not in seen_urls:
                    seen_urls.add(card.apply_url)
                    all_cards.append(card)
            if len(all_cards) >= self.settings.max_detail_pages_per_source:
                break

        return all_cards

    def parse_linkedin_search_html(self, html: str, default_area: str = "Not Specified") -> list[JobListing]:
        """Parse public LinkedIn job cards from HTML."""
        if not html:
            return []

        soup = BeautifulSoup(html, "lxml")
        cards = soup.select("li, div.base-card, div.job-search-card")
        results: list[JobListing] = []
        seen_urls: set[str] = set()

        for card in cards:
            title_el = card.select_one("h3.base-search-card__title, h3, .base-search-card__title")
            company_el = card.select_one("h4.base-search-card__subtitle, h4, .base-search-card__subtitle")
            loc_el = card.select_one("span.job-search-card__location, .job-search-card__location")
            link_el = card.select_one("a.base-card__full-link, a[href*='/jobs/view/'], a[href]")

            title = " ".join(title_el.get_text(" ", strip=True).split()) if title_el else ""
            company = " ".join(company_el.get_text(" ", strip=True).split()) if company_el else ""
            if not title or not company:
                continue

            href = str(link_el.get("href") or "").split("?", 1)[0].strip() if link_el else ""
            if not href or href in seen_urls:
                continue
            seen_urls.add(href)

            loc_text = " ".join(loc_el.get_text(" ", strip=True).split()) if loc_el else f"{self.city}, {self.state}"
            results.append(
                JobListing(
                    company_name=company,
                    job_title=title,
                    state=self.state,
                    city=self.city,
                    area=default_area,
                    location=loc_text,
                    apply_url=href,
                    source="LinkedIn Public",
                )
            )

        return results


async def run_linkedin_location_scrape(
    state: str,
    city: str,
    areas: list[str],
    keywords: str,
    settings: ScraperSettings,
    semaphore: asyncio.Semaphore,
    browser: Browser | None,
    skills: list[str],
    location_data: dict[str, Any],
) -> ScrapeResult:
    """Safely run LinkedInPublicScraper for a city/areas group inside try/except."""
    logger = logging.getLogger(f"orchestrator.linkedin.{city.lower().replace(' ', '_')}")
    scraper = LinkedInPublicScraper(
        state=state,
        city=city,
        areas=areas,
        keywords=keywords,
        settings=settings,
        semaphore=semaphore,
        browser=browser,
        skills=skills,
        location_data=location_data,
    )
    try:
        jobs = await scraper.run()
        logger.info("Finished LinkedIn Public (%s, %s): %d job(s).", city, state, len(jobs))
        return ScrapeResult(
            company_name=f"LinkedIn Public ({city})",
            success=True,
            state=state,
            city=city,
            area=areas[0] if len(areas) == 1 else "Multiple Areas",
            career_page_url=LINKEDIN_PUBLIC_SEARCH_URL,
            source="LinkedIn Public",
            jobs=jobs,
            hr_career_emails=scraper.hr_career_emails,
            general_emails=scraper.general_emails,
            engine_used="playwright" if browser else "httpx",
        )
    except Exception as exc:
        logger.exception("LinkedIn Public scraper failed for %s, %s: %s", city, state, exc)
        return ScrapeResult(
            company_name=f"LinkedIn Public ({city})",
            success=False,
            state=state,
            city=city,
            area=areas[0] if len(areas) == 1 else "Multiple Areas",
            career_page_url=LINKEDIN_PUBLIC_SEARCH_URL,
            source="LinkedIn Public",
            jobs=[],
            error=str(exc),
            engine_used="playwright" if browser else "httpx",
        )
