"""Public 3rd-party job board scrapers (Indeed, Naukri, Cutshort, Internshala, Foundit)."""

from __future__ import annotations

import asyncio
import logging
import re
from typing import Any
from urllib.parse import quote_plus

import httpx
from bs4 import BeautifulSoup
from playwright.async_api import Browser

from scrapers.base import BaseScraper
from scrapers.models import CompanyConfig, JobListing, ScrapeResult, ScraperSettings

ANTI_BOT_MARKERS: tuple[str, ...] = (
    "verify you are human",
    "cf-turnstile",
    "g-recaptcha",
    "hcaptcha",
    "access denied",
    "unusual traffic",
)


def _slugify(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")


class BaseJobBoardScraper(BaseScraper):
    """Shared base for public 3rd-party Indian & global job boards."""

    SOURCE_NAME: str = "Job Board"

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
        base_url: str = "",
    ) -> None:
        dummy_cfg = CompanyConfig(
            id=f"{self.SOURCE_NAME.lower()}_{city.lower().replace(' ', '_')}",
            name=f"{self.SOURCE_NAME} ({city})",
            state=state,
            city=city,
            area=areas[0] if len(areas) == 1 else "Multiple Areas",
            location_hub=f"{city}, {state}",
            career_url=base_url,
            scraper_type=self.SOURCE_NAME.lower(),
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
        self.logger = logging.getLogger(
            f"scraper.{self.SOURCE_NAME.lower()}.{city.lower().replace(' ', '_')}"
        )

    @staticmethod
    def _is_blocked_or_captcha(html: str) -> bool:
        lowered = (html or "").lower()
        return any(marker in lowered for marker in ANTI_BOT_MARKERS)

    async def _fetch_board_html(self, url: str, wait_selector: str | None = None) -> str:
        """Fetch a job board page politely via Playwright (with httpx fallback)."""
        await self.polite_delay(multiplier=0.8)
        if self.browser is not None:
            try:
                context, page = await self.open_page(url)
                try:
                    if wait_selector:
                        try:
                            await page.wait_for_selector(wait_selector, timeout=8000)
                        except Exception:
                            pass
                    await self.auto_scroll(page, max_scrolls=3)
                    html = await page.content()
                    if self._is_blocked_or_captcha(html):
                        self.logger.warning(
                            "%s returned an anti-bot/CAPTCHA gate at %s; skipping.",
                            self.SOURCE_NAME,
                            url,
                        )
                        return ""
                    return html
                finally:
                    await context.close()
            except Exception as exc:
                self.logger.debug("%s Playwright fetch failed (%s): %s", self.SOURCE_NAME, url, exc)

        try:
            soup = await self.fetch_static_html(url)
            html = str(soup)
            if self._is_blocked_or_captcha(html):
                self.logger.warning("%s returned anti-bot gate at %s; skipping.", self.SOURCE_NAME, url)
                return ""
            return html
        except Exception as exc:
            self.logger.debug("%s httpx fetch failed (%s): %s", self.SOURCE_NAME, url, exc)
            return ""

    async def _enrich_stage_two(self, jobs: list[JobListing], jd_selector: str | None = None) -> None:
        """Visit discovered detail pages concurrently (up to max_detail_pages_per_source)."""
        max_details = min(len(jobs), self.settings.max_detail_pages_per_source)
        detail_sem = asyncio.Semaphore(4)

        async def _enrich_one(job: JobListing) -> None:
            if not job.apply_url:
                return
            async with detail_sem:
                jd_text, jd_html = await self.fetch_detail_page_text(job.apply_url, jd_selector=jd_selector)
                self.enrich_job_from_jd(
                    job,
                    jd_text or "",
                    jd_html=jd_html,
                    allow_external_org_domains=True,
                )

        if max_details > 0:
            await asyncio.gather(*[_enrich_one(j) for j in jobs[:max_details]])


class IndeedPublicScraper(BaseJobBoardScraper):
    """Public Indeed India job board scraper."""

    SOURCE_NAME = "Indeed"

    async def scrape(self) -> list[JobListing]:
        jobs: list[JobListing] = []
        seen: set[str] = set()
        for start in (0, 10, 20, 30):
            url = (
                f"https://in.indeed.com/jobs?q={quote_plus(self.keywords)}"
                f"&l={quote_plus(f'{self.city}, {self.state}')}&start={start}"
            )
            html = await self._fetch_board_html(url, wait_selector="div.job_seen_beacon, a.jcs-JobTitle")
            page_jobs = self.parse_search_html(html)
            if not page_jobs:
                break
            for j in page_jobs:
                if j.apply_url not in seen:
                    seen.add(j.apply_url)
                    jobs.append(j)
            if len(jobs) >= 50:
                break
        await self._enrich_stage_two(jobs, jd_selector="#jobDescriptionText, .jobsearch-JobComponent-description")
        return jobs

    def parse_search_html(self, html: str) -> list[JobListing]:
        if not html:
            return []
        soup = BeautifulSoup(html, "lxml")
        jobs: list[JobListing] = []
        seen: set[str] = set()

        for card in soup.select("div.job_seen_beacon, td.resultContent, li.css-5lfssm"):
            title_el = card.select_one("a.jcs-JobTitle, h2.jobTitle a, h2.jobTitle span")
            comp_el = card.select_one("[data-testid='company-name'], span.companyName")
            loc_el = card.select_one("[data-testid='text-location'], div.companyLocation")
            link_el = card.select_one("a.jcs-JobTitle, a[href*='/rc/clk'], a[href*='/viewjob']")

            title = " ".join(title_el.get_text(" ", strip=True).split()) if title_el else ""
            company = " ".join(comp_el.get_text(" ", strip=True).split()) if comp_el else ""
            if not title or not company:
                continue

            href = str(link_el.get("href") or "") if link_el else ""
            apply_url = self.resolve_url(href, "https://in.indeed.com")
            if apply_url in seen:
                continue
            seen.add(apply_url)

            loc_text = " ".join(loc_el.get_text(" ", strip=True).split()) if loc_el else f"{self.city}, {self.state}"
            jobs.append(
                JobListing(
                    company_name=company,
                    job_title=title,
                    state=self.state,
                    city=self.city,
                    area=self.areas[0] if len(self.areas) == 1 else "Not Specified",
                    location=loc_text,
                    apply_url=apply_url,
                    source="Indeed",
                )
            )
        return jobs


class NaukriPublicScraper(BaseJobBoardScraper):
    """Public Naukri.com job board scraper."""

    SOURCE_NAME = "Naukri"

    async def scrape(self) -> list[JobListing]:
        kw_slug = _slugify(self.keywords) or "software-developer"
        city_slug = _slugify(self.city) or "mohali"
        jobs: list[JobListing] = []
        seen: set[str] = set()
        for page_num in (1, 2, 3):
            suffix = "" if page_num == 1 else f"-{page_num}"
            url = f"https://www.naukri.com/{kw_slug}-jobs-in-{city_slug}{suffix}"
            html = await self._fetch_board_html(url, wait_selector=".srp-jobtuple-wrapper, .cust-job-tuple")
            page_jobs = self.parse_search_html(html)
            if not page_jobs:
                break
            for j in page_jobs:
                if j.apply_url not in seen:
                    seen.add(j.apply_url)
                    jobs.append(j)
            if len(jobs) >= 50:
                break
        await self._enrich_stage_two(jobs, jd_selector=".styles_JDC__dang-inner-html__h0K4t, .job-desc")
        return jobs

    def parse_search_html(self, html: str) -> list[JobListing]:
        if not html:
            return []
        soup = BeautifulSoup(html, "lxml")
        jobs: list[JobListing] = []
        seen: set[str] = set()

        for card in soup.select(".srp-jobtuple-wrapper, .cust-job-tuple, article.jobTuple"):
            title_el = card.select_one("a.title, .title a")
            comp_el = card.select_one("a.comp-name, .comp-name, a.subTitle")
            loc_el = card.select_one(".locWdth, .loc span, .location")
            exp_el = card.select_one(".expwdth, .exp span, .experience")

            title = " ".join(title_el.get_text(" ", strip=True).split()) if title_el else ""
            company = " ".join(comp_el.get_text(" ", strip=True).split()) if comp_el else ""
            if not title or not company:
                continue

            href = str(title_el.get("href") or "") if title_el else ""
            apply_url = self.resolve_url(href, "https://www.naukri.com")
            if apply_url in seen:
                continue
            seen.add(apply_url)

            loc_text = " ".join(loc_el.get_text(" ", strip=True).split()) if loc_el else f"{self.city}, {self.state}"
            exp_text = " ".join(exp_el.get_text(" ", strip=True).split()) if exp_el else "Not Specified"
            jobs.append(
                JobListing(
                    company_name=company,
                    job_title=title,
                    state=self.state,
                    city=self.city,
                    area=self.areas[0] if len(self.areas) == 1 else "Not Specified",
                    experience_extracted=exp_text,
                    location=loc_text,
                    apply_url=apply_url,
                    source="Naukri",
                )
            )
        return jobs


class CutshortPublicScraper(BaseJobBoardScraper):
    """Public Cutshort.io job board scraper."""

    SOURCE_NAME = "Cutshort"

    async def scrape(self) -> list[JobListing]:
        city_slug = _slugify(self.city) or "mohali"
        url = f"https://cutshort.io/jobs/full-stack-jobs-in-{city_slug}"
        html = await self._fetch_board_html(url, wait_selector="a[href*='/job/'], [class*='JobCard']")
        jobs = self.parse_search_html(html)
        await self._enrich_stage_two(jobs)
        return jobs

    def parse_search_html(self, html: str) -> list[JobListing]:
        if not html:
            return []
        soup = BeautifulSoup(html, "lxml")
        jobs: list[JobListing] = []
        seen: set[str] = set()

        for card in soup.select("[class*='JobCard'], div.job-card, article"):
            link_el = card.select_one("a[href*='/job/'], a[href]")
            title_el = card.select_one("h2, h3, h4, a[href*='/job/']")
            comp_el = card.select_one("[class*='company'], .company-name, p")

            title = " ".join(title_el.get_text(" ", strip=True).split()) if title_el else ""
            company = " ".join(comp_el.get_text(" ", strip=True).split()) if comp_el else ""
            href = str(link_el.get("href") or "") if link_el else ""
            if not title or not company or "/job/" not in href:
                continue

            apply_url = self.resolve_url(href, "https://cutshort.io")
            if apply_url in seen:
                continue
            seen.add(apply_url)

            jobs.append(
                JobListing(
                    company_name=company,
                    job_title=title,
                    state=self.state,
                    city=self.city,
                    area=self.areas[0] if len(self.areas) == 1 else "Not Specified",
                    location=f"{self.city}, {self.state}",
                    apply_url=apply_url,
                    source="Cutshort",
                )
            )
        return jobs


class InternshalaPublicScraper(BaseJobBoardScraper):
    """Public Internshala Jobs scraper."""

    SOURCE_NAME = "Internshala"

    async def scrape(self) -> list[JobListing]:
        city_slug = _slugify(self.city) or "mohali"
        url = f"https://internshala.com/jobs/jobs-in-{city_slug}/"
        html = await self._fetch_board_html(url, wait_selector=".individual_internship")
        jobs = self.parse_search_html(html)
        await self._enrich_stage_two(jobs, jd_selector=".internship_details, .text-container")
        return jobs

    def parse_search_html(self, html: str) -> list[JobListing]:
        if not html:
            return []
        soup = BeautifulSoup(html, "lxml")
        jobs: list[JobListing] = []
        seen: set[str] = set()

        for card in soup.select(".individual_internship"):
            title_el = card.select_one(".job-title-href, h3.job-internship-name a, h3 a")
            comp_el = card.select_one(".company-name, .company_name a, p.company-name")
            loc_el = card.select_one(".locations a, .location_link")
            exp_el = card.select_one(".item_body")

            title = " ".join(title_el.get_text(" ", strip=True).split()) if title_el else ""
            company = " ".join(comp_el.get_text(" ", strip=True).split()) if comp_el else ""
            if not title or not company:
                continue

            href = str(title_el.get("href") or "") if title_el else ""
            apply_url = self.resolve_url(href, "https://internshala.com")
            if apply_url in seen:
                continue
            seen.add(apply_url)

            loc_text = " ".join(loc_el.get_text(" ", strip=True).split()) if loc_el else f"{self.city}, {self.state}"
            exp_text = " ".join(exp_el.get_text(" ", strip=True).split()) if exp_el else "Not Specified"
            jobs.append(
                JobListing(
                    company_name=company,
                    job_title=title,
                    state=self.state,
                    city=self.city,
                    area=self.areas[0] if len(self.areas) == 1 else "Not Specified",
                    experience_extracted=exp_text,
                    location=loc_text,
                    apply_url=apply_url,
                    source="Internshala",
                )
            )
        return jobs


class FounditPublicScraper(BaseJobBoardScraper):
    """Public Foundit (formerly Monster India) job board scraper."""

    SOURCE_NAME = "Foundit"

    async def scrape(self) -> list[JobListing]:
        url = (
            f"https://www.foundit.in/srp/results?query={quote_plus(self.keywords)}"
            f"&locations={quote_plus(self.city)}"
        )
        html = await self._fetch_board_html(url, wait_selector=".card-panel, .srpResultCardContainer")
        jobs = self.parse_search_html(html)
        await self._enrich_stage_two(jobs)
        return jobs

    def parse_search_html(self, html: str) -> list[JobListing]:
        if not html:
            return []
        soup = BeautifulSoup(html, "lxml")
        jobs: list[JobListing] = []
        seen: set[str] = set()

        for card in soup.select(".card-panel, .srpResultCardContainer, [class*='jobCard']"):
            title_el = card.select_one(".jobTitle a, h3 a, a[href*='/job/']")
            comp_el = card.select_one(".companyName a, .companyName, [class*='company']")
            loc_el = card.select_one(".details .location, [class*='location']")

            title = " ".join(title_el.get_text(" ", strip=True).split()) if title_el else ""
            company = " ".join(comp_el.get_text(" ", strip=True).split()) if comp_el else ""
            if not title or not company:
                continue

            href = str(title_el.get("href") or "") if title_el else ""
            apply_url = self.resolve_url(href, "https://www.foundit.in")
            if apply_url in seen:
                continue
            seen.add(apply_url)

            loc_text = " ".join(loc_el.get_text(" ", strip=True).split()) if loc_el else f"{self.city}, {self.state}"
            jobs.append(
                JobListing(
                    company_name=company,
                    job_title=title,
                    state=self.state,
                    city=self.city,
                    area=self.areas[0] if len(self.areas) == 1 else "Not Specified",
                    location=loc_text,
                    apply_url=apply_url,
                    source="Foundit",
                )
            )
        return jobs


class RemotivePublicScraper(BaseJobBoardScraper):
    """High-volume public Remotive Remote Jobs JSON API scraper."""

    SOURCE_NAME = "Remotive"

    async def scrape(self) -> list[JobListing]:
        url = "https://remotive.com/api/remote-jobs?category=software-dev&limit=100"
        try:
            async with httpx.AsyncClient(timeout=20.0, follow_redirects=True) as client:
                resp = await client.get(url)
                resp.raise_for_status()
                data = resp.json()
        except Exception as exc:
            self.logger.debug("Remotive API failed: %s", exc)
            return []

        jobs: list[JobListing] = []
        for item in data.get("jobs", []):
            title = str(item.get("title") or "").strip()
            company = str(item.get("company_name") or "").strip()
            apply_url = str(item.get("url") or "").strip()
            if not title or not company or not apply_url:
                continue
            loc = str(item.get("candidate_required_location") or "Worldwide Remote").strip()
            desc_html = str(item.get("description") or "")
            job = JobListing(
                company_name=company,
                job_title=title,
                state="Global",
                city="Remote",
                area="Worldwide / International Remote",
                work_mode="Remote",
                location=f"Remote ({loc})",
                apply_url=apply_url,
                source="Remotive",
            )
            self.enrich_job_from_jd(job, desc_html, jd_html=desc_html, allow_external_org_domains=True)
            jobs.append(job)
        return jobs


class ArbeitnowPublicScraper(BaseJobBoardScraper):
    """High-volume public Arbeitnow Jobs JSON API scraper."""

    SOURCE_NAME = "Arbeitnow"

    async def scrape(self) -> list[JobListing]:
        jobs: list[JobListing] = []
        async with httpx.AsyncClient(timeout=20.0, follow_redirects=True) as client:
            for page_num in (1, 2):
                try:
                    resp = await client.get(f"https://www.arbeitnow.com/api/job-board-api?page={page_num}")
                    resp.raise_for_status()
                    data = resp.json()
                except Exception as exc:
                    self.logger.debug("Arbeitnow API page %d failed: %s", page_num, exc)
                    break

                for item in data.get("data", []):
                    title = str(item.get("title") or "").strip()
                    company = str(item.get("company_name") or "").strip()
                    apply_url = str(item.get("url") or "").strip()
                    if not title or not company or not apply_url:
                        continue
                    is_remote = bool(item.get("remote"))
                    loc = str(item.get("location") or ("Remote" if is_remote else "International")).strip()
                    if not is_remote and "remote" not in loc.lower():
                        continue
                    desc_html = str(item.get("description") or "")
                    job = JobListing(
                        company_name=company,
                        job_title=title,
                        state="Global",
                        city="Remote",
                        area="Worldwide / International Remote",
                        work_mode="Remote",
                        location=f"Remote ({loc})",
                        apply_url=apply_url,
                        source="Arbeitnow",
                    )
                    self.enrich_job_from_jd(job, desc_html, jd_html=desc_html, allow_external_org_domains=True)
                    jobs.append(job)
        return jobs


JOB_BOARD_SCRAPERS: dict[str, type[BaseJobBoardScraper]] = {
    "indeed": IndeedPublicScraper,
    "naukri": NaukriPublicScraper,
    "cutshort": CutshortPublicScraper,
    "internshala": InternshalaPublicScraper,
    "foundit": FounditPublicScraper,
    "remotive": RemotivePublicScraper,
    "arbeitnow": ArbeitnowPublicScraper,
}


async def run_job_board_scrape(
    platform: str,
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
    """Run a 3rd-party job board scraper safely inside try/except."""
    scraper_cls = JOB_BOARD_SCRAPERS[platform.lower()]
    scraper = scraper_cls(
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
    logger = logging.getLogger(f"orchestrator.{platform}.{city.lower().replace(' ', '_')}")
    try:
        jobs = await scraper.run()
        logger.info("Finished %s (%s, %s): %d job(s).", scraper.SOURCE_NAME, city, state, len(jobs))
        return ScrapeResult(
            company_name=f"{scraper.SOURCE_NAME} ({city})",
            success=True,
            state=state,
            city=city,
            area=areas[0] if len(areas) == 1 else "Multiple Areas",
            career_page_url=scraper.config.career_url,
            source=scraper.SOURCE_NAME,
            jobs=jobs,
            hr_career_emails=scraper.hr_career_emails,
            general_emails=scraper.general_emails,
            engine_used="playwright" if browser else "httpx",
        )
    except Exception as exc:
        logger.exception("%s scraper failed for %s, %s: %s", scraper.SOURCE_NAME, city, state, exc)
        return ScrapeResult(
            company_name=f"{scraper.SOURCE_NAME} ({city})",
            success=False,
            state=state,
            city=city,
            area=areas[0] if len(areas) == 1 else "Multiple Areas",
            source=scraper.SOURCE_NAME,
            jobs=[],
            error=str(exc),
            engine_used="playwright" if browser else "httpx",
        )
