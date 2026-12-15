"""FastAPI routes for Master Profile, JD Analysis, Matching, Resume Studio, and Applications."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, File, HTTPException, Query, UploadFile
from fastapi.responses import Response
from pydantic import BaseModel

from db.database import create_user, get_current_user_id
from services.application_service import (
    confirm_external_application,
    get_application,
    list_applications,
    submit_application,
    update_application_status,
)
from services.company_service import (
    COMPANY_LEVELS,
    CompanyRankingRequest,
    delete_company_ranking,
    list_company_rankings,
    upsert_company_ranking,
)
from services.ats_engine import compute_ats_score, proofread_profile
from services.cv_parser import extract_text_from_upload, parse_cv_to_master_profile
from services.jd_service import get_parsed_jd, ingest_and_parse_jd
from services.matching_service import compute_match_report
from services.resume_service import (
    CV_TEMPLATES,
    enhance_cv_with_ai,
    generate_and_save_resume,
    generate_ats_docx,
    generate_ats_pdf,
    get_master_profile,
    get_resume_version,
    regenerate_resume_section,
    save_master_profile,
    update_resume_version,
)
from services.schemas import (
    ApplicationConfirmRequest,
    ApplicationCreateRequest,
    ApplicationStatusUpdateRequest,
    ATSScoreBreakdown,
    ATSScoreRequest,
    CVEnhanceRequest,
    JDIngestRequest,
    MasterProfile,
    MatchReport,
    ParsedJD,
    ProofreadRequest,
    ProofreadResponse,
    RegenerateSectionRequest,
    ResumeGenerateRequest,
    ResumeUpdateRequest,
    TailoredResume,
)

router = APIRouter(prefix="/api", tags=["Career Suite"])


class RegisterRequest(BaseModel):
    email: str
    name: str
    password: str


class MatchRequest(BaseModel):
    jd_id: str


@router.post("/auth/register")
async def register_user(req: RegisterRequest) -> dict[str, str]:
    """Create a user account and return an API token."""
    try:
        return create_user(req.email, req.name, req.password)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/profile", response_model=MasterProfile)
async def read_profile(user_id: str = Depends(get_current_user_id)) -> MasterProfile:
    """Get the authenticated user's Master Profile."""
    return get_master_profile(user_id)


@router.put("/profile", response_model=MasterProfile)
async def write_profile(
    profile: MasterProfile,
    user_id: str = Depends(get_current_user_id),
) -> MasterProfile:
    """Create or update the authenticated user's Master Profile."""
    return save_master_profile(user_id, profile)


@router.post("/profile/upload-cv")
async def upload_existing_cv(
    file: UploadFile = File(...),
    user_id: str = Depends(get_current_user_id),
) -> dict[str, Any]:
    """Parse an uploaded PDF, DOCX, or TXT CV and populate the user's Master Profile."""
    content = await file.read()
    try:
        raw_text = extract_text_from_upload(file.filename or "resume.pdf", content)
        parsed_profile = await parse_cv_to_master_profile(raw_text)
        saved = save_master_profile(user_id, parsed_profile)
        return {
            "filename": file.filename,
            "extracted_chars": len(raw_text),
            "profile": saved.model_dump(),
        }
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/jds/ingest", response_model=ParsedJD)
async def ingest_jd(
    req: JDIngestRequest,
    user_id: str = Depends(get_current_user_id),
) -> ParsedJD:
    """Ingest and parse a JD from raw text or an external URL (cached)."""
    try:
        return await ingest_and_parse_jd(req)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/jds/{jd_id}", response_model=ParsedJD)
async def read_jd(
    jd_id: str,
    user_id: str = Depends(get_current_user_id),
) -> ParsedJD:
    """Fetch a parsed JD by ID."""
    jd = get_parsed_jd(jd_id)
    if jd is None:
        raise HTTPException(status_code=404, detail="Parsed JD not found.")
    return jd


@router.post("/match", response_model=MatchReport)
async def match_profile_to_jd(
    req: MatchRequest,
    user_id: str = Depends(get_current_user_id),
) -> MatchReport:
    """Compute an explainable, evidence-backed match report for the user's Master Profile."""
    jd = get_parsed_jd(req.jd_id)
    if jd is None:
        raise HTTPException(status_code=404, detail="Parsed JD not found.")
    profile = get_master_profile(user_id)
    return compute_match_report(profile, jd)


@router.post("/resumes/generate")
async def generate_resume(
    req: ResumeGenerateRequest,
    user_id: str = Depends(get_current_user_id),
) -> dict[str, Any]:
    """Generate a tailored, zero-hallucination resume version for a JD."""
    try:
        return await generate_and_save_resume(user_id, req.jd_id, req.title)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/resumes/{resume_id}")
async def read_resume(
    resume_id: str,
    user_id: str = Depends(get_current_user_id),
) -> dict[str, Any]:
    """Fetch a resume version (enforcing user ownership)."""
    rec = get_resume_version(user_id, resume_id)
    if rec is None:
        raise HTTPException(status_code=404, detail="Resume version not found.")
    return rec


@router.put("/resumes/{resume_id}")
async def edit_resume(
    resume_id: str,
    req: ResumeUpdateRequest,
    user_id: str = Depends(get_current_user_id),
) -> dict[str, Any]:
    """Update an unlocked resume version with factual integrity checks."""
    try:
        return update_resume_version(user_id, resume_id, req.resume)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/resumes/{resume_id}/regenerate-section")
async def regenerate_section(
    resume_id: str,
    req: RegenerateSectionRequest,
    user_id: str = Depends(get_current_user_id),
) -> dict[str, Any]:
    """Regenerate a single resume section with optional user guidance."""
    try:
        return await regenerate_resume_section(user_id, resume_id, req)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/resumes/{resume_id}/pdf")
async def download_resume_pdf(
    resume_id: str,
    template: str = Query(default="faang_minimalist"),
    accent: str = Query(default="#0f172a"),
    user_id: str = Depends(get_current_user_id),
) -> Response:
    """Render and download an ATS-parseable single-column PDF for a resume version."""
    rec = get_resume_version(user_id, resume_id)
    if rec is None:
        raise HTTPException(status_code=404, detail="Resume version not found.")
    resume = TailoredResume(**rec["resume"])
    pdf_bytes = generate_ats_pdf(resume, template_id=template, accent_color=accent)
    safe_name = (resume.personal.full_name or "resume").replace(" ", "_")
    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={"Content-Disposition": f'attachment; filename="{safe_name}_{resume_id}.pdf"'},
    )


@router.get("/resumes/{resume_id}/docx")
async def download_resume_docx(
    resume_id: str,
    template: str = Query(default="faang_minimalist"),
    user_id: str = Depends(get_current_user_id),
) -> Response:
    """Render and download an editable ATS-safe .docx file for a resume version."""
    rec = get_resume_version(user_id, resume_id)
    if rec is None:
        raise HTTPException(status_code=404, detail="Resume version not found.")
    resume = TailoredResume(**rec["resume"])
    docx_bytes = generate_ats_docx(resume, template_id=template)
    safe_name = (resume.personal.full_name or "resume").replace(" ", "_")
    return Response(
        content=docx_bytes,
        media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        headers={"Content-Disposition": f'attachment; filename="{safe_name}_{resume_id}.docx"'},
    )


@router.post("/applications")
async def create_application(
    req: ApplicationCreateRequest,
    user_id: str = Depends(get_current_user_id),
) -> dict[str, Any]:
    """Submit or initiate an application (NATIVE, ATS_API, or EXTERNAL_REDIRECT)."""
    try:
        return await submit_application(user_id, req)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/applications/{app_id}/confirm")
async def confirm_application(
    app_id: str,
    req: ApplicationConfirmRequest,
    user_id: str = Depends(get_current_user_id),
) -> dict[str, Any]:
    """Confirm or cancel an external redirect submission."""
    try:
        return confirm_external_application(user_id, app_id, req)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.patch("/applications/{app_id}/status")
async def patch_application_status(
    app_id: str,
    req: ApplicationStatusUpdateRequest,
    user_id: str = Depends(get_current_user_id),
) -> dict[str, Any]:
    """Update an application's tracking status."""
    try:
        return update_application_status(user_id, app_id, req)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/applications")
async def get_applications(
    status: str | None = Query(default=None),
    user_id: str = Depends(get_current_user_id),
) -> dict[str, Any]:
    """List all applications owned by the authenticated user."""
    apps = list_applications(user_id, status_filter=status)
    return {"applications": apps, "total": len(apps)}


@router.get("/applications/{app_id}")
async def read_application(
    app_id: str,
    user_id: str = Depends(get_current_user_id),
) -> dict[str, Any]:
    """Get a single application with its immutable JD & resume snapshots."""
    rec = get_application(user_id, app_id)
    if rec is None:
        raise HTTPException(status_code=404, detail="Application not found.")
    return rec


@router.get("/companies/rankings")
async def get_company_rankings(
    user_id: str = Depends(get_current_user_id),
) -> dict[str, Any]:
    """List managed company rankings and levels for the authenticated user."""
    rankings = list_company_rankings(user_id)
    return {"rankings": rankings, "levels": list(COMPANY_LEVELS)}


@router.put("/companies/rankings")
async def save_company_ranking(
    req: CompanyRankingRequest,
    user_id: str = Depends(get_current_user_id),
) -> dict[str, Any]:
    """Create or update a company ranking and level."""
    try:
        return upsert_company_ranking(user_id, req)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.delete("/companies/rankings/{ranking_id}")
async def remove_company_ranking(
    ranking_id: str,
    user_id: str = Depends(get_current_user_id),
) -> dict[str, Any]:
    """Delete a company ranking entry."""
    deleted = delete_company_ranking(user_id, ranking_id)
    if not deleted:
        raise HTTPException(status_code=404, detail="Company ranking not found.")
    return {"deleted": True, "id": ranking_id}


@router.get("/cv/templates")
async def list_cv_templates(
    user_id: str = Depends(get_current_user_id),
) -> dict[str, Any]:
    """Return the 10 recruiter-approved ATS CV templates."""
    return {"templates": list(CV_TEMPLATES.values())}


@router.post("/cv/ats-score", response_model=ATSScoreBreakdown)
async def score_cv_ats(
    req: ATSScoreRequest,
    user_id: str = Depends(get_current_user_id),
) -> ATSScoreBreakdown:
    """Compute live 4-part hybrid ATS Compatibility & JD Match score (0-100)."""
    profile = req.profile or get_master_profile(user_id)
    return compute_ats_score(profile, jd_text=req.jd_text, template_id=req.template_id)


@router.post("/cv/enhance", response_model=MasterProfile)
async def enhance_cv_section_or_full(
    req: CVEnhanceRequest,
    user_id: str = Depends(get_current_user_id),
) -> MasterProfile:
    """Enhance a single CV section or tailor the entire CV to the JD without hallucination."""
    try:
        return await enhance_cv_with_ai(req)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/cv/proofread", response_model=ProofreadResponse)
async def proofread_cv(
    req: ProofreadRequest,
    user_id: str = Depends(get_current_user_id),
) -> ProofreadResponse:
    """Run AI/deterministic spell-check, tense, and grammar guardian on the profile."""
    profile = req.profile or get_master_profile(user_id)
    return await proofread_profile(profile, apply_fixes=req.apply_fixes)
