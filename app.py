"""FastAPI web dashboard & API for browsing jobs by State/City/Area and triggering scrapes."""

from __future__ import annotations

import asyncio
import logging
import os
from datetime import datetime
from pathlib import Path
from typing import Any

import pandas as pd
from fastapi import Depends, FastAPI, HTTPException, Query
from fastapi.responses import FileResponse, HTMLResponse
from pydantic import BaseModel

from db.database import get_current_user_id, init_db
from routes.career_suite import router as career_suite_router
from services.company_service import COMPANY_LEVELS, get_rankings_lookup, normalize_company_key

from main import (
    DEFAULT_CONFIG_PATH,
    DEFAULT_LOCATIONS_PATH,
    DEFAULT_OUTPUT_DIR,
    DEFAULT_SKILLS_PATH,
    load_config,
    load_locations,
    load_skills,
    run_pipeline,
    setup_logging,
)

BASE_DIR = Path(__file__).resolve().parent
TEMPLATES_DIR = BASE_DIR / "templates"
IS_VERCEL = bool(os.getenv("VERCEL") or os.getenv("VERCEL_ENV"))
RUNTIME_OUTPUT_DIR = Path("/tmp/output") if IS_VERCEL else DEFAULT_OUTPUT_DIR
CSV_PATH = RUNTIME_OUTPUT_DIR / "master_jobs_data.csv"
XLSX_PATH = RUNTIME_OUTPUT_DIR / "master_jobs_data.xlsx"
LOG_PATH = RUNTIME_OUTPUT_DIR / "scraper.log"

app = FastAPI(title="AI Career & Job Application Suite", version="2.0.0")
init_db()
app.include_router(career_suite_router)

# In-memory scrape state for the background task
_scrape_lock = asyncio.Lock()
_scrape_state: dict[str, Any] = {
    "status": "idle",  # idle | running | completed | error
    "started_at": None,
    "finished_at": None,
    "last_error": None,
    "summary": None,
    "sources_done": 0,
    "sources_total": 0,
    "jobs_found_so_far": 0,
    "latest_source": "",
}


class ScrapeRequest(BaseModel):
    """Payload for triggering a scrape from the web dashboard."""

    state: str | None = None
    city: str | None = None
    area: str | None = None
    skill: str | None = None
    company: str | None = None
    skip_linkedin: bool = False
    all_roles: bool = False
    platforms: list[str] | None = None


def _read_jobs_df() -> pd.DataFrame:
    """Load master_jobs_data.csv safely into a DataFrame."""
    if not CSV_PATH.exists():
        return pd.DataFrame()
    try:
        df = pd.read_csv(CSV_PATH, dtype=str).fillna("")
        return df
    except Exception as exc:
        logging.getLogger("app").warning("Failed to read %s: %s", CSV_PATH, exc)
        return pd.DataFrame()


def _read_contacts() -> list[dict[str, Any]]:
    """Load HR_Contact_Directory from Excel if available, otherwise from companies.json."""
    if XLSX_PATH.exists():
        try:
            df = pd.read_excel(XLSX_PATH, sheet_name="HR_Contact_Directory", dtype=str).fillna("")
            return df.to_dict(orient="records")
        except Exception:
            pass

    _, companies = load_config(DEFAULT_CONFIG_PATH)
    return [
        {
            "state": c.state,
            "city": c.city,
            "area": c.area,
            "company_name": c.name,
            "hr_career_emails": "",
            "career_page_url": c.career_url,
            "open_role_count": 0,
        }
        for c in companies
        if c.enabled
    ]


def _read_log_tail(max_lines: int = 40) -> list[str]:
    """Return the last N lines of output/scraper.log."""
    if not LOG_PATH.exists():
        return []
    try:
        lines = LOG_PATH.read_text(encoding="utf-8", errors="replace").splitlines()
        return lines[-max_lines:]
    except Exception:
        return []


@app.get("/", response_class=HTMLResponse)
async def index() -> HTMLResponse:
    """Serve the interactive Job & HR Contact Explorer page."""
    index_file = TEMPLATES_DIR / "index.html"
    if not index_file.exists():
        raise HTTPException(status_code=404, detail="templates/index.html not found.")
    return HTMLResponse(index_file.read_text(encoding="utf-8"))


@app.get("/api/config")
async def get_config() -> dict[str, Any]:
    """Return configured States/Cities/Areas, Companies, and Skills."""
    locations = load_locations(DEFAULT_LOCATIONS_PATH)
    skills = load_skills(DEFAULT_SKILLS_PATH)
    _, companies = load_config(DEFAULT_CONFIG_PATH)
    return {
        "locations": locations.get("states", []),
        "skills": skills,
        "companies": [
            {
                "id": c.id,
                "name": c.name,
                "state": c.state,
                "city": c.city,
                "area": c.area,
                "career_url": c.career_url,
                "enabled": c.enabled,
            }
            for c in companies
        ],
    }


@app.get("/api/jobs")
async def get_jobs(
    state: str | None = Query(default=None),
    city: str | None = Query(default=None),
    area: str | None = Query(default=None),
    company: str | None = Query(default=None),
    skill: str | None = Query(default=None),
    skills: str | None = Query(default=None),
    skill_mode: str = Query(default="any"),
    work_mode: str | None = Query(default=None),
    source: str | None = Query(default=None),
    company_level: str | None = Query(default=None),
    sort_by: str = Query(default="default"),
    q: str | None = Query(default=None),
    limit: int = Query(default=24, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    user_id: str = Depends(get_current_user_id),
) -> dict[str, Any]:
    """Return filtered job listings, summary stats, and available filter facets."""
    df = _read_jobs_df()
    if df.empty:
        return {
            "jobs": [],
            "total": 0,
            "has_more": False,
            "stats": {
                "total_jobs": 0,
                "total_companies": 0,
                "total_states": 0,
                "total_hr_emails": 0,
            },
            "facets": {
                "states": [],
                "cities": [],
                "areas": [],
                "work_modes": [],
                "sources": [],
                "skills": [],
                "company_levels": list(COMPANY_LEVELS),
            },
            "state_breakdown": [],
        }

    # Build facets & overall stats from unfiltered dataset
    all_hr_emails = {
        e.strip().lower()
        for val in df.get("hr_career_emails", pd.Series(dtype=str))
        for e in str(val).split(",")
        if e.strip()
    }
    all_detected_skills = sorted(
        {
            sk.strip()
            for val in df.get("skills_detected", pd.Series(dtype=str))
            for sk in str(val).split(",")
            if sk.strip()
        }
    )
    facets = {
        "states": sorted({s for s in df["state"] if s}),
        "cities": sorted({c for c in df["city"] if c}),
        "areas": sorted({a for a in df["area"] if a and a != "Not Specified"}),
        "work_modes": sorted({w for w in df["work_mode"] if w}),
        "sources": sorted({s for s in df["source"] if s}),
        "skills": all_detected_skills,
        "company_levels": list(COMPANY_LEVELS),
    }

    # State -> City -> Area breakdown
    breakdown_rows: list[dict[str, Any]] = []
    for (st, ct, ar), grp in df.groupby(["state", "city", "area"], dropna=False):
        emails = sorted(
            {
                e.strip().lower()
                for val in grp["hr_career_emails"]
                for e in str(val).split(",")
                if e.strip()
            }
        )
        breakdown_rows.append(
            {
                "state": st,
                "city": ct,
                "area": ar,
                "job_count": int(len(grp)),
                "companies": sorted({c for c in grp["company_name"] if c}),
                "hr_emails": emails,
            }
        )
    breakdown_rows.sort(key=lambda r: (r["state"], r["city"], -r["job_count"]))

    # Apply query filters
    filtered = df.copy()
    if state:
        filtered = filtered[filtered["state"].str.lower() == state.strip().lower()]
    if city:
        filtered = filtered[filtered["city"].str.lower() == city.strip().lower()]
    if area:
        filtered = filtered[filtered["area"].str.lower() == area.strip().lower()]
    if company:
        filtered = filtered[filtered["company_name"].str.lower().str.contains(company.strip().lower(), regex=False)]
    if work_mode:
        filtered = filtered[filtered["work_mode"].str.lower() == work_mode.strip().lower()]
    if source:
        filtered = filtered[filtered["source"].str.lower() == source.strip().lower()]
    selected_skills = [
        s.strip().lower()
        for s in (skills or skill or "").split(",")
        if s.strip()
    ]
    if selected_skills:
        searchable = (
            filtered["skills_detected"].str.lower()
            + " "
            + filtered["job_title"].str.lower()
            + " "
            + filtered["full_job_description"].str.lower()
        )
        if skill_mode.strip().lower() == "all":
            mask = pd.Series(True, index=filtered.index)
            for sk in selected_skills:
                mask = mask & searchable.str.contains(sk, regex=False)
        else:
            mask = pd.Series(False, index=filtered.index)
            for sk in selected_skills:
                mask = mask | searchable.str.contains(sk, regex=False)
        filtered = filtered[mask]
    if q:
        ql = q.strip().lower()
        mask = (
            filtered["job_title"].str.lower().str.contains(ql, regex=False)
            | filtered["company_name"].str.lower().str.contains(ql, regex=False)
            | filtered["skills_detected"].str.lower().str.contains(ql, regex=False)
            | filtered["jd_summary"].str.lower().str.contains(ql, regex=False)
            | filtered["hr_career_emails"].str.lower().str.contains(ql, regex=False)
            | filtered["area"].str.lower().str.contains(ql, regex=False)
        )
        filtered = filtered[mask]

    rankings_map = get_rankings_lookup(user_id)
    records = filtered.to_dict(orient="records")
    for rec in records:
        key = normalize_company_key(str(rec.get("company_name", "")))
        rank_info = rankings_map.get(key)
        rec["company_rank"] = int(rank_info["rank_order"]) if rank_info else None
        rec["company_level"] = str(rank_info["company_level"]) if rank_info else "Unranked"

    if company_level:
        cl = company_level.strip().lower()
        records = [r for r in records if str(r.get("company_level", "")).lower() == cl]

    if sort_by == "rank":
        records.sort(key=lambda r: (r["company_rank"] if r["company_rank"] is not None else 99999, str(r.get("company_name", ""))))

    total_count = int(len(records))
    paged_records = records[offset : offset + limit]

    return {
        "jobs": paged_records,
        "total": total_count,
        "has_more": (offset + len(paged_records)) < total_count,
        "stats": {
            "total_jobs": int(len(df)),
            "total_companies": int(df["company_name"].nunique()),
            "total_states": int(df["state"].nunique()),
            "total_hr_emails": len(all_hr_emails),
        },
        "facets": facets,
        "state_breakdown": breakdown_rows,
    }


@app.get("/api/contacts")
async def get_contacts(state: str | None = Query(default=None)) -> dict[str, Any]:
    """Return deduplicated HR & career contact directory."""
    contacts = _read_contacts()
    if state:
        st = state.strip().lower()
        contacts = [c for c in contacts if str(c.get("state", "")).lower() == st]
    return {"contacts": contacts, "total": len(contacts)}


def _execute_pipeline_sync(req: ScrapeRequest) -> list[Any]:
    """Run the async scraper pipeline in a dedicated ProactorEventLoop thread on Windows."""
    import sys

    if sys.platform == "win32":
        asyncio.set_event_loop_policy(asyncio.WindowsProactorEventLoopPolicy())

    return asyncio.run(
        run_pipeline(
            config_path=DEFAULT_CONFIG_PATH,
            locations_path=DEFAULT_LOCATIONS_PATH,
            skills_path=DEFAULT_SKILLS_PATH,
            output_dir=RUNTIME_OUTPUT_DIR,
            company_filter=req.company or None,
            state_filter=req.state or None,
            city_filter=req.city or None,
            area_filter=req.area or None,
            skill_filter=req.skill or None,
            concurrency=5,
            headless=True,
            all_roles=req.all_roles,
            skip_linkedin=req.skip_linkedin,
            platforms=req.platforms,
            on_progress=lambda prog: _scrape_state.update(prog),
        )
    )


async def _run_scrape_task(req: ScrapeRequest) -> None:
    """Background coroutine executing the scraper pipeline."""
    setup_logging(RUNTIME_OUTPUT_DIR, verbose=False)
    try:
        results = await asyncio.to_thread(_execute_pipeline_sync, req)
        succeeded = sum(1 for r in results if r.success)
        failed = sum(1 for r in results if not r.success)
        total_jobs = sum(len(r.jobs) for r in results if r.success)
        _scrape_state["status"] = "completed"
        _scrape_state["summary"] = {
            "sources_succeeded": succeeded,
            "sources_failed": failed,
            "jobs_found": total_jobs,
        }
    except Exception as exc:
        _scrape_state["status"] = "error"
        _scrape_state["last_error"] = str(exc)
    finally:
        _scrape_state["finished_at"] = datetime.now().isoformat(timespec="seconds")


@app.post("/api/scrape")
async def trigger_scrape(req: ScrapeRequest) -> dict[str, Any]:
    """Start a background scrape for the selected State / City / Area / Company."""
    async with _scrape_lock:
        if _scrape_state["status"] == "running":
            raise HTTPException(status_code=409, detail="A scrape job is already running.")
        _scrape_state["status"] = "running"
        _scrape_state["started_at"] = datetime.now().isoformat(timespec="seconds")
        _scrape_state["finished_at"] = None
        _scrape_state["last_error"] = None
        _scrape_state["summary"] = None
        _scrape_state["sources_done"] = 0
        _scrape_state["sources_total"] = 0
        _scrape_state["jobs_found_so_far"] = 0
        _scrape_state["latest_source"] = ""
        if IS_VERCEL:
            await _run_scrape_task(req)
        else:
            asyncio.create_task(_run_scrape_task(req))

    return {"message": "Scrape completed." if IS_VERCEL else "Scrape started.", "status": _scrape_state["status"]}


@app.get("/api/scrape/status")
async def get_scrape_status() -> dict[str, Any]:
    """Return current scrape job status, elapsed seconds, and current phase."""
    elapsed_seconds = 0
    if _scrape_state.get("started_at"):
        try:
            start_dt = datetime.fromisoformat(_scrape_state["started_at"])
            end_dt = (
                datetime.fromisoformat(_scrape_state["finished_at"])
                if _scrape_state.get("finished_at")
                else datetime.now()
            )
            elapsed_seconds = max(0, int((end_dt - start_dt).total_seconds()))
        except Exception:
            elapsed_seconds = 0

    phase = "Discovering live openings..."
    tail = _read_log_tail(10)
    joined_tail = " ".join(tail).lower()
    if "export" in joined_tail or "cleaned" in joined_tail:
        phase = "Finalizing & deduplicating job listings..."
    elif "fetching static html" in joined_tail or "jobs/" in joined_tail:
        phase = "Extracting full JDs, skills & HR contacts..."
    elif "navigating" in joined_tail:
        phase = "Connecting to career portals & job boards..."

    return {
        **_scrape_state,
        "elapsed_seconds": elapsed_seconds,
        "phase": phase,
        "log_tail": tail,
    }


@app.get("/api/download/csv")
async def download_csv() -> FileResponse:
    """Download master_jobs_data.csv."""
    if not CSV_PATH.exists():
        raise HTTPException(status_code=404, detail="master_jobs_data.csv not generated yet.")
    return FileResponse(CSV_PATH, media_type="text/csv", filename="master_jobs_data.csv")


@app.get("/api/download/xlsx")
async def download_xlsx() -> FileResponse:
    """Download master_jobs_data.xlsx."""
    if not XLSX_PATH.exists():
        raise HTTPException(status_code=404, detail="master_jobs_data.xlsx not generated yet.")
    return FileResponse(
        XLSX_PATH,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        filename="master_jobs_data.xlsx",
    )
