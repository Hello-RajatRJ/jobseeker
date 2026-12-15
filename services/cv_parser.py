"""High-accuracy section-aware parser for uploaded CVs (PDF, DOCX, TXT)."""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from io import BytesIO
from zipfile import ZipFile

from pypdf import PdfReader

from services.jd_service import _load_known_skills
from services.llm_client import call_llm_json
from services.schemas import (
    CertificationItem,
    EducationItem,
    MasterProfile,
    PersonalInfo,
    ProjectItem,
    SkillCategory,
    WorkExperience,
)
from utils.jd_analyzer import detect_skills

EMAIL_RE = re.compile(r"[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}")
PHONE_RE = re.compile(r"(?:\+?\d{1,3}[\s-]?)?\(?\d{3,5}\)?[\s.-]?\d{3,5}[\s.-]?\d{3,5}")
URL_RE = re.compile(r"https?://[^\s,;|)>\"']+", re.IGNORECASE)
LINKEDIN_RE = re.compile(r"https?://(?:www\.)?linkedin\.com/in/[A-Za-z0-9_.-]+/?", re.IGNORECASE)
GITHUB_RE = re.compile(r"https?://(?:www\.)?github\.com/[A-Za-z0-9_.-]+/?", re.IGNORECASE)

MONTH_OR_YEAR = r"(?:(?:jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)[a-z]*\.?\s+\d{4}|(?:19|20)\d{2}[-/]\d{1,2}|\d{1,2}[-/](?:19|20)\d{2}|(?:19|20)\d{2})"
DATE_RANGE_RE = re.compile(
    rf"({MONTH_OR_YEAR})\s*(?:-|–|—|to)\s*({MONTH_OR_YEAR}|present|current|till\s*date|now)",
    re.IGNORECASE,
)
SCORE_RE = re.compile(r"(\d+(?:\.\d+)?\s*(?:/\s*10|cgpa|gpa|%))", re.IGNORECASE)
BULLET_PREFIX_RE = re.compile(r"^[•●▪◦‣\-\*]+\s*")

LANGUAGE_SET = {
    "python", "javascript", "typescript", "java", "go", "c++", "c#", "php", "ruby",
    "sql", "html", "html5", "css", "css3", "sass", "kotlin", "swift", "rust",
}
FRAMEWORK_SET = {
    "react", "react.js", "next.js", "angular", "vue.js", "node.js", "express", "express.js",
    "fastapi", "django", "flask", "spring boot", "mern", "mean", "tailwind css", "bootstrap",
    "material ui", "redux", "graphql", "rest api",
}
DB_SET = {"mongodb", "postgresql", "mysql", "redis", "sqlite", "firebase", "supabase", "dynamodb", "prisma"}
CLOUD_SET = {"aws", "azure", "gcp", "docker", "kubernetes", "ci/cd", "git", "github", "linux", "vercel", "nginx"}

SECTION_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("summary", re.compile(r"^(?:professional\s+summary|career\s+summary|summary|objective|about\s+me|profile)\s*:?$", re.IGNORECASE)),
    ("skills", re.compile(r"^(?:technical\s+skills|core\s+competencies|skills|technologies|tech\s+stack)\s*:?$", re.IGNORECASE)),
    ("experience", re.compile(r"^(?:work\s+experience|professional\s+experience|experience|employment\s+history|internships?)\s*:?$", re.IGNORECASE)),
    ("projects", re.compile(r"^(?:key\s+projects|personal\s+projects|projects|academic\s+projects)\s*:?$", re.IGNORECASE)),
    ("education", re.compile(r"^(?:education|academic\s+background|qualifications?)\s*:?$", re.IGNORECASE)),
    ("certifications", re.compile(r"^(?:certifications?(?:\s*&\s*awards)?|licenses?\s*&\s*certifications?|courses?|achievements?)\s*:?$", re.IGNORECASE)),
]

EXTRA_SKILLS: tuple[str, ...] = (
    "HTML", "CSS", "Sass", "Bootstrap", "Material UI", "Redux", "Express.js",
    "Spring Boot", "SQL", "SQLite", "Firebase", "Supabase", "Prisma", "GitHub",
    "Vercel", "Nginx", "REST API", "GraphQL", "Docker", "Kubernetes",
)


def extract_text_from_upload(filename: str, content: bytes) -> str:
    """Extract clean line-structured text from an uploaded PDF, DOCX, or TXT/MD resume."""
    lower = (filename or "").lower()
    if lower.endswith(".pdf"):
        reader = PdfReader(BytesIO(content))
        pages: list[str] = []
        for page in reader.pages:
            text = ""
            try:
                text = page.extract_text(extraction_mode="layout") or ""
            except Exception:
                text = ""
            if len(text.strip()) < 30:
                text = page.extract_text() or ""
            # Normalize excessive horizontal spacing from layout mode while preserving lines
            cleaned_lines = [re.sub(r"[ \t]{2,}", " | ", ln.strip()) for ln in text.splitlines() if ln.strip()]
            pages.append("\n".join(cleaned_lines))
        return "\n".join(pages).strip()

    if lower.endswith(".docx"):
        with ZipFile(BytesIO(content)) as zf:
            xml_bytes = zf.read("word/document.xml")
        root = ET.fromstring(xml_bytes)
        paragraphs: list[str] = []
        for p in root.iter():
            if p.tag.endswith("}p"):
                texts = [elem.text for elem in p.iter() if elem.text]
                line = "".join(texts).strip()
                if line:
                    paragraphs.append(line)
        return "\n".join(paragraphs).strip()

    if lower.endswith((".txt", ".md")):
        return content.decode("utf-8", errors="replace").strip()

    raise ValueError("Unsupported file format. Please upload a .pdf, .docx, or .txt file.")


def _split_into_sections(lines: list[str]) -> dict[str, list[str]]:
    """Segment CV lines into logical sections using header recognition."""
    sections: dict[str, list[str]] = {
        "header": [],
        "summary": [],
        "skills": [],
        "experience": [],
        "projects": [],
        "education": [],
        "certifications": [],
    }
    current = "header"
    for line in lines:
        normalized_header = re.sub(r"\s*\|\s*", " ", line).strip()
        matched_section = None
        if len(normalized_header) <= 45:
            for sec_name, pattern in SECTION_PATTERNS:
                if pattern.match(normalized_header):
                    matched_section = sec_name
                    break
        if matched_section:
            current = matched_section
            continue
        sections[current].append(line)
    return sections


def _extract_personal(header_lines: list[str], raw_text: str) -> PersonalInfo:
    """Extract personal details, links, and location from CV header."""
    full_name = ""
    skip_words = ("curriculum vitae", "resume", "cv", "profile", "page")
    for line in header_lines[:6]:
        first_chunk = line.split("|")[0].strip()
        low = first_chunk.lower()
        if any(sw in low for sw in skip_words):
            continue
        if "@" in first_chunk or PHONE_RE.search(first_chunk) or "http" in low:
            continue
        words = first_chunk.split()
        if 2 <= len(words) <= 4 and all(w.replace(".", "").isalpha() for w in words):
            full_name = first_chunk
            break

    email_m = EMAIL_RE.search(raw_text)
    phone_m = PHONE_RE.search(raw_text)
    li_m = LINKEDIN_RE.search(raw_text)
    gh_m = GITHUB_RE.search(raw_text)

    portfolio_url = ""
    for url in URL_RE.findall(raw_text):
        u_low = url.lower()
        if "linkedin.com" in u_low or "github.com" in u_low:
            continue
        portfolio_url = url.rstrip(".,;")
        break

    location = ""
    loc_re = re.compile(
        r"\b(Mohali|Chandigarh|Panchkula|Gurugram|Noida|New Delhi|Delhi|Mumbai|Pune|Bengaluru|Bangalore|"
        r"Hyderabad|Chennai|Ahmedabad|Surat|Indore|Jaipur|Kochi|Kolkata|Goa|Punjab|Haryana|Gujarat|"
        r"Maharashtra|Karnataka|Uttar Pradesh|Madhya Pradesh|India)\b",
        re.IGNORECASE,
    )
    for line in header_lines[:8]:
        m = loc_re.search(line)
        if m:
            # Extract surrounding city/state chunk if separated by | or •
            for chunk in re.split(r"\s*[|•]\s*", line):
                if loc_re.search(chunk) and "@" not in chunk and "http" not in chunk.lower():
                    location = chunk.strip()
                    break
            if location:
                break

    return PersonalInfo(
        full_name=full_name,
        email=email_m.group(0).lower() if email_m else "",
        phone=phone_m.group(0).strip() if phone_m else "",
        location=location,
        linkedin_url=li_m.group(0) if li_m else "",
        github_url=gh_m.group(0) if gh_m else "",
        portfolio_url=portfolio_url,
    )


def _parse_experience_section(exp_lines: list[str]) -> list[WorkExperience]:
    """Parse work experience entries with role, company, date ranges, and bullets."""
    experiences: list[WorkExperience] = []
    current_exp: WorkExperience | None = None

    for idx, raw_line in enumerate(exp_lines):
        line = raw_line.strip()
        is_bullet = bool(BULLET_PREFIX_RE.match(line))
        clean_line = BULLET_PREFIX_RE.sub("", line).strip()
        date_m = DATE_RANGE_RE.search(clean_line)

        if date_m and not is_bullet:
            if current_exp is not None:
                experiences.append(current_exp)

            start_d = date_m.group(1).strip()
            end_d = date_m.group(2).strip()
            is_curr = end_d.lower() in {"present", "current", "till date", "now"}

            before_date = DATE_RANGE_RE.sub("", clean_line).strip(" |-,•")
            parts = [p.strip() for p in re.split(r"\s*\|\s*|\s+at\s+|\s+-\s+|\s+–\s+", before_date) if p.strip()]

            if len(parts) >= 2:
                role_title, company = parts[0], parts[1]
            elif len(parts) == 1:
                # Check if previous non-bullet line was the role title
                prev = exp_lines[idx - 1].strip() if idx > 0 and not BULLET_PREFIX_RE.match(exp_lines[idx - 1]) else ""
                if prev and not DATE_RANGE_RE.search(prev) and len(prev) < 70:
                    role_title, company = prev, parts[0]
                else:
                    role_title, company = parts[0], "Company"
            else:
                role_title, company = "Software Engineer", "Company"

            current_exp = WorkExperience(
                company=company[:80],
                role_title=role_title[:80],
                start_date=start_d,
                end_date="Present" if is_curr else end_d,
                current=is_curr,
                bullets=[],
            )
        elif current_exp is not None and (is_bullet or len(clean_line) > 25):
            # Avoid duplicating a standalone title line right before the next date line
            next_has_date = idx + 1 < len(exp_lines) and bool(DATE_RANGE_RE.search(exp_lines[idx + 1]))
            if not is_bullet and next_has_date and len(clean_line) < 70:
                continue
            current_exp.bullets.append(clean_line)

    if current_exp is not None:
        experiences.append(current_exp)
    return experiences[:8]


def _parse_projects_section(proj_lines: list[str], known_skills: list[str]) -> list[ProjectItem]:
    """Parse projects with title, tech stack, URLs, and description/bullets."""
    projects: list[ProjectItem] = []
    current_proj: ProjectItem | None = None

    for line in proj_lines:
        is_bullet = bool(BULLET_PREFIX_RE.match(line))
        clean_line = BULLET_PREFIX_RE.sub("", line).strip()
        if not clean_line:
            continue

        urls = URL_RE.findall(clean_line)
        is_heading = (
            not is_bullet
            and len(clean_line) <= 95
            and (
                "|" in clean_line
                or "(" in clean_line
                or bool(urls)
                or clean_line.endswith(":")
                or (len(clean_line.split()) <= 7 and not clean_line.endswith("."))
            )
        )

        if is_heading or current_proj is None:
            if current_proj is not None:
                projects.append(current_proj)
            title_part = re.split(r"\s*\|\s*|\(", clean_line)[0].strip(" :-")
            stack = detect_skills(clean_line, known_skills)
            current_proj = ProjectItem(
                title=title_part[:80] or "Project",
                tech_stack=stack,
                repo_url=next((u for u in urls if "github.com" in u.lower()), ""),
                live_url=next((u for u in urls if "github.com" not in u.lower()), ""),
                description="",
                bullets=[],
            )
        else:
            extra_stack = detect_skills(clean_line, known_skills)
            for s in extra_stack:
                if s not in current_proj.tech_stack:
                    current_proj.tech_stack.append(s)
            if is_bullet:
                current_proj.bullets.append(clean_line)
            else:
                current_proj.description = f"{current_proj.description} {clean_line}".strip()

    if current_proj is not None:
        projects.append(current_proj)
    return projects[:6]


def _parse_education_section(edu_lines: list[str]) -> list[EducationItem]:
    """Parse education entries with degree, institution, dates, and score."""
    education: list[EducationItem] = []
    degree_kw = ("b.tech", "b.e", "b.sc", "bca", "mca", "m.tech", "m.sc", "mba", "bachelor", "master", "diploma", "btech")

    for idx, line in enumerate(edu_lines):
        clean = BULLET_PREFIX_RE.sub("", line).strip()
        low = clean.lower()
        if any(kw in low for kw in degree_kw) or ("|" in clean and DATE_RANGE_RE.search(clean)):
            date_m = DATE_RANGE_RE.search(clean)
            score_m = SCORE_RE.search(clean)
            stripped = DATE_RANGE_RE.sub("", clean)
            stripped = SCORE_RE.sub("", stripped).strip(" |-,")
            parts = [p.strip() for p in re.split(r"\s*\|\s*|\s+-\s+|\s+from\s+|\s+at\s+", stripped) if p.strip()]

            degree = parts[0] if parts else clean[:70]
            institution = parts[1] if len(parts) >= 2 else (edu_lines[idx + 1].split("|")[0].strip() if idx + 1 < len(edu_lines) else "University / Institute")
            education.append(
                EducationItem(
                    institution=institution[:80],
                    degree=degree[:80],
                    start_date=date_m.group(1) if date_m else "",
                    end_date=date_m.group(2) if date_m else "",
                    score=score_m.group(1) if score_m else "",
                )
            )
            if len(education) >= 4:
                break
    return education


def _parse_certifications_section(cert_lines: list[str]) -> list[CertificationItem]:
    """Parse certification names, issuers, and dates."""
    certs: list[CertificationItem] = []
    for line in cert_lines:
        clean = BULLET_PREFIX_RE.sub("", line).strip()
        if len(clean) < 4:
            continue
        parts = [p.strip() for p in re.split(r"\s*\|\s*|\s+-\s+|\s+by\s+", clean) if p.strip()]
        certs.append(
            CertificationItem(
                name=parts[0][:90],
                issuer=parts[1][:60] if len(parts) >= 2 else "",
                date=parts[2][:30] if len(parts) >= 3 else "",
            )
        )
        if len(certs) >= 6:
            break
    return certs


def _deterministic_parse_cv(raw_text: str) -> MasterProfile:
    """Section-aware deterministic CV parser producing rich MasterProfile records."""
    lines = [line.strip() for line in raw_text.splitlines() if line.strip()]
    sections = _split_into_sections(lines)

    personal = _extract_personal(sections["header"] or lines[:10], raw_text)

    known_skills = list(dict.fromkeys([*_load_known_skills(), *EXTRA_SKILLS]))
    skill_text = "\n".join(sections["skills"]) if sections["skills"] else raw_text
    detected = detect_skills(skill_text, known_skills)
    # Also scan full text to catch skills mentioned inside experience/projects
    for sk in detect_skills(raw_text, known_skills):
        if sk not in detected:
            detected.append(sk)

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

    summary = " ".join(sections["summary"]).strip()
    if not summary and len(lines) > 2:
        summary_candidates = [
            ln for ln in sections["header"][1:5]
            if "@" not in ln and not PHONE_RE.search(ln) and "http" not in ln.lower()
        ]
        summary = " ".join(summary_candidates)[:350]

    exp_lines = sections["experience"] or [ln for ln in lines if DATE_RANGE_RE.search(ln)]
    experiences = _parse_experience_section(exp_lines)
    projects = _parse_projects_section(sections["projects"], known_skills)
    education = _parse_education_section(sections["education"] or lines)
    certifications = _parse_certifications_section(sections["certifications"])

    headline = f"{experiences[0].role_title}" if experiences else (f"{detected[0]} Engineer" if detected else "")

    return MasterProfile(
        personal=personal,
        headline=headline,
        summary=summary,
        skills=SkillCategory(
            languages=langs,
            frameworks=frameworks,
            databases=dbs,
            cloud_devops=cloud,
            tools=tools,
        ),
        experiences=experiences,
        projects=projects,
        education=education,
        certifications=certifications,
    )


async def parse_cv_to_master_profile(raw_text: str) -> MasterProfile:
    """Parse CV text into MasterProfile via LLM (with section-aware deterministic fallback)."""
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
