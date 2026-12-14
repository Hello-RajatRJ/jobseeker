"""Abstract base scraper providing Playwright automation, httpx fallback, and anti-blocking."""

from __future__ import annotations

import asyncio
import logging
import random
import re
from abc import ABC, abstractmethod
from typing import Any, Iterable
from urllib.parse import urljoin, urlparse

import httpx
from bs4 import BeautifulSoup
from playwright.async_api import Browser, BrowserContext, Page, TimeoutError as PlaywrightTimeoutError

from scrapers.models import CompanyConfig, JobListing, ScraperSettings
from utils.email_extractor import (
    ExtractedEmail,
    extract_emails_from_html,
    extract_emails_from_text,
)
from utils.jd_analyzer import (
    clean_jd_html_to_text,
    detect_area,
    detect_skills,
    detect_work_mode,
    extract_experience,
    make_jd_summary,
)

# Realistic desktop User-Agent pool (Chrome, Edge, Firefox on Windows/macOS)
DESKTOP_USER_AGENTS: tuple[str, ...] = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/130.0.0.0 Safari/537.36 Edg/130.0.0.0",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:132.0) Gecko/20100101 Firefox/132.0",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 14_7_1) AppleWebKit/605.1.15 "
    "(KHTML, like Gecko) Version/18.1 Safari/605.1.15",
)

DESKTOP_VIEWPORTS: tuple[dict[str, int], ...] = (
    {"width": 1920, "height": 1080},
    {"width": 1440, "height": 900},
    {"width": 1536, "height": 864},
    {"width": 1366, "height": 768},
)

# Locations that indicate a role is strictly outside the Mohali/Tricity/Remote-India target
NON_LOCAL_EXCLUSIONS: tuple[str, ...] = (
    "united states",
    "usa",
    "uk only",
    "london",
    "canada",
    "toronto",
    "germany",
    "dubai",
    "uae",
    "australia",
    "singapore",
)


class BaseScraper(ABC):
    """Base class for all Mohali IT career portal scrapers."""

    def __init__(
        self,
        config: CompanyConfig,
        settings: ScraperSettings,
        semaphore: asyncio.Semaphore,
        browser: Browser | None = None,
        skills: list[str] | None = None,
        location_data: dict[str, Any] | None = None,
    ) -> None:
        self.config = config
        self.settings = settings
        self.semaphore = semaphore
        self.browser = browser
        self.skills = skills or []
        self.location_data = location_data or {}
        self.logger = logging.getLogger(f"scraper.{config.id}")
        self._discovered_emails: dict[str, ExtractedEmail] = {}

    def collect_emails_from_html(self, html: str) -> list[ExtractedEmail]:
        """Extract and store verified emails from an HTML document."""
        found = extract_emails_from_html(html, self.config.career_url)
        for item in found:
            self._discovered_emails.setdefault(item.email, item)
        return found

    def collect_emails_from_text(self, text: str) -> list[ExtractedEmail]:
        """Extract and store verified emails from plain text or job descriptions."""
        found = extract_emails_from_text(text, self.config.career_url)
        for item in found:
            self._discovered_emails.setdefault(item.email, item)
        return found

    def has_hr_career_email(self) -> bool:
        """Return True if at least one HR / Careers email has been discovered."""
        return any(item.category == "HR / Careers" for item in self._discovered_emails.values())

    @property
    def hr_career_emails(self) -> list[str]:
        """Unique HR / Careers emails discovered for this company."""
        return [
            item.email
            for item in self._discovered_emails.values()
            if item.category == "HR / Careers"
        ]

    @property
    def general_emails(self) -> list[str]:
        """Unique General Contact emails discovered for this company."""
        return [
            item.email
            for item in self._discovered_emails.values()
            if item.category == "General Contact"
        ]

    def find_contact_urls(self, html: str, base_url: str | None = None) -> list[str]:
        """Find /contact or /contact-us URLs from page links, with origin fallbacks."""
        origin_url = base_url or self.config.career_url
        parsed_origin = urlparse(origin_url)
        origin = f"{parsed_origin.scheme}://{parsed_origin.netloc}" if parsed_origin.netloc else origin_url

        candidates: list[str] = []
        if html:
            soup = BeautifulSoup(html, "lxml")
            for anchor in soup.select("a[href]"):
                href = str(anchor.get("href") or "").strip()
                text = " ".join(anchor.get_text(" ", strip=True).lower().split())
                href_lower = href.lower()
                if any(tok in href_lower for tok in ("/contact", "contact-us")) or text in {
                    "contact",
                    "contact us",
                    "get in touch",
                }:
                    resolved = self.resolve_url(href, base_url=origin_url)
                    if urlparse(resolved).netloc == parsed_origin.netloc and resolved not in candidates:
                        candidates.append(resolved)

        for suffix in ("/contact-us", "/contact"):
            fallback_url = urljoin(origin, suffix)
            if fallback_url not in candidates:
                candidates.append(fallback_url)

        return candidates[:2]

    async def discover_contact_page_emails(self, career_html: str = "") -> None:
        """Fallback to /contact or /contact-us when no HR/Career email is on the Careers page."""
        if self.has_hr_career_email():
            return

        contact_urls = self.find_contact_urls(career_html, self.config.career_url)
        for contact_url in contact_urls:
            if contact_url.rstrip("/") == self.config.career_url.rstrip("/"):
                continue
            self.logger.info(
                "%s: no HR/career email on Careers page; checking contact page %s",
                self.config.name,
                contact_url,
            )
            try:
                await self.polite_delay(multiplier=0.5)
                soup = await self.fetch_static_html(contact_url)
                self.collect_emails_from_html(str(soup))
                if self.has_hr_career_email():
                    break
            except Exception as exc:
                self.logger.debug(
                    "%s: httpx contact lookup failed for %s (%s)",
                    self.config.name,
                    contact_url,
                    exc,
                )
                if self.browser is not None:
                    try:
                        context, page = await self.open_page(contact_url)
                        try:
                            html = await page.content()
                            self.collect_emails_from_html(html)
                        finally:
                            await context.close()
                        if self.has_hr_career_email():
                            break
                    except Exception as pw_exc:
                        self.logger.debug(
                            "%s: Playwright contact lookup failed for %s (%s)",
                            self.config.name,
                            contact_url,
                            pw_exc,
                        )

    async def polite_delay(self, multiplier: float = 1.0) -> None:
        """Sleep for a randomized polite interval between requests."""
        low = self.settings.min_delay_seconds * multiplier
        high = self.settings.max_delay_seconds * multiplier
        delay = random.uniform(low, max(low, high))
        self.logger.debug("Sleeping %.2fs before next action.", delay)
        await asyncio.sleep(delay)

    def random_user_agent(self) -> str:
        """Select a random desktop User-Agent string."""
        return random.choice(DESKTOP_USER_AGENTS)

    def random_viewport(self) -> dict[str, int]:
        """Select a random standard desktop viewport size."""
        return random.choice(DESKTOP_VIEWPORTS)

    def resolve_url(self, href: str | None, base_url: str | None = None) -> str:
        """Convert a relative or protocol-relative href into an absolute URL."""
        if not href:
            return self.config.career_url
        cleaned = href.strip()
        if cleaned.startswith(("javascript:", "mailto:", "tel:", "#")):
            return self.config.career_url
        return urljoin(base_url or self.config.career_url, cleaned)

    def is_target_location(self, location_text: str | None) -> bool:
        """Return True if the job location matches Mohali, Chandigarh, Hybrid, or Remote-India.

        If no location text is provided on a Mohali-based company's portal, we assume
        it is local unless an explicit non-local location is stated.
        """
        if not location_text:
            return True

        normalized = " ".join(location_text.lower().split())
        if not normalized or normalized in {"not specified", "n/a", "-"}:
            return True

        # Check explicit target keywords first
        if any(keyword in normalized for keyword in self.settings.target_locations):
            return True

        # Also allow any configured State, City, Area, or alias from locations.json
        for state_entry in self.location_data.get("states", []):
            state_name = str(state_entry.get("state", "")).strip().lower()
            if state_name and state_name in normalized:
                return True
            for city_entry in state_entry.get("cities", []):
                city_name = str(city_entry.get("city", "")).strip().lower()
                if city_name and city_name in normalized:
                    return True
                for area_entry in city_entry.get("areas", []):
                    area_name = str(area_entry.get("name", "")).strip().lower()
                    if area_name and area_name in normalized:
                        return True
                    for alias in area_entry.get("aliases", []):
                        alias_str = str(alias).strip().lower()
                        if alias_str and alias_str in normalized:
                            return True

        # Reject if it explicitly mentions a non-local country/city without any target keyword
        if any(excl in normalized for excl in NON_LOCAL_EXCLUSIONS):
            return False

        return False

    async def _create_context(self) -> BrowserContext:
        """Create an isolated Playwright BrowserContext with randomized headers and viewport."""
        if self.browser is None:
            raise RuntimeError("Playwright browser instance is not initialized.")

        user_agent = self.random_user_agent()
        viewport = self.random_viewport()
        context = await self.browser.new_context(
            user_agent=user_agent,
            viewport=viewport,
            locale="en-IN",
            timezone_id="Asia/Kolkata",
            extra_http_headers={
                "Accept-Language": "en-IN,en-US;q=0.9,en;q=0.8",
                "DNT": "1",
            },
        )
        # Block heavy binary assets to speed up rendering and reduce bandwidth
        await context.route(
            "**/*",
            lambda route: route.abort()
            if route.request.resource_type in {"image", "media", "font"}
            else route.continue_(),
        )
        return context

    async def open_page(self, url: str | None = None) -> tuple[BrowserContext, Page]:
        """Navigate to the target URL with Playwright and wait for initial load."""
        target_url = url or self.config.career_url
        context = await self._create_context()
        page = await context.new_page()
        page.set_default_timeout(self.settings.page_timeout_ms)

        self.logger.info("Navigating to %s", target_url)
        try:
            await page.goto(target_url, wait_until="domcontentloaded", timeout=self.settings.page_timeout_ms)
            # Allow client-side JS frameworks (React/Angular/ATS widgets) to hydrate
            try:
                await page.wait_for_load_state("networkidle", timeout=10000)
            except PlaywrightTimeoutError:
                self.logger.debug("Network did not go idle within 10s; continuing with current DOM.")

            if self.config.wait_for_selector:
                try:
                    await page.wait_for_selector(self.config.wait_for_selector, timeout=10000)
                except PlaywrightTimeoutError:
                    self.logger.debug(
                        "wait_for_selector '%s' timed out; proceeding to parse available DOM.",
                        self.config.wait_for_selector,
                    )
        except Exception:
            await context.close()
            raise

        return context, page

    async def auto_scroll(self, page: Page, max_scrolls: int = 8) -> None:
        """Scroll down incrementally to trigger lazy-loaded job listings."""
        previous_height = await page.evaluate("document.body.scrollHeight")
        for step in range(max_scrolls):
            await page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
            await asyncio.sleep(random.uniform(0.8, 1.5))
            new_height = await page.evaluate("document.body.scrollHeight")
            if new_height == previous_height:
                self.logger.debug("Auto-scroll reached bottom after %d step(s).", step + 1)
                break
            previous_height = new_height

    async def click_load_more(self, page: Page, selector: str, max_clicks: int = 10) -> None:
        """Repeatedly click a 'Load More' button while it remains visible and enabled."""
        for click_idx in range(max_clicks):
            locator = page.locator(selector).first
            try:
                if await locator.count() == 0 or not await locator.is_visible():
                    break
                if not await locator.is_enabled():
                    break
                self.logger.debug("Clicking Load More button (%d/%d).", click_idx + 1, max_clicks)
                await locator.scroll_into_view_if_needed()
                await locator.click()
                await self.polite_delay(multiplier=0.7)
            except Exception as exc:
                self.logger.debug("Stopped Load More clicks: %s", exc)
                break

    async def fetch_static_html(self, url: str | None = None) -> BeautifulSoup:
        """Lightweight HTTPX + BeautifulSoup4 fallback for static HTML career pages."""
        target_url = url or self.config.career_url
        headers = {
            "User-Agent": self.random_user_agent(),
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "en-IN,en-US;q=0.9,en;q=0.8",
        }
        self.logger.info("Fetching static HTML via httpx: %s", target_url)
        async with httpx.AsyncClient(
            headers=headers,
            follow_redirects=True,
            timeout=self.settings.page_timeout_ms / 1000.0,
        ) as client:
            response = await client.get(target_url)
            response.raise_for_status()
            return BeautifulSoup(response.text, "lxml")

    async def fetch_detail_page_text(
        self,
        url: str,
        jd_selector: str | None = None,
    ) -> tuple[str, str]:
        """Stage 2 helper: fetch a job detail page and return (plain_jd_text, raw_html)."""
        if not url or url.rstrip("/") == self.config.career_url.rstrip("/"):
            return "", ""

        await self.polite_delay(multiplier=0.4)
        html = ""
        try:
            soup = await self.fetch_static_html(url)
            html = str(soup)
        except Exception as exc:
            self.logger.debug("httpx detail fetch failed for %s (%s)", url, exc)
            if self.browser is not None:
                try:
                    context, page = await self.open_page(url)
                    try:
                        html = await page.content()
                    finally:
                        await context.close()
                except Exception as pw_exc:
                    self.logger.debug("Playwright detail fetch failed for %s (%s)", url, pw_exc)
                    return "", ""

        if not html:
            return "", ""

        soup = BeautifulSoup(html, "lxml")
        if jd_selector and not jd_selector.strip().startswith(("xpath=", "//", ".//")):
            container = soup.select_one(jd_selector)
            if container:
                return clean_jd_html_to_text(str(container)), html

        for fallback_sel in (
            ".show-more-less-html__markup",
            ".description__text",
            "main",
            "article",
            "[class*='job-description']",
            "[class*='description']",
        ):
            container = soup.select_one(fallback_sel)
            if container:
                text = clean_jd_html_to_text(str(container))
                if len(text) > 80:
                    return text, html

        return clean_jd_html_to_text(html), html

    def enrich_job_from_jd(
        self,
        job: JobListing,
        jd_text: str,
        jd_html: str = "",
        allow_external_org_domains: bool = False,
    ) -> JobListing:
        """Analyze full JD text to populate summary, skills, experience, work_mode, area, and emails."""
        clean_jd = clean_jd_html_to_text(jd_text)
        if clean_jd:
            job.full_job_description = clean_jd
            job.jd_summary = make_jd_summary(clean_jd, max_chars=300)

            matched_skills = detect_skills(clean_jd, self.skills)
            if not matched_skills and job.job_title:
                matched_skills = detect_skills(job.job_title, self.skills)
            if matched_skills:
                job.skills_detected = ", ".join(matched_skills)

            if job.experience_extracted in {"", "Not Specified"}:
                job.experience_extracted = extract_experience(clean_jd)

            job.work_mode = detect_work_mode(f"{job.job_title} {job.location} {clean_jd}")
            job.area = detect_area(
                f"{job.location} {clean_jd}",
                self.location_data,
                target_city=job.city,
                default_area=job.area,
            )

            jd_emails = extract_emails_from_text(
                clean_jd,
                self.config.career_url,
                allow_external_org_domains=allow_external_org_domains,
            )
            if jd_html:
                html_emails = extract_emails_from_html(
                    jd_html,
                    self.config.career_url,
                    allow_external_org_domains=allow_external_org_domains,
                )
                jd_emails = list({e.email: e for e in (jd_emails + html_emails)}.values())

            for item in jd_emails:
                self._discovered_emails.setdefault(item.email, item)

            hr_list = [e.email for e in jd_emails if e.category == "HR / Careers"]
            if hr_list:
                existing = [e.strip() for e in job.hr_career_emails.split(",") if e.strip()]
                job.hr_career_emails = ", ".join(list(dict.fromkeys(existing + hr_list)))
        else:
            title_skills = detect_skills(job.job_title, self.skills)
            if title_skills and not job.skills_detected:
                job.skills_detected = ", ".join(title_skills)
            if not job.work_mode:
                job.work_mode = detect_work_mode(f"{job.job_title} {job.location}")

        return job

    def match_target_role(self, job: JobListing) -> list[str]:
        """Return matching role keywords across title, department, skills, and JD."""
        if not self.settings.target_role_keywords:
            return []

        searchable = (
            f"{job.job_title} {job.department_or_category} "
            f"{job.skills_detected} {job.full_job_description}"
        ).lower()
        matched: list[str] = []
        for kw in self.settings.target_role_keywords:
            pattern = rf"(?<![a-z0-9]){re.escape(kw)}(?![a-z0-9])"
            if re.search(pattern, searchable):
                matched.append(kw)
        return matched

    def filter_jobs(self, jobs: Iterable[JobListing]) -> list[JobListing]:
        """Keep only jobs matching target locations and (if enabled) target tech roles."""
        filtered: list[JobListing] = []
        for job in jobs:
            if not job.job_title:
                continue
            if not self.is_target_location(job.location):
                self.logger.debug(
                    "Filtered out non-target location '%s' for role '%s'",
                    job.location,
                    job.job_title,
                )
                continue

            matched = self.match_target_role(job)
            if self.settings.filter_by_role and not matched:
                self.logger.debug(
                    "Filtered out non-matching role '%s' (dept: '%s')",
                    job.job_title,
                    job.department_or_category,
                )
                continue

            if matched:
                job.matched_keywords = ", ".join(matched)
            filtered.append(job)
        return filtered

    async def run(self) -> list[JobListing]:
        """Acquire the concurrency semaphore, wait politely, and execute scrape()."""
        async with self.semaphore:
            await self.polite_delay(multiplier=0.4)
            raw_jobs = await self.scrape()
            filtered = self.filter_jobs(raw_jobs)
            company_hr_str = ", ".join(self.hr_career_emails)
            if company_hr_str:
                for job in filtered:
                    if not job.hr_career_emails:
                        job.hr_career_emails = company_hr_str
                    else:
                        existing = [e.strip() for e in job.hr_career_emails.split(",") if e.strip()]
                        merged = list(dict.fromkeys(existing + self.hr_career_emails))
                        job.hr_career_emails = ", ".join(merged)
            return filtered

    @abstractmethod
    async def scrape(self) -> list[JobListing]:
        """Execute the scraping logic for this company and return raw JobListing items."""
        raise NotImplementedError
