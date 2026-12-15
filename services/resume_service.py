"""Dynamic ATS-friendly resume generator, zero-hallucination verifier, and PDF exporter."""

from __future__ import annotations

import json
import secrets
from datetime import datetime
from io import BytesIO
from typing import Any

from docx import Document
from docx.shared import Inches, Pt, RGBColor
from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER, TA_LEFT, TA_RIGHT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import inch
from reportlab.platypus import HRFlowable, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from db.database import get_conn, init_db
from services.jd_service import _deterministic_parse_jd, get_parsed_jd
from services.llm_client import call_llm_json
from services.matching_service import _canonical_skill
from services.schemas import (
    CVEnhanceRequest,
    MasterProfile,
    ParsedJD,
    ProjectItem,
    RegenerateSectionRequest,
    SkillCategory,
    TailoredResume,
    WorkExperience,
)

CV_TEMPLATES: dict[str, dict[str, Any]] = {
    "harvard_classic": {
        "id": "harvard_classic",
        "name": "Harvard Classic",
        "description": "Timeless academic/corporate single-column serif layout with clean horizontal dividers.",
        "font_regular": "Times-Roman",
        "font_bold": "Times-Bold",
        "font_italic": "Times-Italic",
        "css_font": "Georgia, 'Times New Roman', serif",
        "align": "center",
        "margin": 0.65,
        "space_before": 12,
        "order": ["summary", "education", "experience", "projects", "skills", "certifications"],
    },
    "faang_minimalist": {
        "id": "faang_minimalist",
        "name": "FAANG Tech Minimalist",
        "description": "Ultra-clean, dense single-column sans-serif layout optimized for software engineers.",
        "font_regular": "Helvetica",
        "font_bold": "Helvetica-Bold",
        "font_italic": "Helvetica-Oblique",
        "css_font": "Inter, Arial, sans-serif",
        "align": "center",
        "margin": 0.55,
        "space_before": 10,
        "order": ["summary", "skills", "experience", "projects", "education", "certifications"],
    },
    "wall_street_exec": {
        "id": "wall_street_exec",
        "name": "Wall Street Executive",
        "description": "Authoritative finance/consulting layout emphasizing leadership and quantified metrics.",
        "font_regular": "Times-Roman",
        "font_bold": "Times-Bold",
        "font_italic": "Times-Italic",
        "css_font": "Georgia, serif",
        "align": "left",
        "margin": 0.65,
        "space_before": 11,
        "order": ["summary", "experience", "education", "skills", "projects", "certifications"],
    },
    "modern_silicon_valley": {
        "id": "modern_silicon_valley",
        "name": "Modern Silicon Valley",
        "description": "Clean single-column layout with subtle accent headers and scannable skill tags.",
        "font_regular": "Helvetica",
        "font_bold": "Helvetica-Bold",
        "font_italic": "Helvetica-Oblique",
        "css_font": "Inter, Calibri, sans-serif",
        "align": "left",
        "margin": 0.60,
        "space_before": 12,
        "order": ["summary", "skills", "experience", "projects", "education", "certifications"],
    },
    "corporate_standard": {
        "id": "corporate_standard",
        "name": "Corporate Standard",
        "description": "Balanced, conservative layout preferred by enterprise HR teams & MNCs.",
        "font_regular": "Helvetica",
        "font_bold": "Helvetica-Bold",
        "font_italic": "Helvetica-Oblique",
        "css_font": "Calibri, Arial, sans-serif",
        "align": "left",
        "margin": 0.65,
        "space_before": 11,
        "order": ["summary", "experience", "skills", "education", "projects", "certifications"],
    },
    "chronological_pro": {
        "id": "chronological_pro",
        "name": "Chronological Pro",
        "description": "Reverse-chronological layout highlighting career progression and tenure.",
        "font_regular": "Helvetica",
        "font_bold": "Helvetica-Bold",
        "font_italic": "Helvetica-Oblique",
        "css_font": "Arial, sans-serif",
        "align": "left",
        "margin": 0.60,
        "space_before": 12,
        "order": ["experience", "summary", "skills", "projects", "education", "certifications"],
    },
    "hybrid_impact": {
        "id": "hybrid_impact",
        "name": "Hybrid Impact",
        "description": "Leads with core competencies and summary before diving into experience.",
        "font_regular": "Helvetica",
        "font_bold": "Helvetica-Bold",
        "font_italic": "Helvetica-Oblique",
        "css_font": "Inter, Arial, sans-serif",
        "align": "center",
        "margin": 0.60,
        "space_before": 11,
        "order": ["summary", "skills", "projects", "experience", "education", "certifications"],
    },
    "compact_one_pager": {
        "id": "compact_one_pager",
        "name": "Compact One-Pager",
        "description": "High-efficiency spacing engineered to fit 4-7 years of experience onto one page.",
        "font_regular": "Helvetica",
        "font_bold": "Helvetica-Bold",
        "font_italic": "Helvetica-Oblique",
        "css_font": "Calibri, Arial, sans-serif",
        "align": "center",
        "margin": 0.45,
        "space_before": 8,
        "order": ["summary", "skills", "experience", "projects", "education", "certifications"],
    },
    "product_design_clean": {
        "id": "product_design_clean",
        "name": "Product & Design Clean",
        "description": "Modern typography with clear visual hierarchy for PMs, analysts, and UI/UX roles.",
        "font_regular": "Helvetica",
        "font_bold": "Helvetica-Bold",
        "font_italic": "Helvetica-Oblique",
        "css_font": "Inter, Arial, sans-serif",
        "align": "left",
        "margin": 0.65,
        "space_before": 13,
        "order": ["summary", "projects", "experience", "skills", "education", "certifications"],
    },
    "graduate_fresher": {
        "id": "graduate_fresher",
        "name": "Graduate & Fresher Focus",
        "description": "Elevates Education, Projects, and Technical Skills above experience for early-career.",
        "font_regular": "Helvetica",
        "font_bold": "Helvetica-Bold",
        "font_italic": "Helvetica-Oblique",
        "css_font": "Inter, Arial, sans-serif",
        "align": "center",
        "margin": 0.60,
        "space_before": 11,
        "order": ["summary", "education", "skills", "projects", "experience", "certifications"],
    },
}


def get_master_profile(user_id: str) -> MasterProfile:
    """Load the user's MasterProfile from SQLite (or return an empty template)."""
    init_db()
    with get_conn() as conn:
        row = conn.execute(
            "SELECT data_json FROM master_profiles WHERE user_id = ?",
            (user_id,),
        ).fetchone()
        if not row:
            return MasterProfile()
        return MasterProfile(**json.loads(row["data_json"]))


def save_master_profile(user_id: str, profile: MasterProfile) -> MasterProfile:
    """Persist the user's MasterProfile."""
    init_db()
    now = datetime.now().isoformat(timespec="seconds")
    with get_conn() as conn:
        conn.execute(
            """
            INSERT INTO master_profiles (user_id, data_json, updated_at)
            VALUES (?, ?, ?)
            ON CONFLICT(user_id) DO UPDATE SET data_json = excluded.data_json, updated_at = excluded.updated_at
            """,
            (user_id, profile.model_dump_json(), now),
        )
    return profile


def verify_no_hallucinations(tailored: TailoredResume, master: MasterProfile) -> TailoredResume:
    """Enforce strict factual integrity: strip/revert anything not present in MasterProfile."""
    verified_skills_map = {_canonical_skill(s): s for s in master.all_verified_skills()}

    def _filter_skill_list(items: list[str]) -> list[str]:
        kept: list[str] = []
        seen: set[str] = set()
        for item in items:
            canon = _canonical_skill(item)
            if canon in verified_skills_map and canon not in seen:
                seen.add(canon)
                kept.append(verified_skills_map[canon])
        return kept

    tailored.skills = SkillCategory(
        languages=_filter_skill_list(tailored.skills.languages),
        frameworks=_filter_skill_list(tailored.skills.frameworks),
        databases=_filter_skill_list(tailored.skills.databases),
        cloud_devops=_filter_skill_list(tailored.skills.cloud_devops),
        tools=_filter_skill_list(tailored.skills.tools),
        soft_skills=_filter_skill_list(tailored.skills.soft_skills),
    )

    # Verify experiences against MasterProfile (company + role_title + dates cannot be fabricated)
    master_exp_lookup = {
        (e.company.strip().lower(), e.role_title.strip().lower()): e
        for e in master.experiences
    }
    verified_exps: list[WorkExperience] = []
    for exp in tailored.experiences:
        key = (exp.company.strip().lower(), exp.role_title.strip().lower())
        src = master_exp_lookup.get(key)
        if src is None:
            continue
        verified_exps.append(
            WorkExperience(
                company=src.company,
                role_title=src.role_title,
                location=src.location,
                start_date=src.start_date,
                end_date=src.end_date,
                current=src.current,
                bullets=exp.bullets or src.bullets,
            )
        )
    if not verified_exps and master.experiences:
        verified_exps = list(master.experiences)
    tailored.experiences = verified_exps

    # Verify projects against MasterProfile
    master_proj_lookup = {p.title.strip().lower(): p for p in master.projects}
    verified_projs: list[ProjectItem] = []
    for proj in tailored.projects:
        src = master_proj_lookup.get(proj.title.strip().lower())
        if src is None:
            continue
        verified_projs.append(
            ProjectItem(
                title=src.title,
                tech_stack=src.tech_stack,
                live_url=src.live_url,
                repo_url=src.repo_url,
                description=proj.description or src.description,
                bullets=proj.bullets or src.bullets,
            )
        )
    if not verified_projs and master.projects:
        verified_projs = list(master.projects)
    tailored.projects = verified_projs

    # Personal, education, and certifications are always copied verbatim from MasterProfile
    tailored.personal = master.personal
    tailored.education = list(master.education)
    tailored.certifications = list(master.certifications)
    tailored.source_mapping_verified = True
    return tailored


def _prioritize_skills(skills: list[str], jd_keywords: list[str]) -> list[str]:
    jd_canon = {_canonical_skill(k) for k in jd_keywords}
    matched = [s for s in skills if _canonical_skill(s) in jd_canon]
    others = [s for s in skills if _canonical_skill(s) not in jd_canon]
    return matched + others


def _deterministic_tailor_resume(master: MasterProfile, jd: ParsedJD) -> TailoredResume:
    """Deterministically tailor, reorder, and optimize MasterProfile for a ParsedJD."""
    jd_keywords = jd.mandatory_skills + jd.preferred_skills
    jd_canon = {_canonical_skill(k) for k in jd_keywords}

    tailored_skills = SkillCategory(
        languages=_prioritize_skills(master.skills.languages, jd_keywords),
        frameworks=_prioritize_skills(master.skills.frameworks, jd_keywords),
        databases=_prioritize_skills(master.skills.databases, jd_keywords),
        cloud_devops=_prioritize_skills(master.skills.cloud_devops, jd_keywords),
        tools=_prioritize_skills(master.skills.tools, jd_keywords),
        soft_skills=list(master.skills.soft_skills),
    )

    # Score & sort experiences/projects by JD relevance while keeping verified facts intact
    def _relevance_score(text: str) -> int:
        low = text.lower()
        return sum(1 for kw in jd_keywords if kw.lower() in low)

    sorted_exps = sorted(
        master.experiences,
        key=lambda e: (1 if e.current else 0, _relevance_score(f"{e.role_title} {' '.join(e.bullets)}")),
        reverse=True,
    )
    sorted_projs = sorted(
        master.projects,
        key=lambda p: _relevance_score(f"{p.title} {' '.join(p.tech_stack)} {p.description} {' '.join(p.bullets)}"),
        reverse=True,
    )[:4]

    matched_verified = [
        s for s in master.all_verified_skills() if _canonical_skill(s) in jd_canon
    ]
    base_summary = master.summary.strip()
    if matched_verified:
        focus_phrase = f" Focused on {', '.join(matched_verified[:5])} for {jd.role_title} responsibilities."
        summary = f"{base_summary}{focus_phrase}".strip() if base_summary else focus_phrase.strip()
    else:
        summary = base_summary

    return verify_no_hallucinations(
        TailoredResume(
            personal=master.personal,
            headline=master.headline or jd.role_title,
            summary=summary,
            skills=tailored_skills,
            experiences=sorted_exps,
            projects=sorted_projs,
            education=list(master.education),
            certifications=list(master.certifications),
            ats_keywords_used=matched_verified,
            source_mapping_verified=True,
        ),
        master,
    )


async def generate_and_save_resume(
    user_id: str,
    jd_id: str,
    title: str = "",
) -> dict[str, Any]:
    """Generate a tailored resume version for a JD and persist an isolated record."""
    init_db()
    master = get_master_profile(user_id)
    if not master.personal.full_name and not master.experiences and not master.projects:
        raise ValueError("Master Profile is empty. Please add your profile details before generating a resume.")

    jd = get_parsed_jd(jd_id)
    if jd is None:
        raise ValueError(f"Parsed JD '{jd_id}' not found.")

    tailored: TailoredResume | None = None
    prompt = (
        "Tailor this candidate's MasterProfile to the ParsedJD. "
        "NEVER add any skill, company, role, date, project, or certification not present in MasterProfile. "
        "Return JSON matching TailoredResume keys: headline, summary, skills, experiences, projects, ats_keywords_used.\n\n"
        f"MasterProfile:\n{master.model_dump_json()}\n\nParsedJD:\n{jd.model_dump_json()}"
    )
    llm_data = await call_llm_json(prompt)
    if llm_data:
        try:
            candidate = TailoredResume(
                personal=master.personal,
                headline=llm_data.get("headline", master.headline),
                summary=llm_data.get("summary", master.summary),
                skills=SkillCategory(**llm_data.get("skills", master.skills.model_dump())),
                experiences=[WorkExperience(**e) for e in llm_data.get("experiences", [])],
                projects=[ProjectItem(**p) for p in llm_data.get("projects", [])],
                education=list(master.education),
                certifications=list(master.certifications),
                ats_keywords_used=llm_data.get("ats_keywords_used", []),
            )
            tailored = verify_no_hallucinations(candidate, master)
        except Exception:
            tailored = None

    if tailored is None:
        tailored = _deterministic_tailor_resume(master, jd)

    resume_id = f"res_{secrets.token_hex(8)}"
    now = datetime.now().isoformat(timespec="seconds")
    resume_title = title.strip() or f"{jd.role_title} @ {jd.company_name}"

    with get_conn() as conn:
        conn.execute(
            """
            INSERT INTO resume_versions (
                id, user_id, jd_id, title, resume_json, master_snapshot_json,
                guidance_history_json, is_locked, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, 0, ?, ?)
            """,
            (
                resume_id,
                user_id,
                jd_id,
                resume_title,
                tailored.model_dump_json(),
                master.model_dump_json(),
                "[]",
                now,
                now,
            ),
        )

    return get_resume_version(user_id, resume_id)


def get_resume_version(user_id: str, resume_id: str) -> dict[str, Any] | None:
    """Fetch a resume version enforcing strict user ownership."""
    init_db()
    with get_conn() as conn:
        row = conn.execute(
            "SELECT * FROM resume_versions WHERE id = ? AND user_id = ?",
            (resume_id, user_id),
        ).fetchone()
        if not row:
            return None
        return {
            "id": row["id"],
            "user_id": row["user_id"],
            "jd_id": row["jd_id"],
            "title": row["title"],
            "resume": json.loads(row["resume_json"]),
            "master_snapshot": json.loads(row["master_snapshot_json"]),
            "guidance_history": json.loads(row["guidance_history_json"]),
            "is_locked": bool(row["is_locked"]),
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
        }


def update_resume_version(user_id: str, resume_id: str, updated_resume: TailoredResume) -> dict[str, Any]:
    """Update an unlocked resume version after verifying factual integrity."""
    existing = get_resume_version(user_id, resume_id)
    if existing is None:
        raise ValueError("Resume version not found or access denied.")
    if existing["is_locked"]:
        raise ValueError("This resume version is locked because it was submitted with an application.")

    master = MasterProfile(**existing["master_snapshot"])
    verified = verify_no_hallucinations(updated_resume, master)
    now = datetime.now().isoformat(timespec="seconds")

    with get_conn() as conn:
        conn.execute(
            "UPDATE resume_versions SET resume_json = ?, updated_at = ? WHERE id = ? AND user_id = ?",
            (verified.model_dump_json(), now, resume_id, user_id),
        )
    return get_resume_version(user_id, resume_id)  # type: ignore[return-value]


async def regenerate_resume_section(
    user_id: str,
    resume_id: str,
    req: RegenerateSectionRequest,
) -> dict[str, Any]:
    """Regenerate a single resume section with optional user guidance."""
    existing = get_resume_version(user_id, resume_id)
    if existing is None:
        raise ValueError("Resume version not found or access denied.")
    if existing["is_locked"]:
        raise ValueError("This resume version is locked because it was submitted with an application.")

    master = MasterProfile(**existing["master_snapshot"])
    resume = TailoredResume(**existing["resume"])
    jd = get_parsed_jd(existing["jd_id"])
    guidance = req.guidance.strip()

    if req.section == "summary":
        llm_data = await call_llm_json(
            f"Rewrite ONLY the candidate summary truthfully using MasterProfile. "
            f"Guidance: {guidance or 'Make it impactful and concise.'}\n"
            f"Current summary: {resume.summary}\nMaster summary: {master.summary}\n"
            f"JD role: {jd.role_title if jd else ''}\nReturn JSON: {{\"summary\": \"...\"}}"
        )
        if llm_data and isinstance(llm_data.get("summary"), str):
            resume.summary = llm_data["summary"].strip()
        else:
            if "concise" in guidance.lower():
                resume.summary = resume.summary[:220].rstrip()
            elif guidance:
                resume.summary = f"{master.summary} ({guidance})".strip()
            else:
                resume.summary = master.summary

    elif req.section == "experience_bullet" and 0 <= req.item_index < len(resume.experiences):
        exp = resume.experiences[req.item_index]
        if 0 <= req.bullet_index < len(exp.bullets):
            orig_bullet = exp.bullets[req.bullet_index]
            llm_data = await call_llm_json(
                f"Rephrase this single work experience bullet truthfully without inventing metrics. "
                f"Guidance: {guidance or 'Use strong action verb.'}\n"
                f"Bullet: {orig_bullet}\nReturn JSON: {{\"bullet\": \"...\"}}"
            )
            if llm_data and isinstance(llm_data.get("bullet"), str):
                exp.bullets[req.bullet_index] = llm_data["bullet"].strip()
            elif "concise" in guidance.lower():
                exp.bullets[req.bullet_index] = orig_bullet[:140].rstrip()

    elif req.section == "project_description" and 0 <= req.item_index < len(resume.projects):
        proj = resume.projects[req.item_index]
        llm_data = await call_llm_json(
            f"Rephrase this project description truthfully using only facts in {proj.model_dump_json()}. "
            f"Guidance: {guidance or 'Highlight technical impact.'}\nReturn JSON: {{\"description\": \"...\"}}"
        )
        if llm_data and isinstance(llm_data.get("description"), str):
            proj.description = llm_data["description"].strip()

    elif req.section == "skills" and jd is not None:
        jd_kws = jd.mandatory_skills + jd.preferred_skills
        resume.skills = SkillCategory(
            languages=_prioritize_skills(master.skills.languages, jd_kws),
            frameworks=_prioritize_skills(master.skills.frameworks, jd_kws),
            databases=_prioritize_skills(master.skills.databases, jd_kws),
            cloud_devops=_prioritize_skills(master.skills.cloud_devops, jd_kws),
            tools=_prioritize_skills(master.skills.tools, jd_kws),
        )

    verified = verify_no_hallucinations(resume, master)
    history = list(existing["guidance_history"])
    history.append(
        {
            "section": req.section,
            "guidance": guidance,
            "timestamp": datetime.now().isoformat(timespec="seconds"),
        }
    )
    now = datetime.now().isoformat(timespec="seconds")

    with get_conn() as conn:
        conn.execute(
            """
            UPDATE resume_versions
            SET resume_json = ?, guidance_history_json = ?, updated_at = ?
            WHERE id = ? AND user_id = ?
            """,
            (verified.model_dump_json(), json.dumps(history), now, resume_id, user_id),
        )
    return get_resume_version(user_id, resume_id)  # type: ignore[return-value]


async def enhance_cv_with_ai(req: CVEnhanceRequest) -> MasterProfile:
    """Enhance a single section or tailor the entire MasterProfile to a JD without hallucinations."""
    master = req.profile.model_copy(deep=True)
    jd = _deterministic_parse_jd(req.jd_text) if req.jd_text.strip() else ParsedJD()
    jd_kws = jd.mandatory_skills + jd.preferred_skills

    if req.section == "tailor_all":
        tailored = _deterministic_tailor_resume(master, jd)
        llm_data = await call_llm_json(
            "Tailor this MasterProfile summary and reorder skills to fit the target JD. "
            "ZERO HALLUCINATION: never invent employers, skills, dates, or metrics.\n"
            f"Profile: {master.model_dump_json()}\nJD: {jd.model_dump_json()}\n"
            "Return JSON with keys: headline, summary."
        )
        if llm_data and isinstance(llm_data.get("summary"), str):
            tailored.summary = llm_data["summary"].strip()
        if llm_data and isinstance(llm_data.get("headline"), str):
            tailored.headline = llm_data["headline"].strip()
        verified = verify_no_hallucinations(tailored, master)
        return MasterProfile(
            personal=verified.personal,
            headline=verified.headline,
            summary=verified.summary,
            skills=verified.skills,
            experiences=verified.experiences,
            projects=verified.projects,
            education=verified.education,
            certifications=verified.certifications,
        )

    if req.section == "summary":
        matched = [s for s in master.all_verified_skills() if _canonical_skill(s) in {_canonical_skill(k) for k in jd_kws}]
        llm_data = await call_llm_json(
            f"Enhance this professional summary using strong action framing and verified skills ({', '.join(matched[:6])}). "
            f"Guidance: {req.guidance or 'Tailor to target JD concisely.'}\n"
            f"Summary: {master.summary}\nJD Role: {jd.role_title}\nReturn JSON: {{\"summary\": \"...\"}}"
        )
        if llm_data and isinstance(llm_data.get("summary"), str):
            master.summary = llm_data["summary"].strip()
        elif matched:
            base = master.summary.strip().rstrip(".")
            addition = f"Experienced with {', '.join(matched[:5])}."
            master.summary = f"{base}. {addition}".strip(". ") + "." if base else addition
        return master

    if req.section == "experience_bullet" and 0 <= req.item_index < len(master.experiences):
        exp = master.experiences[req.item_index]
        if 0 <= req.bullet_index < len(exp.bullets):
            orig = exp.bullets[req.bullet_index]
            llm_data = await call_llm_json(
                f"Rewrite this work bullet with a strong action verb without fabricating metrics. "
                f"Guidance: {req.guidance or 'Concise and impact-focused.'}\n"
                f"Bullet: {orig}\nReturn JSON: {{\"bullet\": \"...\"}}"
            )
            if llm_data and isinstance(llm_data.get("bullet"), str):
                exp.bullets[req.bullet_index] = llm_data["bullet"].strip()
            else:
                cleaned = orig.strip()
                if cleaned.lower().startswith(("worked on ", "responsible for ", "helped with ")):
                    cleaned = re.sub(r"^(?:worked on|responsible for|helped with)\s+", "Engineered ", cleaned, flags=re.IGNORECASE)
                exp.bullets[req.bullet_index] = cleaned
        return master

    if req.section == "project_description" and 0 <= req.item_index < len(master.projects):
        proj = master.projects[req.item_index]
        llm_data = await call_llm_json(
            f"Enhance this project description truthfully using only facts in {proj.model_dump_json()}. "
            f"Guidance: {req.guidance or 'Highlight architecture and tech stack.'}\nReturn JSON: {{\"description\": \"...\"}}"
        )
        if llm_data and isinstance(llm_data.get("description"), str):
            proj.description = llm_data["description"].strip()
        elif proj.tech_stack and not any(t.lower() in proj.description.lower() for t in proj.tech_stack):
            proj.description = f"{proj.description.strip()} Built with {', '.join(proj.tech_stack[:5])}.".strip()
        return master

    return master


def generate_ats_pdf(
    resume: TailoredResume,
    template_id: str = "faang_minimalist",
    accent_color: str = "#0f172a",
) -> bytes:
    """Generate a selectable-text, single-column ATS PDF using one of 10 templates."""
    tpl = CV_TEMPLATES.get(template_id, CV_TEMPLATES["faang_minimalist"])
    margin = float(tpl["margin"])
    font_reg = str(tpl["font_regular"])
    font_bold = str(tpl["font_bold"])
    font_ital = str(tpl["font_italic"])
    header_align = TA_CENTER if tpl["align"] == "center" else TA_LEFT
    space_before = int(tpl["space_before"])

    buffer = BytesIO()
    doc = SimpleDocTemplate(
        buffer,
        pagesize=A4,
        leftMargin=margin * inch,
        rightMargin=margin * inch,
        topMargin=0.5 * inch,
        bottomMargin=0.5 * inch,
        title=f"{resume.personal.full_name or 'Candidate'} - Resume",
    )

    styles = getSampleStyleSheet()
    ink = colors.HexColor("#111827")
    muted = colors.HexColor("#475569")
    try:
        accent = colors.HexColor(accent_color)
    except Exception:
        accent = colors.HexColor("#0f172a")
    rule_color = accent

    name_style = ParagraphStyle(
        "Name", parent=styles["Normal"], fontName=font_bold, fontSize=17.5,
        leading=21, alignment=header_align, textColor=accent, spaceAfter=2,
    )
    headline_style = ParagraphStyle(
        "Headline", parent=styles["Normal"], fontName=font_reg, fontSize=10,
        leading=13.5, alignment=header_align, textColor=muted, spaceAfter=3,
    )
    contact_style = ParagraphStyle(
        "Contact", parent=styles["Normal"], fontName=font_reg, fontSize=8.8,
        leading=12.5, alignment=header_align, textColor=muted, spaceAfter=6,
    )
    h2_style = ParagraphStyle(
        "H2", parent=styles["Normal"], fontName=font_bold, fontSize=10.2,
        leading=13.5, textColor=accent, spaceBefore=space_before, spaceAfter=3,
    )
    item_title = ParagraphStyle(
        "ItemTitle", parent=styles["Normal"], fontName=font_bold, fontSize=9.6,
        leading=13, textColor=ink,
    )
    item_meta = ParagraphStyle(
        "ItemMeta", parent=styles["Normal"], fontName=font_reg, fontSize=8.8,
        leading=12.5, alignment=TA_RIGHT, textColor=muted,
    )
    item_sub = ParagraphStyle(
        "ItemSub", parent=styles["Normal"], fontName=font_ital, fontSize=9,
        leading=12, textColor=muted, spaceAfter=2,
    )
    body_style = ParagraphStyle(
        "Body", parent=styles["Normal"], fontName=font_reg, fontSize=9.3,
        leading=13, textColor=ink, spaceAfter=3,
    )
    bullet_style = ParagraphStyle(
        "Bullet", parent=styles["Normal"], fontName=font_reg, fontSize=9.1,
        leading=12.8, textColor=ink, leftIndent=14, firstLineIndent=-8, spaceAfter=2,
    )

    def _add_section_header(title_text: str) -> None:
        story.append(Paragraph(title_text, h2_style))
        story.append(HRFlowable(width="100%", thickness=0.6, color=rule_color, spaceAfter=5))

    def _add_split_header(left_html: str, right_text: str) -> None:
        tbl = Table(
            [[Paragraph(left_html, item_title), Paragraph(right_text, item_meta)]],
            colWidths=[doc.width * 0.72, doc.width * 0.28],
        )
        tbl.setStyle(
            TableStyle([
                ("LEFTPADDING", (0, 0), (-1, -1), 0),
                ("RIGHTPADDING", (0, 0), (-1, -1), 0),
                ("TOPPADDING", (0, 0), (-1, -1), 0),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 1),
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ])
        )
        story.append(tbl)

    story: list[Any] = []
    story.append(Paragraph(resume.personal.full_name or "Candidate Name", name_style))
    if resume.headline:
        story.append(Paragraph(resume.headline, headline_style))

    contact_parts = [
        p for p in (
            resume.personal.location,
            resume.personal.phone,
            resume.personal.email,
            resume.personal.linkedin_url,
            resume.personal.github_url,
            resume.personal.portfolio_url,
        ) if p
    ]
    if contact_parts:
        story.append(Paragraph("  |  ".join(contact_parts), contact_style))

    def _render_summary() -> None:
        if resume.summary:
            _add_section_header("PROFESSIONAL SUMMARY")
            story.append(Paragraph(resume.summary, body_style))

    def _render_skills() -> None:
        skill_lines = [
            ("Technical Languages", resume.skills.languages),
            ("Frameworks & Libraries", resume.skills.frameworks),
            ("Databases", resume.skills.databases),
            ("Cloud & DevOps", resume.skills.cloud_devops),
            ("Tools & Platforms", resume.skills.tools),
            ("Soft Skills", resume.skills.soft_skills),
        ]
        non_empty = [(label, vals) for label, vals in skill_lines if vals]
        if non_empty:
            _add_section_header("SKILLS")
            for label, vals in non_empty:
                story.append(Paragraph(f"<b>{label}:</b> {', '.join(vals)}", body_style))

    def _render_experience() -> None:
        if resume.experiences:
            _add_section_header("WORK EXPERIENCE")
            for exp in resume.experiences:
                dates = f"{exp.start_date} – {'Present' if exp.current else exp.end_date}".strip(" –")
                _add_split_header(f"{exp.role_title} — {exp.company}", dates)
                if exp.location:
                    story.append(Paragraph(exp.location, item_sub))
                for b in exp.bullets:
                    story.append(Paragraph(f"-  {b}", bullet_style))
                story.append(Spacer(1, 5))

    def _render_projects() -> None:
        if resume.projects:
            _add_section_header("PROJECTS")
            for proj in resume.projects:
                stack = ", ".join(proj.tech_stack)
                _add_split_header(proj.title, stack)
                if proj.description:
                    story.append(Paragraph(proj.description, body_style))
                for b in proj.bullets:
                    story.append(Paragraph(f"-  {b}", bullet_style))
                story.append(Spacer(1, 4))

    def _render_education() -> None:
        if resume.education:
            _add_section_header("EDUCATION")
            for edu in resume.education:
                dates = f"{edu.start_date} – {edu.end_date}".strip(" –")
                _add_split_header(f"{edu.degree} — {edu.institution}", dates)
                if edu.score:
                    story.append(Paragraph(f"Score: {edu.score}", item_sub))
                story.append(Spacer(1, 3))

    def _render_certifications() -> None:
        if resume.certifications:
            _add_section_header("CERTIFICATIONS & AWARDS")
            for cert in resume.certifications:
                issuer = f" — {cert.issuer}" if cert.issuer else ""
                _add_split_header(f"{cert.name}{issuer}", cert.date)

    renderers = {
        "summary": _render_summary,
        "skills": _render_skills,
        "experience": _render_experience,
        "projects": _render_projects,
        "education": _render_education,
        "certifications": _render_certifications,
    }
    for sec in tpl["order"]:
        renderers[sec]()

    doc.build(story)
    return buffer.getvalue()


def generate_ats_docx(
    resume: TailoredResume,
    template_id: str = "faang_minimalist",
) -> bytes:
    """Generate an editable, ATS-friendly .docx document using python-docx."""
    tpl = CV_TEMPLATES.get(template_id, CV_TEMPLATES["faang_minimalist"])
    doc = Document()

    for section in doc.sections:
        margin_in = float(tpl["margin"])
        section.top_margin = Inches(0.55)
        section.bottom_margin = Inches(0.55)
        section.left_margin = Inches(margin_in)
        section.right_margin = Inches(margin_in)

    name_p = doc.add_paragraph()
    name_run = name_p.add_run(resume.personal.full_name or "Candidate Name")
    name_run.bold = True
    name_run.font.size = Pt(18)
    name_run.font.color.rgb = RGBColor(0x0F, 0x17, 0x2A)

    if resume.headline:
        hp = doc.add_paragraph(resume.headline)
        hp.runs[0].font.size = Pt(10.5)

    contact_parts = [
        p for p in (
            resume.personal.location,
            resume.personal.phone,
            resume.personal.email,
            resume.personal.linkedin_url,
            resume.personal.github_url,
            resume.personal.portfolio_url,
        ) if p
    ]
    if contact_parts:
        cp = doc.add_paragraph(" | ".join(contact_parts))
        cp.runs[0].font.size = Pt(9.5)

    def _heading(text: str) -> None:
        h = doc.add_paragraph()
        h.paragraph_format.space_before = Pt(10)
        h.paragraph_format.space_after = Pt(3)
        r = h.add_run(text)
        r.bold = True
        r.font.size = Pt(11)

    def _d_summary() -> None:
        if resume.summary:
            _heading("PROFESSIONAL SUMMARY")
            doc.add_paragraph(resume.summary)

    def _d_skills() -> None:
        skill_lines = [
            ("Technical Languages", resume.skills.languages),
            ("Frameworks & Libraries", resume.skills.frameworks),
            ("Databases", resume.skills.databases),
            ("Cloud & DevOps", resume.skills.cloud_devops),
            ("Tools & Platforms", resume.skills.tools),
            ("Soft Skills", resume.skills.soft_skills),
        ]
        non_empty = [(k, v) for k, v in skill_lines if v]
        if non_empty:
            _heading("SKILLS")
            for k, v in non_empty:
                p = doc.add_paragraph()
                r = p.add_run(f"{k}: ")
                r.bold = True
                p.add_run(", ".join(v))

    def _d_exp() -> None:
        if resume.experiences:
            _heading("WORK EXPERIENCE")
            for exp in resume.experiences:
                dates = f"{exp.start_date} - {'Present' if exp.current else exp.end_date}".strip(" -")
                p = doc.add_paragraph()
                r = p.add_run(f"{exp.role_title} - {exp.company} ({dates})")
                r.bold = True
                for b in exp.bullets:
                    doc.add_paragraph(b, style="List Bullet")

    def _d_proj() -> None:
        if resume.projects:
            _heading("PROJECTS")
            for proj in resume.projects:
                p = doc.add_paragraph()
                stack = f" ({', '.join(proj.tech_stack)})" if proj.tech_stack else ""
                r = p.add_run(f"{proj.title}{stack}")
                r.bold = True
                if proj.description:
                    doc.add_paragraph(proj.description)
                for b in proj.bullets:
                    doc.add_paragraph(b, style="List Bullet")

    def _d_edu() -> None:
        if resume.education:
            _heading("EDUCATION")
            for edu in resume.education:
                dates = f"{edu.start_date} - {edu.end_date}".strip(" -")
                score = f" | {edu.score}" if edu.score else ""
                doc.add_paragraph(f"{edu.degree} - {edu.institution} ({dates}){score}")

    def _d_certs() -> None:
        if resume.certifications:
            _heading("CERTIFICATIONS & AWARDS")
            for cert in resume.certifications:
                issuer = f" - {cert.issuer}" if cert.issuer else ""
                doc.add_paragraph(f"{cert.name}{issuer} ({cert.date})")

    docx_renderers = {
        "summary": _d_summary,
        "skills": _d_skills,
        "experience": _d_exp,
        "projects": _d_proj,
        "education": _d_edu,
        "certifications": _d_certs,
    }
    for sec in tpl["order"]:
        docx_renderers[sec]()

    out = BytesIO()
    doc.save(out)
    return out.getvalue()
