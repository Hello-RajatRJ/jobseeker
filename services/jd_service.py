"""Job Description (JD) ingestion, URL scraping, LLM/deterministic parsing, and caching."""

from __future__ import annotations

import hashlib
import json
import re
import secrets
from datetime import datetime
from pathlib import Path
from typing import Any

import httpx
from bs4 import BeautifulSoup

from db.database import get_conn, init_db
from services.llm_client import call_llm_json
from services.schemas import JDIngestRequest, ParsedJD
from utils.jd_analyzer import clean_jd_html_to_text, detect_skills, extract_experience

SKILLS_CONFIG_PATH = Path(__file__).resolve().parent.parent / "config" / "skills.json"

COMMON_TECH_DICTIONARY: tuple[str, ...] = (
    "Python", "JavaScript", "TypeScript", "Java", "Go", "C++", "C#", "PHP", "Ruby",
    "React", "Next.js", "Angular", "Vue.js", "Node.js", "Express", "FastAPI", "Django", "Flask",
    "MERN", "MEAN", "Full Stack", "MongoDB", "PostgreSQL", "MySQL", "Redis", "GraphQL", "REST API",
    "AWS", "Azure", "GCP", "Docker", "Kubernetes", "CI/CD", "Git", "Linux",
    "Agentic AI", "LangChain", "LangGraph", "CrewAI", "AutoGen", "n8n", "Zapier", "Make.com",
    "Workflow Automation", "OpenAI", "LLM", "RAG", "Playwright", "Selenium", "QA", "Tailwind CSS",
)


def _load_known_skills() -> list[str]:
    skills = list(COMMON_TECH_DICTIONARY)
    if SKILLS_CONFIG_PATH.exists():
        try:
            raw = json.loads(SKILLS_CONFIG_PATH.read_text(encoding="utf-8"))
            for s in raw.get("skills", []):
                if str(s).strip() and str(s).strip().lower() not in {x.lower() for x in skills}:
                    skills.append(str(s).strip())
        except Exception:
            pass
    return skills


async def fetch_jd_from_url(url: str) -> str:
    """Fetch and clean JD text from an external job URL safely."""
    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
            "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
        ),
        "Accept-Language": "en-IN,en-US;q=0.9,en;q=0.8",
    }
    async with httpx.AsyncClient(headers=headers, follow_redirects=True, timeout=20.0) as client:
        resp = await client.get(url)
        resp.raise_for_status()
        soup = BeautifulSoup(resp.text, "lxml")
        for selector in (
            ".show-more-less-html__markup",
            ".description__text",
            "#jobDescriptionText",
            "main",
            "article",
        ):
            node = soup.select_one(selector)
            if node:
                text = clean_jd_html_to_text(str(node))
                if len(text) > 100:
                    return text
        return clean_jd_html_to_text(resp.text)


def _parse_years_float(exp_str: str) -> float:
    nums = [float(n) for n in re.findall(r"\d+(?:\.\d+)?", exp_str or "")]
    if not nums:
        return 0.0
    if len(nums) >= 2:
        return round((nums[0] + nums[1]) / 2.0, 1)
    return nums[0]


def _detect_seniority(text: str, years: float) -> str:
    lowered = text.lower()
    if any(w in lowered for w in ("principal", "staff", "architect", "lead")):
        return "Lead / Principal"
    if any(w in lowered for w in ("senior", "sr.", "sr ")) or years >= 5:
        return "Senior"
    if any(w in lowered for w in ("intern", "fresher", "trainee", "entry")) or (0 < years <= 1.5):
        return "Entry / Junior"
    return "Mid-Level"


def _deterministic_parse_jd(
    raw_text: str,
    role_title: str = "",
    company_name: str = "",
    source_url: str = "",
) -> ParsedJD:
    """Parse structured JD fields deterministically without requiring an external LLM."""
    known_skills = _load_known_skills()
    detected = detect_skills(raw_text, known_skills)

    # Split mandatory vs preferred based on section context if available
    lowered = raw_text.lower()
    pref_idx = -1
    for marker in ("nice to have", "preferred", "good to have", "bonus", "plus:"):
        idx = lowered.find(marker)
        if idx != -1:
            pref_idx = idx
            break

    mandatory: list[str] = []
    preferred: list[str] = []
    if pref_idx != -1:
        mandatory = detect_skills(raw_text[:pref_idx], known_skills)
        pref_only = detect_skills(raw_text[pref_idx:], known_skills)
        preferred = [s for s in pref_only if s.lower() not in {m.lower() for m in mandatory}]
    else:
        mandatory = detected

    exp_str = extract_experience(raw_text)
    req_years = _parse_years_float(exp_str)
    seniority = _detect_seniority(f"{role_title} {raw_text}", req_years)

    # Extract concise responsibility/qualification lines
    sentences = [
        s.strip(" •-\t")
        for s in re.split(r"[\n\r]+|(?<=[.!?])\s+", raw_text)
        if 25 <= len(s.strip()) <= 220
    ]
    responsibilities = [
        s for s in sentences
        if any(v in s.lower() for v in ("build", "design", "develop", "implement", "manage", "collaborate", "optimize", "maintain", "architect", "integrate"))
    ][:6] or sentences[:4]

    qualifications = [
        s for s in sentences
        if any(v in s.lower() for v in ("degree", "b.tech", "bachelor", "experience", "proficient", "strong", "knowledge", "familiarity"))
    ][:4]

    inferred_title = role_title.strip()
    if not inferred_title and sentences:
        inferred_title = sentences[0][:80]

    summary = (
        f"{seniority} {inferred_title or 'Software Engineer'} role requiring "
        f"{', '.join(mandatory[:5]) if mandatory else 'core software engineering skills'}."
    )

    return ParsedJD(
        role_title=inferred_title or "Software Engineer",
        company_name=company_name.strip() or "Target Company",
        seniority_level=seniority,
        required_years=req_years,
        mandatory_skills=mandatory,
        preferred_skills=preferred,
        responsibilities=responsibilities,
        qualifications=qualifications,
        ats_keywords=list(dict.fromkeys(mandatory + preferred)),
        ideal_candidate_summary=summary,
        source_url=source_url,
    )


async def ingest_and_parse_jd(req: JDIngestRequest) -> ParsedJD:
    """Ingest JD from raw text or URL, check cache, and return validated ParsedJD."""
    init_db()
    raw_text = clean_jd_html_to_text(req.raw_text)
    if not raw_text and req.url.strip():
        try:
            raw_text = await fetch_jd_from_url(req.url.strip())
        except Exception as exc:
            raise ValueError(f"Failed to scrape JD from URL '{req.url}': {exc}") from exc

    if not raw_text:
        raise ValueError("Provide either JD text or a valid job URL.")

    cache_input = f"{raw_text.lower()}|{req.url.strip().lower()}|{req.role_title.strip().lower()}"
    cache_key = hashlib.sha256(cache_input.encode("utf-8")).hexdigest()

    with get_conn() as conn:
        cached_row = conn.execute(
            "SELECT id, parsed_json FROM parsed_jds WHERE cache_key = ?",
            (cache_key,),
        ).fetchone()
        if cached_row:
            parsed = ParsedJD(**json.loads(cached_row["parsed_json"]))
            parsed.jd_id = str(cached_row["id"])
            parsed.cached = True
            return parsed

    parsed_jd: ParsedJD | None = None
    llm_prompt = (
        "Extract structured JSON from this Job Description with keys: "
        "role_title, company_name, seniority_level, required_years (float), "
        "mandatory_skills (list[str]), preferred_skills (list[str]), "
        "responsibilities (list[str]), qualifications (list[str]), "
        "ats_keywords (list[str]), ideal_candidate_summary (str).\n\n"
        f"Role Hint: {req.role_title}\nCompany Hint: {req.company_name}\nJD:\n{raw_text[:6000]}"
    )
    llm_data = await call_llm_json(llm_prompt)
    if llm_data:
        try:
            parsed_jd = ParsedJD(**llm_data, source_url=req.url.strip())
        except Exception:
            parsed_jd = None

    if parsed_jd is None:
        parsed_jd = _deterministic_parse_jd(
            raw_text=raw_text,
            role_title=req.role_title,
            company_name=req.company_name,
            source_url=req.url.strip(),
        )

    jd_id = f"jd_{secrets.token_hex(8)}"
    parsed_jd.jd_id = jd_id
    parsed_jd.cached = False
    now = datetime.now().isoformat(timespec="seconds")

    with get_conn() as conn:
        conn.execute(
            """
            INSERT INTO parsed_jds (id, cache_key, source_url, raw_text, parsed_json, created_at)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (jd_id, cache_key, req.url.strip(), raw_text, parsed_jd.model_dump_json(), now),
        )

    return parsed_jd


def get_parsed_jd(jd_id: str) -> ParsedJD | None:
    """Retrieve a cached ParsedJD by ID."""
    init_db()
    with get_conn() as conn:
        row = conn.execute("SELECT id, parsed_json FROM parsed_jds WHERE id = ?", (jd_id,)).fetchone()
        if not row:
            return None
        parsed = ParsedJD(**json.loads(row["parsed_json"]))
        parsed.jd_id = str(row["id"])
        return parsed
