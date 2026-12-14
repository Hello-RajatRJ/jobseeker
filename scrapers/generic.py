"""Generic config-driven scraper supporting CSS/XPath selectors, iframes, JSON-LD, and httpx fallback."""

from __future__ import annotations

import asyncio
import json
import re
from typing import Any

from bs4 import BeautifulSoup, Tag
from playwright.async_api import Frame, Locator, Page

from scrapers.base import BaseScraper
from scrapers.models import JobListing

EXPERIENCE_PATTERN = re.compile(
    r"(\d+\s*[-–to]+\s*\d+\s*\+?\s*(?:years?|yrs?)|\d+\+?\s*(?:years?|yrs?)|fresher)",
    re.IGNORECASE,
)


class GenericConfigScraper(BaseScraper):
    """Config-driven scraper that extracts job listings using selectors from companies.json."""

    async def scrape(self) -> list[JobListing]:
        """Scrape jobs using Playwright (with optional httpx static fallback)."""
        if self.config.engine == "httpx" or self.browser is None:
            return await self._scrape_static()

        try:
            return await self._scrape_playwright()
        except Exception as exc:
            if self.config.engine == "auto":
                self.logger.warning(
                    "Playwright failed for %s (%s). Falling back to httpx static scraper.",
                    self.config.name,
                    exc,
                )
                return await self._scrape_static()
            raise

    async def _scrape_playwright(self) -> list[JobListing]:
        """Render the career page in headless Chromium, handle pagination, and parse jobs."""
        context, page = await self.open_page()
        all_jobs: list[JobListing] = []
        last_html = ""
        try:
            for page_num in range(1, max(1, self.config.max_pages) + 1):
                if self.config.scroll:
                    await self.auto_scroll(page)

                if self.config.load_more_selector:
                    await self.click_load_more(page, self.config.load_more_selector)

                last_html = await page.content()
                self.collect_emails_from_html(last_html)

                page_jobs = await self._extract_from_playwright_page(page)
                self.logger.info(
                    "%s: extracted %d candidate listing(s) on page %d.",
                    self.config.name,
                    len(page_jobs),
                    page_num,
                )
                all_jobs.extend(page_jobs)

                if not self.config.next_page_selector or page_num >= self.config.max_pages:
                    break

                moved = await self._go_to_next_page(page, self.config.next_page_selector)
                if not moved:
                    break
        finally:
            await context.close()

        await self.discover_contact_page_emails(last_html)
        await self._enrich_jobs_stage_two(all_jobs)
        return all_jobs

    async def _enrich_jobs_stage_two(self, jobs: list[JobListing]) -> None:
        """Stage 2: Visit individual job detail URLs concurrently to extract full JDs & emails."""
        jd_selector = self.config.selectors.get("job_description")
        max_details = self.settings.max_detail_pages_per_source
        detail_sem = asyncio.Semaphore(4)

        detail_targets: list[JobListing] = []
        for job in jobs:
            if (
                not job.apply_url
                or job.apply_url.rstrip("/") == self.config.career_url.rstrip("/")
                or len(detail_targets) >= max_details
            ):
                if job.full_job_description or job.job_title:
                    self.enrich_job_from_jd(job, job.full_job_description or "")
            else:
                detail_targets.append(job)

        async def _enrich_one(job: JobListing) -> None:
            async with detail_sem:
                jd_text, jd_html = await self.fetch_detail_page_text(job.apply_url, jd_selector=jd_selector)
                self.enrich_job_from_jd(job, jd_text, jd_html=jd_html)

        if detail_targets:
            await asyncio.gather(*[_enrich_one(j) for j in detail_targets])

    async def _go_to_next_page(self, page: Page, selector: str) -> bool:
        """Click the next-page pagination link if present and enabled."""
        next_btn = page.locator(self._normalize_playwright_selector(selector)).first
        try:
            if await next_btn.count() == 0 or not await next_btn.is_visible():
                return False
            if not await next_btn.is_enabled():
                return False
            await next_btn.scroll_into_view_if_needed()
            await next_btn.click()
            await self.polite_delay(multiplier=0.8)
            try:
                await page.wait_for_load_state("networkidle", timeout=8000)
            except Exception:
                pass
            return True
        except Exception as exc:
            self.logger.debug("Pagination ended: %s", exc)
            return False

    async def _extract_from_playwright_page(self, page: Page) -> list[JobListing]:
        """Extract job cards from the main frame, child iframes, or JSON-LD fallback."""
        card_selector = self.config.selectors.get("job_card", "")
        jobs: list[JobListing] = []

        if card_selector:
            # 1. Try main frame
            jobs = await self._extract_cards_from_frame(page.main_frame, card_selector, page.url)

            # 2. If empty, inspect child iframes (common for embedded ATS portals)
            if not jobs:
                for frame in page.frames:
                    if frame == page.main_frame:
                        continue
                    frame_jobs = await self._extract_cards_from_frame(
                        frame, card_selector, frame.url or page.url
                    )
                    if frame_jobs:
                        self.logger.info(
                            "%s: found %d job(s) inside iframe %s",
                            self.config.name,
                            len(frame_jobs),
                            frame.url,
                        )
                        jobs.extend(frame_jobs)

        # 3. Fallback to structured JSON-LD JobPosting schema if DOM selectors matched nothing
        if not jobs:
            html = await page.content()
            jobs = self._extract_json_ld_jobs(html, page.url)
            if jobs:
                self.logger.info(
                    "%s: extracted %d job(s) from JSON-LD structured data.",
                    self.config.name,
                    len(jobs),
                )

        return jobs

    async def _extract_cards_from_frame(
        self, frame: Frame, card_selector: str, base_url: str
    ) -> list[JobListing]:
        """Extract JobListing objects from all matching card locators inside a Playwright Frame."""
        cards_locator = frame.locator(self._normalize_playwright_selector(card_selector))
        count = await cards_locator.count()
        if count == 0:
            return []

        results: list[JobListing] = []
        for idx in range(count):
            card = cards_locator.nth(idx)
            job = await self._parse_playwright_card(card, base_url)
            if job is not None:
                results.append(job)
        return results

    async def _parse_playwright_card(self, card: Locator, base_url: str) -> JobListing | None:
        """Parse a single Playwright card Locator into a JobListing."""
        selectors = self.config.selectors

        title = await self._get_locator_text(card, selectors.get("title"))
        if not title:
            return None

        department = await self._get_locator_text(card, selectors.get("department"))
        experience = await self._get_locator_text(card, selectors.get("experience"))
        location = await self._get_locator_text(card, selectors.get("location"))

        full_text = await self._safe_inner_text(card)
        card_emails = self.collect_emails_from_text(full_text)
        card_hr_emails = [e.email for e in card_emails if e.category == "HR / Careers"]

        # Infer experience from full card text if dedicated selector didn't match
        if not experience:
            match = EXPERIENCE_PATTERN.search(full_text)
            if match:
                experience = match.group(1)

        href = await self._get_locator_href(card, selectors.get("apply_url"))
        apply_url = self.resolve_url(href, base_url=base_url)

        return JobListing(
            company_name=self.config.name,
            job_title=title,
            state=self.config.state,
            city=self.config.city,
            area=self.config.area,
            department_or_category=department or "Not Specified",
            experience_extracted=experience or "Not Specified",
            location=location or self.config.default_location,
            apply_url=apply_url,
            hr_career_emails=", ".join(card_hr_emails),
            source="Company Career Page",
        )

    async def _get_locator_text(self, parent: Locator, selector: str | None) -> str:
        """Return trimmed text from the first matching child element, or empty string."""
        if not selector:
            return ""
        try:
            target = parent.locator(self._normalize_playwright_selector(selector)).first
            if await target.count() == 0:
                return ""
            text = await target.inner_text()
            return " ".join(text.split()).strip()
        except Exception:
            return ""

    async def _get_locator_href(self, parent: Locator, selector: str | None) -> str:
        """Extract href from a matching anchor inside the card, or from the card itself."""
        try:
            if selector:
                target = parent.locator(self._normalize_playwright_selector(selector)).first
                if await target.count() > 0:
                    href = await target.get_attribute("href")
                    if href:
                        return href
            # Check if the card itself is an <a> tag
            self_href = await parent.get_attribute("href")
            return self_href or ""
        except Exception:
            return ""

    async def _safe_inner_text(self, locator: Locator) -> str:
        """Safely read inner_text from a locator."""
        try:
            return await locator.inner_text()
        except Exception:
            return ""

    @staticmethod
    def _normalize_playwright_selector(selector: str) -> str:
        """Prefix bare XPath expressions with 'xpath=' so Playwright handles them natively."""
        stripped = selector.strip()
        if stripped.startswith(("//", ".//", "(//")) and not stripped.startswith("xpath="):
            return f"xpath={stripped}"
        return stripped

    async def _scrape_static(self) -> list[JobListing]:
        """Static HTML fallback using httpx + BeautifulSoup4."""
        soup = await self.fetch_static_html(self.config.career_url)
        html = str(soup)
        self.collect_emails_from_html(html)
        jobs = self.parse_static_soup(soup, self.config.career_url)
        await self.discover_contact_page_emails(html)
        await self._enrich_jobs_stage_two(jobs)
        return jobs

    def parse_static_soup(self, soup: BeautifulSoup, base_url: str) -> list[JobListing]:
        """Parse job cards from BeautifulSoup HTML using configured CSS selectors or JSON-LD."""
        selectors = self.config.selectors
        card_selector = selectors.get("job_card", "")
        jobs: list[JobListing] = []

        if card_selector and not card_selector.strip().startswith(("xpath=", "//", ".//")):
            for card in soup.select(card_selector):
                title = self._soup_text(card, selectors.get("title"))
                if not title:
                    continue
                department = self._soup_text(card, selectors.get("department"))
                experience = self._soup_text(card, selectors.get("experience"))
                card_text = card.get_text(" ", strip=True)
                card_emails = self.collect_emails_from_text(card_text)
                card_hr_emails = [e.email for e in card_emails if e.category == "HR / Careers"]
                if not experience:
                    match = EXPERIENCE_PATTERN.search(card_text)
                    if match:
                        experience = match.group(1)
                location = self._soup_text(card, selectors.get("location"))
                href = self._soup_href(card, selectors.get("apply_url"))
                jobs.append(
                    JobListing(
                        company_name=self.config.name,
                        job_title=title,
                        state=self.config.state,
                        city=self.config.city,
                        area=self.config.area,
                        department_or_category=department or "Not Specified",
                        experience_extracted=experience or "Not Specified",
                        location=location or self.config.default_location,
                        apply_url=self.resolve_url(href, base_url=base_url),
                        hr_career_emails=", ".join(card_hr_emails),
                        source="Company Career Page",
                    )
                )

        if not jobs:
            jobs = self._extract_json_ld_jobs(str(soup), base_url)

        return jobs

    @staticmethod
    def _soup_text(card: Tag, selector: str | None) -> str:
        if not selector or selector.strip().startswith(("xpath=", "//", ".//")):
            return ""
        el = card.select_one(selector)
        return " ".join(el.get_text(" ", strip=True).split()) if el else ""

    @staticmethod
    def _soup_href(card: Tag, selector: str | None) -> str:
        if selector and not selector.strip().startswith(("xpath=", "//", ".//")):
            el = card.select_one(selector)
            if el and el.get("href"):
                return str(el["href"])
        if card.name == "a" and card.get("href"):
            return str(card["href"])
        return ""

    def _extract_json_ld_jobs(self, html: str, base_url: str) -> list[JobListing]:
        """Extract schema.org JobPosting objects embedded in JSON-LD script tags."""
        soup = BeautifulSoup(html, "lxml")
        jobs: list[JobListing] = []

        for script in soup.find_all("script", attrs={"type": "application/ld+json"}):
            raw = script.string or script.get_text()
            if not raw:
                continue
            try:
                payload = json.loads(raw)
            except json.JSONDecodeError:
                continue

            for item in self._iter_job_postings(payload):
                title = str(item.get("title") or "").strip()
                if not title:
                    continue
                department = str(item.get("occupationalCategory") or item.get("industry") or "").strip()
                exp = self._parse_json_ld_experience(item.get("experienceRequirements"))
                location = self._parse_json_ld_location(item.get("jobLocation"))
                url = str(item.get("url") or base_url)
                jobs.append(
                    JobListing(
                        company_name=self.config.name,
                        job_title=title,
                        department_or_category=department or "Not Specified",
                        experience_required=exp or "Not Specified",
                        location=location or self.config.default_location,
                        apply_url=self.resolve_url(url, base_url=base_url),
                    )
                )

        return jobs

    def _iter_job_postings(self, payload: Any) -> list[dict[str, Any]]:
        """Recursively collect JSON-LD dicts with @type == 'JobPosting'."""
        found: list[dict[str, Any]] = []
        if isinstance(payload, list):
            for elem in payload:
                found.extend(self._iter_job_postings(elem))
        elif isinstance(payload, dict):
            node_type = payload.get("@type")
            if node_type == "JobPosting" or (isinstance(node_type, list) and "JobPosting" in node_type):
                found.append(payload)
            if "@graph" in payload:
                found.extend(self._iter_job_postings(payload["@graph"]))
        return found

    @staticmethod
    def _parse_json_ld_experience(value: Any) -> str:
        if isinstance(value, str):
            return value.strip()
        if isinstance(value, dict):
            months = value.get("monthsOfExperience")
            if months:
                years = round(float(months) / 12.0, 1)
                return f"{years:g} years"
        return ""

    @staticmethod
    def _parse_json_ld_location(value: Any) -> str:
        if isinstance(value, list) and value:
            value = value[0]
        if isinstance(value, dict):
            address = value.get("address", {})
            if isinstance(address, dict):
                parts = [
                    str(address.get("addressLocality") or "").strip(),
                    str(address.get("addressRegion") or "").strip(),
                ]
                joined = ", ".join(p for p in parts if p)
                if joined:
                    return joined
        return ""
