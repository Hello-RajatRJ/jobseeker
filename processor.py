"""Unified data cleaning, deduplication, and 4-sheet Excel/CSV export pipeline."""

from __future__ import annotations

import logging
import re
from collections import Counter
from datetime import date
from pathlib import Path

import pandas as pd
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from scrapers.models import JobListing, ScrapeResult

logger = logging.getLogger("processor")

ALL_JOBS_COLUMNS: list[str] = [
    "state",
    "city",
    "area",
    "company_name",
    "job_title",
    "work_mode",
    "experience_extracted",
    "skills_detected",
    "hr_career_emails",
    "jd_summary",
    "full_job_description",
    "apply_url",
    "source",
    "scraped_date",
]

AREA_CITY_SUMMARY_COLUMNS: list[str] = [
    "state",
    "city",
    "area",
    "total_active_jobs",
    "top_hiring_companies",
    "unique_hr_emails",
]

HR_CONTACT_DIRECTORY_COLUMNS: list[str] = [
    "state",
    "city",
    "area",
    "company_name",
    "hr_career_emails",
    "career_page_url",
    "open_role_count",
]


SOURCE_PRIORITY: dict[str, int] = {
    "company career page": 1,
    "linkedin public": 2,
    "cutshort": 3,
    "naukri": 4,
    "indeed": 5,
    "internshala": 6,
    "foundit": 7,
}


def _normalize_company_key(name: str) -> str:
    """Normalize company names across platforms (strip Pvt Ltd, Inc, punctuation)."""
    cleaned = re.sub(
        r"\b(pvt|ltd|private|limited|inc|llc|llp|india|corp|corporation)\b",
        "",
        name.lower(),
    )
    return re.sub(r"[^a-z0-9]+", "", cleaned)


def _normalize_title_key(title: str) -> str:
    """Normalize job titles across platforms for cross-site deduplication."""
    lowered = title.lower()
    lowered = re.sub(r"\bfull[\s-]+stack\b", "fullstack", lowered)
    lowered = re.sub(r"\bsr\.?\b", "senior", lowered)
    lowered = re.sub(r"\bjr\.?\b", "junior", lowered)
    return re.sub(r"[^a-z0-9]+", "", lowered)


def _merge_comma_fields(series: pd.Series) -> str:
    """Merge comma-separated values across duplicate rows without duplicates."""
    items: list[str] = []
    seen: set[str] = set()
    for val in series:
        for part in str(val).split(","):
            clean = part.strip()
            if clean and clean.lower() not in seen:
                seen.add(clean.lower())
                items.append(clean)
    return ", ".join(items)


def build_dataframe(jobs: list[JobListing]) -> pd.DataFrame:
    """Convert JobListing records into a cleaned, cross-platform deduplicated DataFrame."""
    if not jobs:
        return pd.DataFrame(columns=ALL_JOBS_COLUMNS)

    df = pd.DataFrame([job.to_dict() for job in jobs], columns=ALL_JOBS_COLUMNS)

    for col in ALL_JOBS_COLUMNS:
        df[col] = df[col].fillna("").astype(str).str.replace(r"\s+", " ", regex=True).str.strip()

    df = df[df["job_title"] != ""].copy()

    df["state"] = df["state"].replace("", "Punjab")
    df["city"] = df["city"].replace("", "Mohali")
    df["area"] = df["area"].replace("", "Not Specified")
    df["work_mode"] = df["work_mode"].replace("", "Onsite")
    df["experience_extracted"] = df["experience_extracted"].replace("", "Not Specified")
    df["source"] = df["source"].replace("", "Company Career Page")
    df["scraped_date"] = df["scraped_date"].replace("", date.today().isoformat())

    before_count = len(df)

    # Sort by source priority so direct Company Career Page wins over 3rd-party boards
    df["_src_rank"] = df["source"].str.lower().map(SOURCE_PRIORITY).fillna(99)
    df["_jd_len"] = df["full_job_description"].str.len()
    df = df.sort_values(by=["_src_rank", "_jd_len"], ascending=[True, False], kind="stable")

    # 1. Exact URL deduplication
    df["_dedup_url"] = df["apply_url"].str.lower().str.rstrip("/")
    has_url = df["_dedup_url"] != ""
    df_with_url = df[has_url].drop_duplicates(subset=["_dedup_url"], keep="first")
    df_no_url = df[~has_url]
    df = pd.concat([df_with_url, df_no_url], ignore_index=True)

    # 2. Cross-platform (normalized company + normalized title) deduplication with metadata merge
    df["_norm_comp"] = df["company_name"].apply(_normalize_company_key)
    df["_norm_title"] = df["job_title"].apply(_normalize_title_key)

    merged_rows: list[dict[str, str]] = []
    for _, grp in df.groupby(["_norm_comp", "_norm_title"], sort=False):
        best = grp.iloc[0].to_dict()
        if len(grp) > 1:
            best["skills_detected"] = _merge_comma_fields(grp["skills_detected"])
            best["hr_career_emails"] = _merge_comma_fields(grp["hr_career_emails"])
            # Keep the richest JD if a secondary source had a longer description
            longest_idx = grp["_jd_len"].idxmax()
            if grp.loc[longest_idx, "_jd_len"] > len(best["full_job_description"]):
                best["full_job_description"] = grp.loc[longest_idx, "full_job_description"]
                best["jd_summary"] = grp.loc[longest_idx, "jd_summary"]
            if best["area"] == "Not Specified":
                specific_areas = [a for a in grp["area"] if a and a != "Not Specified"]
                if specific_areas:
                    best["area"] = specific_areas[0]
        merged_rows.append({col: str(best[col]) for col in ALL_JOBS_COLUMNS})

    df = pd.DataFrame(merged_rows, columns=ALL_JOBS_COLUMNS)
    df = df.sort_values(
        by=["state", "city", "area", "company_name", "job_title"],
        kind="stable",
    ).reset_index(drop=True)

    logger.info(
        "Cross-platform deduplication: %d raw listings -> %d unique listings.",
        before_count,
        len(df),
    )
    return df


def build_area_city_summary(df: pd.DataFrame) -> pd.DataFrame:
    """Group active jobs, top hiring companies, and unique HR emails by State -> City -> Area."""
    if df.empty:
        return pd.DataFrame(columns=AREA_CITY_SUMMARY_COLUMNS)

    rows: list[dict[str, object]] = []
    for (state, city, area), group in df.groupby(["state", "city", "area"], dropna=False):
        company_counts = Counter(c for c in group["company_name"] if c)
        top_companies = ", ".join(f"{name} ({cnt})" for name, cnt in company_counts.most_common(5))

        unique_emails = list(
            dict.fromkeys(
                email.strip().lower()
                for val in group["hr_career_emails"]
                for email in str(val).split(",")
                if email.strip()
            )
        )
        rows.append(
            {
                "state": state,
                "city": city,
                "area": area,
                "total_active_jobs": len(group),
                "top_hiring_companies": top_companies,
                "unique_hr_emails": ", ".join(unique_emails),
            }
        )

    summary_df = pd.DataFrame(rows, columns=AREA_CITY_SUMMARY_COLUMNS)
    return summary_df.sort_values(
        by=["state", "city", "total_active_jobs"],
        ascending=[True, True, False],
        kind="stable",
    ).reset_index(drop=True)


def build_hr_contact_directory(
    scrape_results: list[ScrapeResult] | None,
    jobs_df: pd.DataFrame,
) -> pd.DataFrame:
    """Build a deduplicated company HR contact directory."""
    dedup: dict[str, dict[str, object]] = {}

    if not jobs_df.empty:
        for company_name, group in jobs_df.groupby("company_name"):
            key = str(company_name).strip().lower()
            emails = list(
                dict.fromkeys(
                    e.strip().lower()
                    for v in group["hr_career_emails"]
                    for e in str(v).split(",")
                    if e.strip()
                )
            )
            first = group.iloc[0]
            dedup[key] = {
                "state": first["state"],
                "city": first["city"],
                "area": first["area"],
                "company_name": company_name,
                "hr_list": emails,
                "career_page_url": "",
                "open_role_count": int(len(group)),
            }

    if scrape_results:
        for res in scrape_results:
            if res.source == "LinkedIn Public":
                continue
            key = res.company_name.strip().lower()
            hr_list = list(dict.fromkeys(e.strip().lower() for e in res.hr_career_emails if e.strip()))
            if key not in dedup:
                dedup[key] = {
                    "state": res.state,
                    "city": res.city,
                    "area": res.area,
                    "company_name": res.company_name,
                    "hr_list": hr_list,
                    "career_page_url": res.career_page_url,
                    "open_role_count": 0,
                }
            else:
                dedup[key]["hr_list"] = list(dict.fromkeys(dedup[key]["hr_list"] + hr_list))  # type: ignore[operator]
                if res.career_page_url:
                    dedup[key]["career_page_url"] = res.career_page_url

    if not dedup:
        return pd.DataFrame(columns=HR_CONTACT_DIRECTORY_COLUMNS)

    rows = [
        {
            "state": item["state"],
            "city": item["city"],
            "area": item["area"],
            "company_name": item["company_name"],
            "hr_career_emails": ", ".join(item["hr_list"]),  # type: ignore[arg-type]
            "career_page_url": item["career_page_url"],
            "open_role_count": item["open_role_count"],
        }
        for item in dedup.values()
    ]
    directory_df = pd.DataFrame(rows, columns=HR_CONTACT_DIRECTORY_COLUMNS)
    return directory_df.sort_values(
        by=["state", "city", "area", "company_name"],
        kind="stable",
    ).reset_index(drop=True)


def build_jd_skill_match(df: pd.DataFrame) -> pd.DataFrame:
    """Filter jobs that matched target skills and sort by match count descending."""
    if df.empty:
        empty_df = df.copy()
        empty_df["skill_match_count"] = pd.Series(dtype="int64")
        return empty_df

    matched_df = df[df["skills_detected"].str.strip() != ""].copy()
    if matched_df.empty:
        matched_df["skill_match_count"] = pd.Series(dtype="int64")
        return matched_df

    matched_df["skill_match_count"] = matched_df["skills_detected"].apply(
        lambda val: len([s for s in str(val).split(",") if s.strip()])
    )
    matched_df = matched_df.sort_values(
        by=["skill_match_count", "state", "city", "company_name"],
        ascending=[False, True, True, True],
        kind="stable",
    ).reset_index(drop=True)
    return matched_df


def export_results(
    jobs: list[JobListing],
    output_dir: Path,
    filename_prefix: str = "master_jobs_data",
    scrape_results: list[ScrapeResult] | None = None,
) -> tuple[Path, Path]:
    """Export unified dataset to master_jobs_data.csv and 4-sheet master_jobs_data.xlsx."""
    output_dir.mkdir(parents=True, exist_ok=True)
    all_jobs_df = build_dataframe(jobs)
    area_summary_df = build_area_city_summary(all_jobs_df)
    hr_directory_df = build_hr_contact_directory(scrape_results, all_jobs_df)
    skill_match_df = build_jd_skill_match(all_jobs_df)

    csv_path = output_dir / f"{filename_prefix}.csv"
    xlsx_path = output_dir / f"{filename_prefix}.xlsx"

    all_jobs_df.to_csv(csv_path, index=False, encoding="utf-8-sig")
    _write_multi_sheet_excel(
        all_jobs_df=all_jobs_df,
        area_summary_df=area_summary_df,
        hr_directory_df=hr_directory_df,
        skill_match_df=skill_match_df,
        xlsx_path=xlsx_path,
    )

    logger.info("Exported %d jobs to CSV: %s", len(all_jobs_df), csv_path)
    logger.info("Exported 4-sheet Excel workbook: %s", xlsx_path)
    return csv_path, xlsx_path


def _write_multi_sheet_excel(
    all_jobs_df: pd.DataFrame,
    area_summary_df: pd.DataFrame,
    hr_directory_df: pd.DataFrame,
    skill_match_df: pd.DataFrame,
    xlsx_path: Path,
) -> None:
    """Write the 4 organized sheets to Excel with header styling and auto-fitted columns."""
    sheets: list[tuple[str, pd.DataFrame]] = [
        ("All_Jobs", all_jobs_df),
        ("Area_City_Summary", area_summary_df),
        ("HR_Contact_Directory", hr_directory_df),
        ("JD_Skill_Match", skill_match_df),
    ]

    with pd.ExcelWriter(xlsx_path, engine="openpyxl") as writer:
        for sheet_name, sheet_df in sheets:
            sheet_df.to_excel(writer, sheet_name=sheet_name, index=False)

        header_fill = PatternFill(start_color="1F4E78", end_color="1F4E78", fill_type="solid")
        header_font = Font(color="FFFFFF", bold=True)

        for sheet_name, _ in sheets:
            ws = writer.sheets[sheet_name]
            ws.freeze_panes = "A2"
            ws.auto_filter.ref = ws.dimensions

            for col_idx, column_cells in enumerate(ws.columns, start=1):
                header_cell = column_cells[0]
                header_cell.fill = header_fill
                header_cell.font = header_font
                header_cell.alignment = Alignment(horizontal="left", vertical="center")

                max_len = max((len(str(cell.value or "")) for cell in column_cells), default=12)
                ws.column_dimensions[get_column_letter(col_idx)].width = min(max(max_len + 4, 14), 55)
