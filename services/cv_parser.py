"""Parse uploaded existing CVs (PDF, DOCX, TXT) into a structured MasterProfile."""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from io import BytesIO
from zipfile import ZipFile

from pypdf import PdfReader

from services.jd_service import _load_known_skills
from services.llm_client import call_llm_json
from services.schemas import (
    EducationItem,
    MasterProfile,
    PersonalInfo,
    SkillCategory,
    WorkExperience,
)
from utils.jd_analyzer import detect_skills

EMAIL_RE = re.compile(r"[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}")
PHONE_RE = re.compile(r"(?:\+?\d{1,3}[\s-]?)?\(?\d{3,5}\)?[\s.-]?\d{3,5}[\s.-]?\d{3,5}")
LINKEDIN_RE = re.compile(r"https?://(?:www\.)?linkedin\.com/in/[A-Za-z0-9_-]+/?", re.IGNORECASE)
GITHUB_RE = re.compile(r"https?://(?:www\.)?github\.com/[A-Za-z0-9_-]+/?", re.IGNORECASE)

LANGUAGE_SET = {"python", "javascript", "typescript", "java", "go", "c++", "c#", "php", "ruby", "sql"}
FRAMEWORK_SET = {"react", "next.js", "angular", "vue.js", "node.js", "express", "fastapi", "django", "flask", "mern", "mean", "tailwind css"}
DB_SET = {"mongodb", "postgresql", "mysql", "redis"}
CLOUD_SET = {"aws", "azure", "gcp", "docker", "kubernetes", "ci/cd", "git", "linux"}


def extract_text_from_upload(filename: str, content: bytes) -> str:
    """Extract plain text from an uploaded PDF, DOCX, or TXT/MD resume."""
    lower = (filename or "").lower()
    if lower.endswith(".pdf"):
        reader = PdfReader(BytesIO(content))
        pages = [page.extract_text() or "" for page in reader.pages]
        return "\n".join(pages).strip()

    if lower.endswith(".docx"):
        with ZipFile(BytesIO(content)) as zf:
            xml_bytes = zf.read("word/document.xml")
        root = ET.fromstring(xml_bytes)
        texts = [elem.text for elem in root.iter() if elem.text]
        return " ".join(texts).strip()

    if lower.endswith((".txt", ".md")):
        return content.decode("utf-8", errors="replace").strip()

    raise ValueError("Unsupported file format. Please upload a .pdf, .docx, or .txt file.")


def _deterministic_parse_cv(raw_text: str) -> MasterProfile:
    """Parse CV plain text into a MasterProfile deterministically."""
    lines = [line.strip() for line in raw_text.splitlines() if line.strip()]
    full_name = ""
    for line in lines[:5]:
        if "@" not in line and not PHONE_RE.search(line) and 2 <= len(line.split()) <= 4:
            full_name = line
            break

    email_match = EMAIL_RE.search(raw_text)
    phone_match = PHONE_RE.search(raw_text)
    li_match = LINKEDIN_RE.search(raw_text)
    gh_match = GITHUB_RE.search(raw_text)

    known_skills = _load_known_skills()
    detected = detect_skills(raw_text, known_skills)

    langs, frameworks, dbs, cloud, tools = [], [], [], [], []
    for sk in detected:
        low = sk.lower()
        if low in LANGUAGE_SET:
            langs.append(sk)
        elif low in FRAMEWORK_SET:
            frameworks.append(sk)
        elif low in DB_SET:
            dbs.append(sk)
        elif low in CLOUD_SET:
            cloud.append(sk)
        else:
            tools.append(sk)

    # Extract summary paragraph if present
    summary = ""
    for idx, line in enumerate(lines):
        if any(h in line.lower() for h in ("summary", "objective", "profile", "about")) and len(line) < 40:
            summary = " ".join(lines[idx + 1 : idx + 4])
            break
    if not summary and len(lines) > 2:
        summary = " ".join(lines[1:4])[:350]

    # Heuristic work experience extraction from lines containing date ranges
    experiences: list[WorkExperience] = []
    date_range_re = re.compile(r"((?:20|19)\d{2})\s*[-–to]+\s*((?:20|19)\d{2}|present|current)", re.IGNORECASE)
    for idx, line in enumerate(lines):
        m = date_range_re.search(line)
        if m and not any(edu in line.lower() for edu in ("b.tech", "b.e", "bachelor", "master", "university", "college", "school")):
            bullets = [
                b.lstrip("•- ").strip()
                for b in lines[idx + 1 : idx + 4]
                if len(b) > 20 and not date_range_re.search(b)
            ]
            experiences.append(
                WorkExperience(
                    company=line.split("-")[0].strip()[:60] or "Previous Employer",
                    role_title=lines[idx - 1][:60] if idx > 0 else "Software Engineer",
                    start_date=m.group(1),
                    end_date=m.group(2),
                    current=m.group(2).lower() in {"present", "current"},
                    bullets=bullets,
                )
            )
            if len(experiences) >= 4:
                break

    education: list[EducationItem] = []
    for line in lines:
        if any(edu in line.lower() for edu in ("b.tech", "b.sc", "bca", "mca", "m.tech", "bachelor", "master")):
            education.append(EducationItem(institution="University / Institute", degree=line[:80]))
            if len(education) >= 2:
                break

    return MasterProfile(
        personal=PersonalInfo(
            full_name=full_name,
            email=email_match.group(0).lower() if email_match else "",
            phone=phone_match.group(0).strip() if phone_match else "",
            linkedin_url=li_match.group(0) if li_match else "",
            github_url=gh_match.group(0) if gh_match else "",
        ),
        headline=f"{detected[0]} Engineer" if detected else "",
        summary=summary,
        skills=SkillCategory(
            languages=langs,
            frameworks=frameworks,
            databases=dbs,
            cloud_devops=cloud,
            tools=tools,
        ),
        experiences=experiences,
        education=education,
    )


async def parse_cv_to_master_profile(raw_text: str) -> MasterProfile:
    """Parse CV text into MasterProfile via LLM (with deterministic fallback)."""
    if not raw_text.strip():
        raise ValueError("Uploaded CV appears to be empty or unreadable.")

    prompt = (
        "Extract ONLY factual data explicitly present in this resume into a MasterProfile JSON "
        "with keys: personal (full_name, email, phone, location, portfolio_url, github_url, linkedin_url), "
        "headline, summary, skills (languages, frameworks, databases, cloud_devops, tools), "
        "experiences (company, role_title, location, start_date, end_date, current, bullets), "
        "projects (title, tech_stack, live_url, repo_url, description, bullets), "
        "education (institution, degree, start_date, end_date, score), "
        "certifications (name, issuer, date, credential_id).\n\n"
        f"Resume Text:\n{raw_text[:8000]}"
    )
    llm_data = await call_llm_json(prompt)
    if llm_data:
        try:
            return MasterProfile(**llm_data)
        except Exception:
            pass

    return _deterministic_parse_cv(raw_text)
