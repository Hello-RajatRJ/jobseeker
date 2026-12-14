"""Data models for unified location-segmented job listings and scraper configuration."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from typing import Any


@dataclass(slots=True)
class JobListing:
    """Normalized representation of a single job opening across Company & LinkedIn sources."""

    company_name: str
    job_title: str
    state: str = "Punjab"
    city: str = "Mohali"
    area: str = "Not Specified"
    department_or_category: str = "Not Specified"
    work_mode: str = "Onsite"
    experience_extracted: str = "Not Specified"
    skills_detected: str = ""
    hr_career_emails: str = ""
    jd_summary: str = ""
    full_job_description: str = ""
    apply_url: str = ""
    source: str = "Company Career Page"
    location: str = "Mohali"
    matched_keywords: str = ""
    scraped_date: str = field(default_factory=lambda: date.today().isoformat())

    def __post_init__(self) -> None:
        self.company_name = _clean_text(self.company_name)
        self.job_title = _clean_text(self.job_title)
        self.state = _clean_text(self.state) or "Punjab"
        self.city = _clean_text(self.city) or "Mohali"
        self.area = _clean_text(self.area) or "Not Specified"
        self.department_or_category = _clean_text(self.department_or_category) or "Not Specified"
        self.work_mode = _clean_text(self.work_mode) or "Onsite"
        self.experience_extracted = _clean_text(self.experience_extracted) or "Not Specified"
        self.skills_detected = _clean_text(self.skills_detected)
        self.hr_career_emails = _clean_text(self.hr_career_emails)
        self.full_job_description = _clean_text(self.full_job_description)
        self.jd_summary = _clean_text(self.jd_summary)
        self.apply_url = self.apply_url.strip()
        self.source = _clean_text(self.source) or "Company Career Page"
        self.location = _clean_text(self.location) or self.city
        self.matched_keywords = _clean_text(self.matched_keywords)

    def to_dict(self) -> dict[str, str]:
        """Convert the job listing to a flat dictionary matching master_jobs_data schema."""
        return {
            "state": self.state,
            "city": self.city,
            "area": self.area,
            "company_name": self.company_name,
            "job_title": self.job_title,
            "work_mode": self.work_mode,
            "experience_extracted": self.experience_extracted,
            "skills_detected": self.skills_detected,
            "hr_career_emails": self.hr_career_emails,
            "jd_summary": self.jd_summary,
            "full_job_description": self.full_job_description,
            "apply_url": self.apply_url,
            "source": self.source,
            "scraped_date": self.scraped_date,
        }


@dataclass(slots=True)
class ScraperSettings:
    """Global runtime settings loaded from config/companies.json."""

    default_concurrency: int = 3
    min_delay_seconds: float = 2.0
    max_delay_seconds: float = 5.0
    page_timeout_ms: int = 30000
    max_detail_pages_per_source: int = 60
    filter_by_role: bool = True
    target_role_keywords: list[str] = field(
        default_factory=lambda: [
            "mern",
            "mean",
            "fullstack",
            "full stack",
            "full-stack",
            "agentic ai",
            "ai agent",
            "agentic",
            "workflow automation",
            "ai automation",
            "n8n",
            "zapier",
            "make.com",
            "langchain",
            "langgraph",
            "crewai",
            "autogen",
        ]
    )
    target_locations: list[str] = field(
        default_factory=lambda: [
            "mohali",
            "chandigarh",
            "tricity",
            "panchkula",
            "it city",
            "phase 8b",
            "quark city",
            "sector 74",
            "it park",
            "gurugram",
            "gurgaon",
            "cyber city",
            "udyog vihar",
            "sohna road",
            "hybrid",
            "remote",
            "remote-india",
            "work from home",
            "wfh",
            "india",
        ]
    )

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> ScraperSettings:
        """Create ScraperSettings from a JSON dictionary."""
        return cls(
            default_concurrency=int(data.get("default_concurrency", 3)),
            min_delay_seconds=float(data.get("min_delay_seconds", 2.0)),
            max_delay_seconds=float(data.get("max_delay_seconds", 5.0)),
            page_timeout_ms=int(data.get("page_timeout_ms", 30000)),
            max_detail_pages_per_source=int(data.get("max_detail_pages_per_source", 15)),
            filter_by_role=bool(data.get("filter_by_role", True)),
            target_role_keywords=[
                str(kw).strip().lower()
                for kw in data.get("target_role_keywords", cls().target_role_keywords)
                if str(kw).strip()
            ],
            target_locations=[
                str(loc).strip().lower()
                for loc in data.get("target_locations", cls().target_locations)
                if str(loc).strip()
            ],
        )


@dataclass(slots=True)
class CompanyConfig:
    """Configuration for a single company career portal."""

    id: str
    name: str
    state: str = "Punjab"
    city: str = "Mohali"
    area: str = "Phase 8B"
    location_hub: str = "Phase 8B, Mohali"
    career_url: str = ""
    scraper_type: str = "generic"
    engine: str = "playwright"
    enabled: bool = True
    default_location: str = "Mohali"
    wait_for_selector: str | None = None
    scroll: bool = True
    load_more_selector: str | None = None
    next_page_selector: str | None = None
    max_pages: int = 5
    selectors: dict[str, str] = field(default_factory=dict)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> CompanyConfig:
        """Build a CompanyConfig instance from a dictionary entry."""
        return cls(
            id=str(data.get("id") or data["name"].lower().replace(" ", "_")),
            name=str(data["name"]),
            state=str(data.get("state", "Punjab")),
            city=str(data.get("city", "Mohali")),
            area=str(data.get("area", "Phase 8B")),
            location_hub=str(data.get("location_hub", "Mohali")),
            career_url=str(data["career_url"]),
            scraper_type=str(data.get("scraper_type", "generic")),
            engine=str(data.get("engine", "playwright")).lower(),
            enabled=bool(data.get("enabled", True)),
            default_location=str(data.get("default_location", "Mohali")),
            wait_for_selector=data.get("wait_for_selector"),
            scroll=bool(data.get("scroll", True)),
            load_more_selector=data.get("load_more_selector"),
            next_page_selector=data.get("next_page_selector"),
            max_pages=int(data.get("max_pages", 5)),
            selectors={str(k): str(v) for k, v in data.get("selectors", {}).items()},
        )


@dataclass(slots=True)
class ScrapeResult:
    """Outcome summary for a single company or LinkedIn scrape run."""

    company_name: str
    success: bool
    state: str = "Punjab"
    city: str = "Mohali"
    area: str = "Not Specified"
    career_page_url: str = ""
    source: str = "Company Career Page"
    jobs: list[JobListing] = field(default_factory=list)
    hr_career_emails: list[str] = field(default_factory=list)
    general_emails: list[str] = field(default_factory=list)
    last_checked: str = field(default_factory=lambda: date.today().isoformat())
    error: str | None = None
    engine_used: str = "playwright"


def _clean_text(value: str | None) -> str:
    """Collapse internal whitespace and strip leading/trailing spaces."""
    if not value:
        return ""
    return " ".join(value.split()).strip()
