"""Unit tests for unified location/skill config, JD analyzer, LinkedIn parser, email extractor, and 4-sheet exports."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pandas as pd
from bs4 import BeautifulSoup

from main import filter_location_targets, load_config, load_locations, load_skills
from processor import ALL_JOBS_COLUMNS, build_dataframe, export_results
from scrapers.generic import GenericConfigScraper
from scrapers.job_boards import IndeedPublicScraper, InternshalaPublicScraper, NaukriPublicScraper
from scrapers.linkedin import LinkedInPublicScraper
from scrapers.models import CompanyConfig, JobListing, ScrapeResult, ScraperSettings
from utils.email_extractor import extract_emails_from_html, extract_emails_from_text
from utils.jd_analyzer import (
    detect_area,
    detect_skills,
    detect_work_mode,
    extract_experience,
    make_jd_summary,
)


def test_configs_load_cleanly() -> None:
    base_dir = Path(__file__).resolve().parent.parent
    settings, companies = load_config(base_dir / "config" / "companies.json")
    locations = load_locations(base_dir / "config" / "locations.json")
    skills = load_skills(base_dir / "config" / "skills.json")

    assert settings.default_concurrency == 3
    assert len(companies) >= 6
    assert all(c.state and c.city and c.area for c in companies)
    assert "React" in skills and "Agentic AI" in skills

    targets = filter_location_targets(locations, state_filter="Punjab", city_filter="Mohali", area_filter="Phase 8B")
    assert targets == [("Punjab", "Mohali", ["Phase 8B"])]

    global_targets = filter_location_targets(locations, state_filter="Global", city_filter="Remote")
    assert len(global_targets) == 1
    li_global = LinkedInPublicScraper("Global", "Remote", ["Worldwide / International Remote"], "MERN", settings, asyncio.Semaphore(1))
    assert any(loc == "Worldwide" for _, loc in li_global.build_location_queries())


def test_jd_analyzer_and_micro_area_detection() -> None:
    base_dir = Path(__file__).resolve().parent.parent
    locations = load_locations(base_dir / "config" / "locations.json")
    skills = load_skills(base_dir / "config" / "skills.json")

    jd = (
        "We are hiring a Full Stack MERN Developer (React, Node.js, MongoDB, AWS) "
        "with 2-4 years experience. Work mode: Hybrid at our Phase 8B, Mohali office. "
        "Send your CV to careers@techmohali.in."
    )
    assert set(detect_skills(jd, skills)) >= {"Full Stack", "MERN", "React", "Node.js", "MongoDB", "AWS"}
    assert extract_experience(jd) == "2-4 years"
    assert detect_work_mode(jd) == "Hybrid"
    assert detect_area(jd, locations, target_city="Mohali", default_area="Not Specified") == "Phase 8B"
    assert len(make_jd_summary(jd * 5, max_chars=300)) == 300


def test_linkedin_public_search_parser_and_external_jd_email() -> None:
    settings = ScraperSettings()
    scraper = LinkedInPublicScraper(
        state="Punjab",
        city="Mohali",
        areas=["Phase 8B"],
        keywords="MERN",
        settings=settings,
        semaphore=asyncio.Semaphore(1),
        skills=["React", "Node.js", "MERN"],
    )
    html = """
    <ul>
      <li>
        <div class="base-card">
          <h3 class="base-search-card__title">MERN Stack Developer</h3>
          <h4 class="base-search-card__subtitle">Acme Mohali Tech</h4>
          <span class="job-search-card__location">Mohali, Punjab, India</span>
          <a class="base-card__full-link" href="https://www.linkedin.com/jobs/view/123456/?trk=pub">View</a>
        </div>
      </li>
    </ul>
    """
    jobs = scraper.parse_linkedin_search_html(html, default_area="Phase 8B")
    assert len(jobs) == 1
    assert jobs[0].source == "LinkedIn Public"
    assert jobs[0].apply_url == "https://www.linkedin.com/jobs/view/123456/"

    scraper.enrich_job_from_jd(
        jobs[0],
        "Looking for React and Node.js developer (3+ years, Remote). Send CV to hr@acmemohali.in",
        allow_external_org_domains=True,
    )
    assert jobs[0].hr_career_emails == "hr@acmemohali.in"
    assert jobs[0].work_mode == "Remote"
    assert jobs[0].experience_extracted == "3+ years"


def test_email_extractor_filters_and_categorizes() -> None:
    html = """
    <html><body>
      <img src="icon@2x.png" />
      <a href="mailto:Careers@NetSolutions.com?subject=MERN%20Role">Apply</a>
      <p>Send resume to hr@netsolutions.com, or general info@netsolutions.com.</p>
      <p>Ignore noreply@netsolutions.com, example@domain.com, tracker@analytics.io.</p>
    </body></html>
    """
    extracted = extract_emails_from_html(html, "https://www.netsolutions.com/careers/")
    by_email = {item.email: item.category for item in extracted}

    assert by_email["careers@netsolutions.com"] == "HR / Careers"
    assert by_email["hr@netsolutions.com"] == "HR / Careers"
    assert by_email["info@netsolutions.com"] == "General Contact"
    assert "noreply@netsolutions.com" not in by_email
    assert "example@domain.com" not in by_email
    assert "tracker@analytics.io" not in by_email

    ats_extracted = extract_emails_from_text(
        "Apply at talent@zohorecruit.com.",
        "https://www.signitysolutions.com/careers",
    )
    assert len(ats_extracted) == 1
    assert ats_extracted[0].email == "talent@zohorecruit.com"


def test_contact_page_fallback_discovery() -> None:
    settings = ScraperSettings(min_delay_seconds=0.0, max_delay_seconds=0.0)
    cfg = CompanyConfig(
        id="fallback_co",
        name="Fallback Co",
        state="Punjab",
        city="Mohali",
        area="Phase 8B",
        career_url="https://www.fallbacktech.com/careers/",
    )
    scraper = GenericConfigScraper(cfg, settings, asyncio.Semaphore(1))

    async def fake_fetch(url: str | None = None) -> BeautifulSoup:
        return BeautifulSoup(
            '<html><body><a href="mailto:recruitment@fallbacktech.com">Email HR</a></body></html>',
            "lxml",
        )

    scraper.fetch_static_html = fake_fetch  # type: ignore[method-assign]
    career_html = '<html><body><a href="/contact-us">Contact Us</a></body></html>'
    asyncio.run(scraper.discover_contact_page_emails(career_html))

    assert scraper.hr_career_emails == ["recruitment@fallbacktech.com"]


def test_export_master_csv_and_four_excel_sheets(tmp_path: Path) -> None:
    jobs = [
        JobListing(
            company_name="Net Solutions",
            job_title="Senior MERN Developer",
            state="Punjab",
            city="Mohali",
            area="Phase 8B",
            work_mode="Hybrid",
            experience_extracted="3-5 years",
            skills_detected="MERN, React, Node.js",
            hr_career_emails="careers@netsolutions.com",
            jd_summary="Build scalable MERN applications...",
            full_job_description="Build scalable MERN applications with React and Node.js.",
            apply_url="https://www.netsolutions.com/careers/mern",
            source="Company Career Page",
        ),
        # Duplicate should be deduplicated
        JobListing(
            company_name="Net Solutions",
            job_title="Senior MERN Developer",
            state="Punjab",
            city="Mohali",
            area="Phase 8B",
            apply_url="https://www.netsolutions.com/careers/mern",
        ),
    ]

    df = build_dataframe(jobs)
    assert len(df) == 1
    assert list(df.columns) == ALL_JOBS_COLUMNS

    scrape_results = [
        ScrapeResult(
            company_name="Net Solutions",
            success=True,
            state="Punjab",
            city="Mohali",
            area="Phase 8B",
            career_page_url="https://www.netsolutions.com/careers/",
            source="Company Career Page",
            jobs=[jobs[0]],
            hr_career_emails=["careers@netsolutions.com"],
        )
    ]
    csv_path, xlsx_path = export_results(jobs, tmp_path, scrape_results=scrape_results)
    assert csv_path.name == "master_jobs_data.csv" and csv_path.exists()
    assert xlsx_path.name == "master_jobs_data.xlsx" and xlsx_path.exists()

    xl = pd.ExcelFile(xlsx_path)
    assert xl.sheet_names == [
        "All_Jobs",
        "Area_City_Summary",
        "HR_Contact_Directory",
        "JD_Skill_Match",
    ]
    summary_df = xl.parse("Area_City_Summary")
    assert summary_df.loc[0, "total_active_jobs"] == 1
    hr_df = xl.parse("HR_Contact_Directory")
    assert hr_df.loc[0, "hr_career_emails"] == "careers@netsolutions.com"
    skill_df = xl.parse("JD_Skill_Match")
    assert skill_df.loc[0, "skill_match_count"] == 3


def test_web_dashboard_api() -> None:
    from fastapi.testclient import TestClient

    from app import app

    client = TestClient(app)

    home_res = client.get("/")
    assert home_res.status_code == 200
    assert "IT Career &amp; HR Contact Explorer" in home_res.text

    cfg_res = client.get("/api/config")
    assert cfg_res.status_code == 200
    cfg_data = cfg_res.json()
    assert len(cfg_data["locations"]) >= 3
    assert len(cfg_data["companies"]) >= 6

    jobs_res = client.get("/api/jobs")
    assert jobs_res.status_code == 200
    assert "jobs" in jobs_res.json()

    contacts_res = client.get("/api/contacts")
    assert contacts_res.status_code == 200
    assert "contacts" in contacts_res.json()

    multi_any = client.get("/api/jobs?skills=React,Python,AWS&skill_mode=any")
    assert multi_any.status_code == 200
    assert "skills" in multi_any.json()["facets"]

    multi_all = client.get("/api/jobs?skills=React,Python,AWS&skill_mode=all")
    assert multi_all.status_code == 200


def test_cross_platform_deduplication_and_merge() -> None:
    jobs = [
        JobListing(
            company_name="Net Solutions",
            job_title="Full Stack Developer",
            state="Punjab",
            city="Mohali",
            area="Phase 8B",
            skills_detected="React",
            apply_url="https://www.netsolutions.com/careers/fs",
            source="Company Career Page",
        ),
        JobListing(
            company_name="Net Solutions Pvt. Ltd.",
            job_title="Full-Stack Developer",
            state="Punjab",
            city="Mohali",
            area="Phase 8B",
            skills_detected="React, Node.js",
            hr_career_emails="careers@netsolutions.com",
            full_job_description="Build full-stack web apps with React and Node.js in Mohali.",
            jd_summary="Build full-stack web apps...",
            apply_url="https://www.naukri.com/job-listings-123",
            source="Naukri",
        ),
        JobListing(
            company_name="Net Solutions",
            job_title="Full Stack Developer",
            state="Punjab",
            city="Mohali",
            area="Phase 8B",
            skills_detected="MongoDB",
            apply_url="https://in.indeed.com/viewjob?jk=abc",
            source="Indeed",
        ),
    ]

    df = build_dataframe(jobs)
    assert len(df) == 1
    assert df.loc[0, "source"] == "Company Career Page"
    assert df.loc[0, "hr_career_emails"] == "careers@netsolutions.com"
    assert "React" in df.loc[0, "skills_detected"]
    assert "Node.js" in df.loc[0, "skills_detected"]
    assert "MongoDB" in df.loc[0, "skills_detected"]


def test_third_party_job_board_parsers() -> None:
    settings = ScraperSettings()
    sem = asyncio.Semaphore(1)

    indeed = IndeedPublicScraper("Punjab", "Mohali", ["Phase 8B"], "MERN", settings, sem)
    indeed_jobs = indeed.parse_search_html(
        '<div class="job_seen_beacon"><a class="jcs-JobTitle" href="/viewjob?jk=1">MERN Dev</a>'
        '<span class="companyName">Acme Tech</span><div class="companyLocation">Mohali</div></div>'
    )
    assert len(indeed_jobs) == 1
    assert indeed_jobs[0].source == "Indeed"

    naukri = NaukriPublicScraper("Punjab", "Mohali", ["Phase 8B"], "MERN", settings, sem)
    naukri_jobs = naukri.parse_search_html(
        '<div class="srp-jobtuple-wrapper"><a class="title" href="/job-1">React Dev</a>'
        '<a class="comp-name">Beta Tech</a><span class="locWdth">Mohali</span></div>'
    )
    assert len(naukri_jobs) == 1
    assert naukri_jobs[0].source == "Naukri"

    internshala = InternshalaPublicScraper("Punjab", "Mohali", ["Phase 8B"], "MERN", settings, sem)
    intern_jobs = internshala.parse_search_html(
        '<div class="individual_internship"><a class="job-title-href" href="/job/detail/1">Node.js Dev</a>'
        '<p class="company-name">Gamma Labs</p></div>'
    )
    assert len(intern_jobs) == 1
    assert intern_jobs[0].source == "Internshala"
