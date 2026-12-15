"""End-to-end verification tests for Career Suite: Zero Hallucination, PDF ATS text, Isolation, Auth."""

from __future__ import annotations

from io import BytesIO
from pathlib import Path

from fastapi.testclient import TestClient
from pypdf import PdfReader

from app import app
from services.resume_service import verify_no_hallucinations
from services.schemas import (
    MasterProfile,
    PersonalInfo,
    ProjectItem,
    SkillCategory,
    TailoredResume,
    WorkExperience,
)


def _sample_profile() -> dict:
    return {
        "personal": {
            "full_name": "Rajat Sharma",
            "email": "rajat@example.com",
            "phone": "+91-9876543210",
            "location": "Mohali, Punjab",
            "github_url": "https://github.com/rajat",
        },
        "headline": "Full Stack MERN & Agentic AI Developer",
        "summary": "Full stack engineer building scalable React, Node.js, and FastAPI applications.",
        "skills": {
            "languages": ["Python", "JavaScript", "TypeScript"],
            "frameworks": ["React", "Node.js", "FastAPI"],
            "databases": ["MongoDB", "PostgreSQL"],
            "cloud_devops": ["AWS", "Docker"],
            "tools": ["LangChain", "n8n"],
        },
        "experiences": [
            {
                "company": "Mohali Tech Labs",
                "role_title": "Software Engineer",
                "location": "Mohali",
                "start_date": "2023-01",
                "end_date": "Present",
                "current": True,
                "bullets": ["Built React and Node.js dashboards serving 50k monthly users."],
            }
        ],
        "projects": [
            {
                "title": "Agentic Job Matcher",
                "tech_stack": ["Python", "FastAPI", "LangChain"],
                "description": "Automated JD parsing and matching workflow.",
                "bullets": ["Reduced manual screening time by 60%."],
            }
        ],
        "education": [
            {
                "institution": "Punjab Technical University",
                "degree": "B.Tech CSE",
                "start_date": "2019",
                "end_date": "2023",
                "score": "8.5 CGPA",
            }
        ],
        "certifications": [],
    }


def test_zero_hallucination_verifier_strips_fabricated_data() -> None:
    master = MasterProfile(**_sample_profile())
    hallucinated = TailoredResume(
        personal=PersonalInfo(full_name="Fake Name"),
        headline="Principal Architect",
        summary="Invented summary",
        skills=SkillCategory(
            languages=["Python", "QuantumCobol"],
            frameworks=["React", "FakeFramework99"],
        ),
        experiences=[
            WorkExperience(
                company="Fake Google Corp",
                role_title="VP of AI",
                start_date="2015-01",
                end_date="2025-01",
                bullets=["Invented $1B revenue."],
            ),
            master.experiences[0],
        ],
        projects=[
            ProjectItem(title="Fabricated Rocket App", description="Fake project"),
            master.projects[0],
        ],
    )

    verified = verify_no_hallucinations(hallucinated, master)
    assert verified.personal.full_name == "Rajat Sharma"
    assert "QuantumCobol" not in verified.skills.languages
    assert "FakeFramework99" not in verified.skills.frameworks
    assert all(e.company != "Fake Google Corp" for e in verified.experiences)
    assert all(p.title != "Fabricated Rocket App" for p in verified.projects)
    assert verified.source_mapping_verified is True


def test_career_suite_flow_pdf_isolation_and_auth(tmp_path: Path, monkeypatch) -> None:
    db_file = tmp_path / "test_career_suite.db"
    monkeypatch.setenv("CAREER_DB_PATH", str(db_file))

    client = TestClient(app)

    # 1. Save Master Profile
    prof_res = client.put("/api/profile", json=_sample_profile())
    assert prof_res.status_code == 200
    assert prof_res.json()["personal"]["full_name"] == "Rajat Sharma"

    # 2. Ingest JD & verify caching
    jd_payload = {
        "role_title": "Senior MERN & AI Developer",
        "company_name": "Net Solutions",
        "raw_text": (
            "Looking for a Senior MERN Developer with 2-4 years experience in React, Node.js, "
            "MongoDB, Python, FastAPI, and Kubernetes. Build scalable APIs."
        ),
        "url": "https://www.netsolutions.com/careers/mern-ai",
    }
    jd_res1 = client.post("/api/jds/ingest", json=jd_payload)
    assert jd_res1.status_code == 200
    jd_id = jd_res1.json()["jd_id"]
    assert jd_res1.json()["cached"] is False

    jd_res2 = client.post("/api/jds/ingest", json=jd_payload)
    assert jd_res2.status_code == 200
    assert jd_res2.json()["cached"] is True

    # 3. Explainable Match Report
    match_res = client.post("/api/match", json={"jd_id": jd_id})
    assert match_res.status_code == 200
    match_data = match_res.json()
    assert 0 <= match_data["overall_score"] <= 100
    assert "React" in match_data["matched_skills"]
    assert "Kubernetes" in match_data["missing_skills"]

    # 4. Generate Tailored Resume + Regenerate Section + Download ATS PDF
    gen_res = client.post("/api/resumes/generate", json={"jd_id": jd_id})
    assert gen_res.status_code == 200
    resume_id = gen_res.json()["id"]

    regen_res = client.post(
        f"/api/resumes/{resume_id}/regenerate-section",
        json={"section": "summary", "guidance": "Make it more concise"},
    )
    assert regen_res.status_code == 200

    pdf_res = client.get(f"/api/resumes/{resume_id}/pdf")
    assert pdf_res.status_code == 200
    assert pdf_res.headers["content-type"] == "application/pdf"
    reader = PdfReader(BytesIO(pdf_res.content))
    pdf_text = "\n".join(page.extract_text() or "" for page in reader.pages)
    assert "Rajat Sharma" in pdf_text
    assert "Mohali Tech Labs" in pdf_text
    assert "React" in pdf_text

    # 5. Truthful External Redirect -> Confirm Applied + Snapshot Isolation
    app_res = client.post(
        "/api/applications",
        json={
            "jd_id": jd_id,
            "resume_version_id": resume_id,
            "channel": "EXTERNAL_REDIRECT",
        },
    )
    assert app_res.status_code == 200
    app_data = app_res.json()
    assert app_data["status"] == "Redirected / External"
    assert app_data["applied_at"] is None
    app_id = app_data["id"]

    # Locked resume cannot be mutated after submission
    lock_err = client.post(
        f"/api/resumes/{resume_id}/regenerate-section",
        json={"section": "summary", "guidance": "Edit after submit"},
    )
    assert lock_err.status_code == 400

    # Mutate Master Profile -> submitted application snapshot remains isolated
    updated_prof = _sample_profile()
    updated_prof["personal"]["full_name"] = "Changed Name Later"
    client.put("/api/profile", json=updated_prof)

    # Confirm external submission -> Applied
    conf_res = client.post(f"/api/applications/{app_id}/confirm", json={"confirmed": True})
    assert conf_res.status_code == 200
    assert conf_res.json()["status"] == "Applied"
    assert conf_res.json()["resume_snapshot"]["personal"]["full_name"] == "Rajat Sharma"

    # 6. User Ownership / Authorization Isolation
    reg_res = client.post(
        "/api/auth/register",
        json={"email": "other@example.com", "name": "Other User", "password": "secret"},
    )
    assert reg_res.status_code == 200
    other_token = reg_res.json()["api_token"]
    headers = {"Authorization": f"Bearer {other_token}"}

    assert client.get(f"/api/resumes/{resume_id}", headers=headers).status_code == 404
    assert client.get(f"/api/applications/{app_id}", headers=headers).status_code == 404


def test_existing_cv_upload_populates_master_profile(tmp_path: Path, monkeypatch) -> None:
    db_file = tmp_path / "test_cv_upload.db"
    monkeypatch.setenv("CAREER_DB_PATH", str(db_file))
    client = TestClient(app)

    cv_text = (
        "Amanpreet Kaur\n"
        "amanpreet@example.com | +91-9812345678\n"
        "Summary\n"
        "Full Stack MERN developer building React, Node.js, MongoDB, and FastAPI apps.\n"
        "Experience\n"
        "Software Engineer\n"
        "Mohali SoftTech - 2022 - Present\n"
        "- Built React and Node.js microservices.\n"
    )
    res = client.post(
        "/api/profile/upload-cv",
        files={"file": ("amanpreet_cv.txt", cv_text.encode("utf-8"), "text/plain")},
    )
    assert res.status_code == 200
    data = res.json()
    assert data["profile"]["personal"]["full_name"] == "Amanpreet Kaur"
    assert data["profile"]["personal"]["email"] == "amanpreet@example.com"
    assert "React" in data["profile"]["skills"]["frameworks"]


def test_real_pdf_cv_roundtrip_extraction(tmp_path: Path, monkeypatch) -> None:
    from services.resume_service import generate_ats_pdf

    db_file = tmp_path / "test_pdf_roundtrip.db"
    monkeypatch.setenv("CAREER_DB_PATH", str(db_file))
    client = TestClient(app)

    prof_data = _sample_profile()
    prof_data["personal"]["portfolio_url"] = "https://rajat.dev"
    prof_data["personal"]["linkedin_url"] = "https://linkedin.com/in/rajatsharma"
    prof_data["certifications"] = [
        {"name": "AWS Certified Developer", "issuer": "Amazon", "date": "2024"}
    ]
    master = MasterProfile(**prof_data)
    pdf_bytes = generate_ats_pdf(
        TailoredResume(
            personal=master.personal,
            headline=master.headline,
            summary=master.summary,
            skills=master.skills,
            experiences=master.experiences,
            projects=master.projects,
            education=master.education,
            certifications=master.certifications,
        )
    )

    res = client.post(
        "/api/profile/upload-cv",
        files={"file": ("rajat_resume.pdf", pdf_bytes, "application/pdf")},
    )
    assert res.status_code == 200
    parsed = res.json()["profile"]
    assert parsed["personal"]["full_name"] == "Rajat Sharma"
    assert parsed["personal"]["email"] == "rajat@example.com"
    assert parsed["personal"]["location"] == "Mohali, Punjab"
    assert parsed["personal"]["portfolio_url"] == "https://rajat.dev"
    assert "React" in parsed["skills"]["frameworks"]
    assert "MongoDB" in parsed["skills"]["databases"]
    assert len(parsed["experiences"]) >= 1
    assert len(parsed["projects"]) >= 1
    assert len(parsed["education"]) >= 1
    assert len(parsed["certifications"]) >= 1


def test_vercel_entrypoint_and_tmp_db_path(monkeypatch) -> None:
    from api.index import app as vercel_app
    from db.database import get_db_path

    assert vercel_app is app
    monkeypatch.delenv("CAREER_DB_PATH", raising=False)
    monkeypatch.setenv("VERCEL", "1")
    assert get_db_path() == Path("/tmp/output/career_suite.db")


def test_company_rankings_and_levels_crud(tmp_path: Path, monkeypatch) -> None:
    db_file = tmp_path / "test_rankings.db"
    monkeypatch.setenv("CAREER_DB_PATH", str(db_file))
    client = TestClient(app)

    # Default seeded rankings load cleanly
    list_res = client.get("/api/companies/rankings")
    assert list_res.status_code == 200
    data = list_res.json()
    assert len(data["rankings"]) >= 6
    assert "Dream Company" in data["levels"]

    # Upsert custom company ranking
    put_res = client.put(
        "/api/companies/rankings",
        json={
            "company_name": "Zomato Labs",
            "company_level": "Dream Company",
            "rank_order": 1,
            "notes": "Top target",
        },
    )
    assert put_res.status_code == 200
    created_id = put_res.json()["id"]
    assert put_res.json()["company_level"] == "Dream Company"

    # Delete ranking
    del_res = client.delete(f"/api/companies/rankings/{created_id}")
    assert del_res.status_code == 200
    assert del_res.json()["deleted"] is True


def test_cv_maker_templates_ats_proofread_enhance_and_docx(tmp_path: Path, monkeypatch) -> None:
    db_file = tmp_path / "test_cv_maker.db"
    monkeypatch.setenv("CAREER_DB_PATH", str(db_file))
    client = TestClient(app)

    # 1. All 10 ATS templates returned
    tpl_res = client.get("/api/cv/templates")
    assert tpl_res.status_code == 200
    templates = tpl_res.json()["templates"]
    assert len(templates) == 10
    assert {t["id"] for t in templates} >= {"harvard_classic", "faang_minimalist", "graduate_fresher"}

    # 2. ATS score with missing keyword, weak bullet, and typo
    prof = _sample_profile()
    prof["summary"] = "Full stack developer working on teh MERN stack."
    prof["experiences"][0]["bullets"] = ["Worked on backend APIs"]
    prof["experiences"][0]["current"] = False
    prof["experiences"][0]["end_date"] = "2024-05"

    ats_res = client.post(
        "/api/cv/ats-score",
        json={
            "profile": prof,
            "jd_text": "Looking for a React, Node.js, MongoDB, Docker, and Kubernetes engineer.",
            "template_id": "harvard_classic",
        },
    )
    assert ats_res.status_code == 200
    ats = ats_res.json()
    assert 0 <= ats["overall_score"] <= 100
    assert "keyword_skill_score" in ats
    assert "impact_action_score" in ats
    assert "formatting_readability_score" in ats
    assert "grammar_completeness_score" in ats
    assert any(k.lower() == "kubernetes" for k in ats["missing_keywords"])
    assert len(ats["weak_bullets"]) >= 1
    assert len(ats["spelling_issues"]) >= 1

    # 3. Proofread & Fix All Errors
    pr_res = client.post("/api/cv/proofread", json={"profile": prof, "apply_fixes": True})
    assert pr_res.status_code == 200
    pr = pr_res.json()
    assert len(pr["issues"]) >= 1
    assert "the" in pr["corrected_profile"]["summary"].lower()
    assert "teh" not in pr["corrected_profile"]["summary"].lower()

    # 4. Enhance with AI (zero hallucination)
    enh_res = client.post(
        "/api/cv/enhance",
        json={
            "profile": pr["corrected_profile"],
            "jd_text": "React Node.js MongoDB FastAPI",
            "section": "tailor_all",
        },
    )
    assert enh_res.status_code == 200
    enhanced = enh_res.json()
    assert enhanced["experiences"][0]["company"] == prof["experiences"][0]["company"]

    # 5. Save profile, ingest JD, generate resume, export template PDF & DOCX
    client.put("/api/profile", json=enhanced)
    jd_res = client.post(
        "/api/jds/ingest",
        json={
            "raw_text": "Hiring Full Stack Engineer with React, Node.js, MongoDB, and FastAPI.",
            "role_title": "Full Stack Engineer",
            "company_name": "TestCorp",
        },
    )
    assert jd_res.status_code == 200
    jd_id = jd_res.json()["jd_id"]

    gen_res = client.post("/api/resumes/generate", json={"jd_id": jd_id})
    assert gen_res.status_code == 200
    resume_id = gen_res.json()["id"]

    pdf_res = client.get(f"/api/resumes/{resume_id}/pdf?template=harvard_classic&accent=%231e40af")
    assert pdf_res.status_code == 200
    assert pdf_res.content[:4] == b"%PDF"

    docx_res = client.get(f"/api/resumes/{resume_id}/docx?template=harvard_classic")
    assert docx_res.status_code == 200
    assert docx_res.content[:2] == b"PK"
