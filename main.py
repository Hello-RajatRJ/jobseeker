"""Main orchestrator for the unified Company Career + Public LinkedIn job pipeline."""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import sys
from pathlib import Path
from typing import Any, Callable

try:
    from playwright.async_api import async_playwright
except ImportError:
    async_playwright = None  # type: ignore[assignment]

from processor import export_results
from scrapers import (
    JOB_BOARD_SCRAPERS,
    CompanyConfig,
    JobListing,
    ScrapeResult,
    ScraperSettings,
    get_scraper,
    run_job_board_scrape,
    run_linkedin_location_scrape,
)

ALL_PLATFORMS: tuple[str, ...] = (
    "careers",
    "linkedin",
    "indeed",
    "naukri",
    "cutshort",
    "internshala",
    "foundit",
    "remotive",
    "arbeitnow",
)

BASE_DIR = Path(__file__).resolve().parent
DEFAULT_CONFIG_PATH = BASE_DIR / "config" / "companies.json"
DEFAULT_LOCATIONS_PATH = BASE_DIR / "config" / "locations.json"
DEFAULT_SKILLS_PATH = BASE_DIR / "config" / "skills.json"
DEFAULT_OUTPUT_DIR = BASE_DIR / "output"


def setup_logging(output_dir: Path, verbose: bool = False) -> None:
    """Configure console and file logging."""
    output_dir.mkdir(parents=True, exist_ok=True)
    log_level = logging.DEBUG if verbose else logging.INFO

    formatter = logging.Formatter(
        fmt="%(asctime)s | %(levelname)-8s | %(name)s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    root_logger = logging.getLogger()
    root_logger.setLevel(log_level)
    root_logger.handlers.clear()

    console_handler = logging.StreamHandler(sys.stdout)
    console_handler.setLevel(log_level)
    console_handler.setFormatter(formatter)

    file_handler = logging.FileHandler(output_dir / "scraper.log", encoding="utf-8")
    file_handler.setLevel(logging.DEBUG)
    file_handler.setFormatter(formatter)

    root_logger.addHandler(console_handler)
    root_logger.addHandler(file_handler)


def load_config(config_path: Path) -> tuple[ScraperSettings, list[CompanyConfig]]:
    """Load global settings and company configurations from JSON."""
    if not config_path.exists():
        raise FileNotFoundError(f"Configuration file not found: {config_path}")

    with config_path.open("r", encoding="utf-8") as fh:
        raw = json.load(fh)

    settings = ScraperSettings.from_dict(raw.get("settings", {}))
    companies = [CompanyConfig.from_dict(entry) for entry in raw.get("companies", [])]
    return settings, companies


def load_locations(locations_path: Path) -> dict[str, Any]:
    """Load State -> City -> Area hierarchy from config/locations.json."""
    if not locations_path.exists():
        return {"states": []}
    with locations_path.open("r", encoding="utf-8") as fh:
        return json.load(fh)


def load_skills(skills_path: Path) -> list[str]:
    """Load target JD skill keywords from config/skills.json."""
    if not skills_path.exists():
        return []
    with skills_path.open("r", encoding="utf-8") as fh:
        raw = json.load(fh)
    return [str(s).strip() for s in raw.get("skills", []) if str(s).strip()]


def filter_location_targets(
    location_data: dict[str, Any],
    state_filter: str | None = None,
    city_filter: str | None = None,
    area_filter: str | None = None,
) -> list[tuple[str, str, list[str]]]:
    """Return (state, city, areas) tuples filtered by optional CLI location flags."""
    targets: list[tuple[str, str, list[str]]] = []
    for state_entry in location_data.get("states", []):
        state_name = str(state_entry.get("state", "")).strip()
        if state_filter and state_filter.strip().lower() not in state_name.lower():
            continue

        for city_entry in state_entry.get("cities", []):
            city_name = str(city_entry.get("city", "")).strip()
            if city_filter and city_filter.strip().lower() not in city_name.lower():
                continue

            areas = [
                str(a.get("name", "")).strip()
                for a in city_entry.get("areas", [])
                if str(a.get("name", "")).strip()
            ]
            if area_filter:
                af = area_filter.strip().lower()
                areas = [a for a in areas if af in a.lower()]
                if not areas:
                    continue

            targets.append((state_name, city_name, areas))

    return targets


async def run_company_scraper(
    company: CompanyConfig,
    settings: ScraperSettings,
    semaphore: asyncio.Semaphore,
    browser,
    skills: list[str],
    location_data: dict[str, Any],
) -> ScrapeResult:
    """Run a single company scraper safely inside a try/except boundary."""
    logger = logging.getLogger(f"orchestrator.{company.id}")
    try:
        scraper = get_scraper(
            config=company,
            settings=settings,
            semaphore=semaphore,
            browser=browser,
            skills=skills,
            location_data=location_data,
        )
        jobs = await scraper.run()
        logger.info(
            "Finished %s: %d matching job(s), %d HR/career email(s).",
            company.name,
            len(jobs),
            len(scraper.hr_career_emails),
        )
        return ScrapeResult(
            company_name=company.name,
            success=True,
            state=company.state,
            city=company.city,
            area=company.area,
            career_page_url=company.career_url,
            source="Company Career Page",
            jobs=jobs,
            hr_career_emails=scraper.hr_career_emails,
            general_emails=scraper.general_emails,
            engine_used=company.engine,
        )
    except Exception as exc:
        logger.exception("Scraper failed for %s (%s): %s", company.name, company.career_url, exc)
        return ScrapeResult(
            company_name=company.name,
            success=False,
            state=company.state,
            city=company.city,
            area=company.area,
            career_page_url=company.career_url,
            source="Company Career Page",
            jobs=[],
            error=str(exc),
            engine_used=company.engine,
        )


async def run_pipeline(
    config_path: Path,
    locations_path: Path,
    skills_path: Path,
    output_dir: Path,
    company_filter: str | None = None,
    state_filter: str | None = None,
    city_filter: str | None = None,
    area_filter: str | None = None,
    skill_filter: str | None = None,
    concurrency: int | None = None,
    headless: bool = True,
    all_roles: bool = False,
    role_keywords: str | None = None,
    skip_linkedin: bool = False,
    linkedin_only: bool = False,
    platforms: list[str] | None = None,
    on_progress: Callable[[dict[str, Any]], None] | None = None,
) -> list[ScrapeResult]:
    """Execute Company Career and Public LinkedIn scrapers concurrently and export results."""
    logger = logging.getLogger("orchestrator")
    settings, companies = load_config(config_path)
    location_data = load_locations(locations_path)
    skills = load_skills(skills_path)

    skill_list = [s.strip() for s in (skill_filter or "").split(",") if s.strip()]
    if skill_list:
        existing_lower = {s.lower() for s in skills}
        for sf in skill_list:
            if sf.lower() not in existing_lower:
                skills.append(sf)
                existing_lower.add(sf.lower())
        settings.filter_by_role = True
        settings.target_role_keywords = [sf.lower() for sf in skill_list]

    if all_roles:
        settings.filter_by_role = False
    if role_keywords:
        settings.filter_by_role = True
        settings.target_role_keywords = [
            kw.strip().lower() for kw in role_keywords.split(",") if kw.strip()
        ]

    if platforms:
        active_platforms = {p.strip().lower() for p in platforms if p.strip()}
        if "all" in active_platforms:
            active_platforms = set(ALL_PLATFORMS)
    elif linkedin_only:
        active_platforms = {"linkedin"}
    elif skip_linkedin:
        active_platforms = {"careers"}
    else:
        active_platforms = set(ALL_PLATFORMS)

    # Filter companies by enabled flag + CLI filters
    enabled_companies: list[CompanyConfig] = (
        [c for c in companies if c.enabled] if "careers" in active_platforms else []
    )
    if company_filter:
        target = company_filter.strip().lower()
        enabled_companies = [
            c for c in enabled_companies if target in c.id.lower() or target in c.name.lower()
        ]
    if state_filter:
        sf = state_filter.strip().lower()
        enabled_companies = [c for c in enabled_companies if sf in c.state.lower()]
    if city_filter:
        cf = city_filter.strip().lower()
        enabled_companies = [c for c in enabled_companies if cf in c.city.lower()]
    if area_filter:
        af = area_filter.strip().lower()
        enabled_companies = [c for c in enabled_companies if af in c.area.lower()]

    board_platforms = [
        p for p in ("indeed", "naukri", "cutshort", "internshala", "foundit")
        if p in active_platforms
    ]
    global_json_platforms = [
        p for p in ("remotive", "arbeitnow")
        if p in active_platforms
    ]
    if company_filter or not ({"linkedin", *board_platforms} & active_platforms):
        location_targets = []
    elif not state_filter and not city_filter and not area_filter:
        # No location selected: fetch major Indian IT hubs + Pan-India + Global Remote
        location_targets = [
            ("Karnataka", "Bengaluru", ["Whitefield", "Electronic City"]),
            ("Telangana", "Hyderabad", ["HITEC City", "Gachibowli"]),
            ("Maharashtra", "Pune", ["Hinjewadi IT Park", "Kharadi"]),
            ("Maharashtra", "Mumbai", ["Andheri & SEEPZ", "Powai"]),
            ("Uttar Pradesh", "Noida", ["Sector 62", "Sector 125 & 126"]),
            ("Gujarat", "Ahmedabad", ["SG Highway", "Science City"]),
            ("Punjab", "Mohali", ["Phase 8B", "Sector 82 IT City"]),
            ("India", "India", ["Pan-India"]),
            ("Global", "Remote", ["Worldwide / International Remote"]),
        ]
    else:
        location_targets = filter_location_targets(location_data, state_filter, city_filter, area_filter)

    if not enabled_companies and not location_targets and not global_json_platforms:
        logger.warning("No matching companies or job-board location targets found.")
        export_results([], output_dir)
        return []

    max_workers = concurrency or settings.default_concurrency
    semaphore = asyncio.Semaphore(max(1, max_workers))
    logger.info(
        "Starting unified scraper: %d company portal(s), %d city target(s) across platforms=%s, concurrency=%d.",
        len(enabled_companies),
        len(location_targets),
        sorted(active_platforms),
        max_workers,
    )

    linkedin_keywords = " ".join(skill_list) if skill_list else "MERN MEAN Fullstack Agentic AI Automation"
    results: list[ScrapeResult] = []
    streamed_jobs: list[JobListing] = []

    def _filter_skill_jobs(raw_list: list[JobListing]) -> list[JobListing]:
        if not skill_list:
            return raw_list
        skill_lowers = [s.lower() for s in skill_list]
        return [
            j
            for j in raw_list
            if any(
                sk in j.skills_detected.lower()
                or sk in j.job_title.lower()
                or sk in j.full_job_description.lower()
                for sk in skill_lowers
            )
        ]

    async def _run_with_browser(browser_instance) -> list[ScrapeResult]:
        tasks = [
            run_company_scraper(company, settings, semaphore, browser_instance, skills, location_data)
            for company in enabled_companies
        ]
        # Run global public JSON APIs once (fast high-volume remote jobs)
        for gp in global_json_platforms:
            if not state_filter or state_filter.strip().lower() in {"global", "remote"}:
                tasks.append(
                    run_job_board_scrape(
                        platform=gp,
                        state="Global",
                        city="Remote",
                        areas=["Worldwide / International Remote"],
                        keywords=linkedin_keywords,
                        settings=settings,
                        semaphore=semaphore,
                        browser=browser_instance,
                        skills=skills,
                        location_data=location_data,
                    )
                )

        for state_name, city_name, areas in location_targets:
            if "linkedin" in active_platforms:
                tasks.append(
                    run_linkedin_location_scrape(
                        state=state_name,
                        city=city_name,
                        areas=areas,
                        keywords=linkedin_keywords,
                        settings=settings,
                        semaphore=semaphore,
                        browser=browser_instance,
                        skills=skills,
                        location_data=location_data,
                    )
                )
            for board in board_platforms:
                if board in JOB_BOARD_SCRAPERS:
                    tasks.append(
                        run_job_board_scrape(
                            platform=board,
                            state=state_name,
                            city=city_name,
                            areas=areas,
                            keywords=linkedin_keywords,
                            settings=settings,
                            semaphore=semaphore,
                            browser=browser_instance,
                            skills=skills,
                            location_data=location_data,
                        )
                    )

        total_tasks = len(tasks)
        done_count = 0
        collected_results: list[ScrapeResult] = []
        if on_progress:
            on_progress({"sources_done": 0, "sources_total": total_tasks, "jobs_found_so_far": 0, "latest_source": ""})

        for coro in asyncio.as_completed(tasks):
            res = await coro
            done_count += 1
            collected_results.append(res)
            if res.success and res.jobs:
                streamed_jobs.extend(_filter_skill_jobs(res.jobs))
                # Real-time incremental export so frontend immediately sees new jobs!
                try:
                    export_results(streamed_jobs, output_dir, scrape_results=collected_results)
                except Exception as exp_exc:
                    logger.debug("Incremental export skipped: %s", exp_exc)
            if on_progress:
                on_progress({
                    "sources_done": done_count,
                    "sources_total": total_tasks,
                    "jobs_found_so_far": len(streamed_jobs),
                    "latest_source": f"{res.company_name} ({len(res.jobs)})",
                })
        return collected_results

    if async_playwright is None:
        logger.warning("Playwright is not installed; running in httpx static mode.")
        results = await _run_with_browser(None)
    else:
        try:
            async with async_playwright() as p:
                browser = await p.chromium.launch(
                    headless=headless,
                    args=[
                        "--disable-blink-features=AutomationControlled",
                        "--no-sandbox",
                        "--disable-dev-shm-usage",
                    ],
                )
                try:
                    results = await _run_with_browser(browser)
                finally:
                    await browser.close()
        except (NotImplementedError, Exception) as exc:
            logger.warning(
                "Playwright browser unavailable (%s); falling back to httpx static mode.",
                exc,
            )
            results = await _run_with_browser(None)

    all_jobs: list[JobListing] = []
    succeeded = 0
    failed = 0
    for res in results:
        if res.success:
            succeeded += 1
            all_jobs.extend(res.jobs)
        else:
            failed += 1

    if skill_list:
        skill_lowers = [s.lower() for s in skill_list]
        all_jobs = [
            j
            for j in all_jobs
            if any(
                sk in j.skills_detected.lower()
                or sk in j.job_title.lower()
                or sk in j.full_job_description.lower()
                for sk in skill_lowers
            )
        ]

    csv_path, xlsx_path = export_results(all_jobs, output_dir, scrape_results=results)
    logger.info(
        "Pipeline complete | Sources succeeded: %d | Failed: %d | Total raw jobs: %d",
        succeeded,
        failed,
        len(all_jobs),
    )
    logger.info("Outputs saved to %s and %s", csv_path, xlsx_path)
    return results


def parse_args() -> argparse.Namespace:
    """Parse CLI arguments."""
    parser = argparse.ArgumentParser(
        description="Unified Company Career & Public LinkedIn job scraper."
    )
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG_PATH)
    parser.add_argument("--locations", type=Path, default=DEFAULT_LOCATIONS_PATH)
    parser.add_argument("--skills", type=Path, default=DEFAULT_SKILLS_PATH)
    parser.add_argument("--output-dir", type=Path, default=DEFAULT_OUTPUT_DIR)
    parser.add_argument("--state", type=str, default=None, help="Filter by State (e.g. 'Punjab').")
    parser.add_argument("--city", type=str, default=None, help="Filter by City (e.g. 'Mohali').")
    parser.add_argument("--area", type=str, default=None, help="Filter by Area/Hub (e.g. 'Phase 8B').")
    parser.add_argument("--skill", type=str, default=None, help="Filter by Skill (e.g. 'React').")
    parser.add_argument("--company", type=str, default=None, help="Filter by company id/name.")
    parser.add_argument("--concurrency", type=int, default=None)
    parser.add_argument("--all-roles", action="store_true", help="Disable role keyword filtering.")
    parser.add_argument("--role-keywords", type=str, default=None)
    parser.add_argument(
        "--platforms",
        type=str,
        default="all",
        help="Comma-separated platforms: all, careers, linkedin, indeed, naukri, cutshort, internshala, foundit.",
    )
    parser.add_argument("--skip-linkedin", action="store_true", help="Scrape only Company Career pages.")
    parser.add_argument("--linkedin-only", action="store_true", help="Scrape only Public LinkedIn jobs.")
    parser.add_argument("--no-headless", action="store_true", help="Show Chromium window.")
    parser.add_argument("--verbose", action="store_true", help="Enable debug logging.")
    return parser.parse_args()


def main() -> None:
    """CLI entry point."""
    if sys.platform == "win32":
        asyncio.set_event_loop_policy(asyncio.WindowsProactorEventLoopPolicy())
    args = parse_args()
    setup_logging(args.output_dir, verbose=args.verbose)
    asyncio.run(
        run_pipeline(
            config_path=args.config,
            locations_path=args.locations,
            skills_path=args.skills,
            output_dir=args.output_dir,
            company_filter=args.company,
            state_filter=args.state,
            city_filter=args.city,
            area_filter=args.area,
            skill_filter=args.skill,
            concurrency=args.concurrency,
            headless=not args.no_headless,
            all_roles=args.all_roles,
            role_keywords=args.role_keywords,
            skip_linkedin=args.skip_linkedin,
            linkedin_only=args.linkedin_only,
            platforms=(
                None
                if args.skip_linkedin or args.linkedin_only
                else [p.strip() for p in args.platforms.split(",") if p.strip()]
            ),
        )
    )


if __name__ == "__main__":
    main()
