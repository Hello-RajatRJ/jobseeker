"""Strict Pydantic schemas for Master Profile, Parsed JD, Matching, Resumes, and Applications."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field


class PersonalInfo(BaseModel):
    full_name: str = ""
    email: str = ""
    phone: str = ""
    location: str = ""
    portfolio_url: str = ""
    github_url: str = ""
    linkedin_url: str = ""
    custom_links: list[str] = Field(default_factory=list)


class WorkExperience(BaseModel):
    company: str
    role_title: str
    location: str = ""
    start_date: str = ""
    end_date: str = ""
    current: bool = False
    bullets: list[str] = Field(default_factory=list)


class SkillCategory(BaseModel):
    languages: list[str] = Field(default_factory=list)
    frameworks: list[str] = Field(default_factory=list)
    databases: list[str] = Field(default_factory=list)
    cloud_devops: list[str] = Field(default_factory=list)
    tools: list[str] = Field(default_factory=list)
    soft_skills: list[str] = Field(default_factory=list)


class ProjectItem(BaseModel):
    title: str
    tech_stack: list[str] = Field(default_factory=list)
    live_url: str = ""
    repo_url: str = ""
    description: str = ""
    bullets: list[str] = Field(default_factory=list)


class EducationItem(BaseModel):
    institution: str
    degree: str
    start_date: str = ""
    end_date: str = ""
    score: str = ""


class CertificationItem(BaseModel):
    name: str
    issuer: str = ""
    date: str = ""
    credential_id: str = ""


class MasterProfile(BaseModel):
    """Single source of truth for a candidate's verified career history."""

    personal: PersonalInfo = Field(default_factory=PersonalInfo)
    headline: str = ""
    summary: str = ""
    experiences: list[WorkExperience] = Field(default_factory=list)
    skills: SkillCategory = Field(default_factory=SkillCategory)
    projects: list[ProjectItem] = Field(default_factory=list)
    education: list[EducationItem] = Field(default_factory=list)
    certifications: list[CertificationItem] = Field(default_factory=list)

    def all_verified_skills(self) -> list[str]:
        """Return deduplicated list of all verified skills across categories and projects."""
        raw = [
            *self.skills.languages,
            *self.skills.frameworks,
            *self.skills.databases,
            *self.skills.cloud_devops,
            *self.skills.tools,
            *self.skills.soft_skills,
            *[t for proj in self.projects for t in proj.tech_stack],
        ]
        seen: set[str] = set()
        result: list[str] = []
        for s in raw:
            clean = s.strip()
            if clean and clean.lower() not in seen:
                seen.add(clean.lower())
                result.append(clean)
        return result


class JDIngestRequest(BaseModel):
    raw_text: str = ""
    url: str = ""
    role_title: str = ""
    company_name: str = ""


class ParsedJD(BaseModel):
    """Structured representation of a parsed Job Description."""

    jd_id: str = ""
    role_title: str = "Software Engineer"
    company_name: str = "Unknown Company"
    seniority_level: str = "Mid-Level"
    required_years: float = 0.0
    mandatory_skills: list[str] = Field(default_factory=list)
    preferred_skills: list[str] = Field(default_factory=list)
    responsibilities: list[str] = Field(default_factory=list)
    qualifications: list[str] = Field(default_factory=list)
    ats_keywords: list[str] = Field(default_factory=list)
    ideal_candidate_summary: str = ""
    source_url: str = ""
    cached: bool = False


class EvidenceItem(BaseModel):
    requirement: str
    matched_source: str
    evidence_detail: str


class MatchReport(BaseModel):
    """Explainable, evidence-backed matching breakdown."""

    overall_score: int = Field(ge=0, le=100)
    skill_match_score: int = Field(ge=0, le=100)
    experience_match_score: int = Field(ge=0, le=100)
    project_relevance_score: int = Field(ge=0, le=100)
    matched_skills: list[str] = Field(default_factory=list)
    missing_skills: list[str] = Field(default_factory=list)
    evidence_map: list[EvidenceItem] = Field(default_factory=list)
    recommendations: list[str] = Field(default_factory=list)


class TailoredResume(BaseModel):
    """ATS-friendly tailored resume JSON strictly derived from MasterProfile."""

    personal: PersonalInfo
    headline: str = ""
    summary: str = ""
    skills: SkillCategory = Field(default_factory=SkillCategory)
    experiences: list[WorkExperience] = Field(default_factory=list)
    projects: list[ProjectItem] = Field(default_factory=list)
    education: list[EducationItem] = Field(default_factory=list)
    certifications: list[CertificationItem] = Field(default_factory=list)
    ats_keywords_used: list[str] = Field(default_factory=list)
    source_mapping_verified: bool = True


class ResumeGenerateRequest(BaseModel):
    jd_id: str
    title: str = ""


class ResumeUpdateRequest(BaseModel):
    resume: TailoredResume


class RegenerateSectionRequest(BaseModel):
    section: Literal["summary", "experience_bullet", "project_description", "skills"]
    item_index: int = 0
    bullet_index: int = 0
    guidance: str = ""


class ATSScoreRequest(BaseModel):
    profile: MasterProfile
    jd_text: str = ""
    template_id: str = "faang_minimalist"


class ProofreadIssue(BaseModel):
    field: str
    original: str
    suggestion: str
    reason: str


class ATSScoreBreakdown(BaseModel):
    overall_score: int = Field(ge=0, le=100)
    keyword_skill_score: int = Field(ge=0, le=100)
    impact_action_score: int = Field(ge=0, le=100)
    formatting_readability_score: int = Field(ge=0, le=100)
    grammar_completeness_score: int = Field(ge=0, le=100)
    matched_keywords: list[str] = Field(default_factory=list)
    missing_keywords: list[str] = Field(default_factory=list)
    weak_bullets: list[str] = Field(default_factory=list)
    spelling_issues: list[ProofreadIssue] = Field(default_factory=list)
    checklist: list[str] = Field(default_factory=list)


class ProofreadRequest(BaseModel):
    profile: MasterProfile
    apply_fixes: bool = False


class ProofreadResponse(BaseModel):
    issues: list[ProofreadIssue] = Field(default_factory=list)
    corrected_profile: MasterProfile
    fixed_count: int = 0


class CVEnhanceRequest(BaseModel):
    profile: MasterProfile
    jd_text: str = ""
    section: Literal["summary", "experience_bullet", "project_description", "tailor_all"] = "tailor_all"
    item_index: int = 0
    bullet_index: int = 0
    guidance: str = ""


ApplicationChannel = Literal["NATIVE", "ATS_API", "EXTERNAL_REDIRECT"]
ApplicationStatus = Literal[
    "Draft",
    "Resume Generated",
    "Ready to Apply",
    "Redirected / External",
    "Applied",
    "Under Review",
    "Interview Scheduled",
    "Rejected",
    "Selected",
]


class ApplicationCreateRequest(BaseModel):
    jd_id: str
    resume_version_id: str
    company_name: str = ""
    role_title: str = ""
    apply_url: str = ""
    channel: ApplicationChannel = "EXTERNAL_REDIRECT"
    ats_provider: str = ""


class ApplicationConfirmRequest(BaseModel):
    confirmed: bool = True
    external_reference: str = ""
    notes: str = ""


class ApplicationStatusUpdateRequest(BaseModel):
    status: ApplicationStatus
    notes: str = ""
