"""Explainable, evidence-backed matching and scoring engine."""

from __future__ import annotations

import re
from datetime import date

from services.schemas import EvidenceItem, MasterProfile, MatchReport, ParsedJD

# Semantic/synonym normalization map for tech skills
SKILL_SYNONYMS: dict[str, set[str]] = {
    "react": {"react", "reactjs", "react.js"},
    "node.js": {"node", "nodejs", "node.js"},
    "next.js": {"next", "nextjs", "next.js"},
    "vue.js": {"vue", "vuejs", "vue.js"},
    "postgresql": {"postgres", "postgresql", "psql"},
    "mongodb": {"mongo", "mongodb"},
    "kubernetes": {"k8s", "kubernetes"},
    "javascript": {"js", "javascript", "es6"},
    "typescript": {"ts", "typescript"},
    "aws": {"aws", "amazon web services"},
    "agentic ai": {"agentic ai", "ai agent", "ai agents", "autonomous agents"},
    "workflow automation": {"workflow automation", "ai automation", "n8n", "zapier", "make.com"},
    "full stack": {"full stack", "fullstack", "full-stack", "mern", "mean"},
}


def _canonical_skill(skill: str) -> str:
    low = skill.strip().lower()
    for canonical, aliases in SKILL_SYNONYMS.items():
        if low in aliases or low == canonical:
            return canonical
    return low


def _estimate_experience_years(profile: MasterProfile) -> float:
    """Estimate total years of work experience from verified MasterProfile dates."""
    if not profile.experiences:
        return 0.0

    total_months = 0
    current_year = date.today().year
    current_month = date.today().month

    for exp in profile.experiences:
        start_nums = [int(x) for x in re.findall(r"\b(20\d{2}|19\d{2})\b", exp.start_date)]
        if not start_nums:
            total_months += 12  # conservative fallback if year isn't formatted
            continue
        sy = start_nums[0]
        if exp.current or "present" in exp.end_date.lower():
            ey, em = current_year, current_month
        else:
            end_nums = [int(x) for x in re.findall(r"\b(20\d{2}|19\d{2})\b", exp.end_date)]
            ey = end_nums[0] if end_nums else sy
            em = 6
        months = max(1, (ey - sy) * 12 + (em - 1))
        total_months += months

    return round(total_months / 12.0, 1)


def compute_match_report(profile: MasterProfile, jd: ParsedJD) -> MatchReport:
    """Compute a transparent, evidence-backed 0-100 match report."""
    verified_skills = profile.all_verified_skills()
    verified_canonical = {_canonical_skill(s): s for s in verified_skills}

    # Expand MERN/MEAN into component signals if present in verified skills
    if "mern" in verified_canonical:
        for comp in ("mongodb", "express", "react", "node.js"):
            verified_canonical.setdefault(_canonical_skill(comp), f"{comp} (via MERN)")
    if "mean" in verified_canonical:
        for comp in ("mongodb", "express", "angular", "node.js"):
            verified_canonical.setdefault(_canonical_skill(comp), f"{comp} (via MEAN)")

    matched_skills: list[str] = []
    missing_skills: list[str] = []

    weighted_total = 0.0
    weighted_hits = 0.0

    for skill in jd.mandatory_skills:
        weighted_total += 2.0
        canon = _canonical_skill(skill)
        if canon in verified_canonical:
            weighted_hits += 2.0
            if skill not in matched_skills:
                matched_skills.append(skill)
        else:
            if skill not in missing_skills:
                missing_skills.append(skill)

    for skill in jd.preferred_skills:
        weighted_total += 1.0
        canon = _canonical_skill(skill)
        if canon in verified_canonical:
            weighted_hits += 1.0
            if skill not in matched_skills:
                matched_skills.append(skill)
        else:
            if skill not in missing_skills:
                missing_skills.append(skill)

    if weighted_total == 0:
        skill_score = 75 if verified_skills else 0
    else:
        skill_score = round((weighted_hits / weighted_total) * 100)

    # Experience match
    candidate_years = _estimate_experience_years(profile)
    if jd.required_years <= 0:
        exp_score = 90 if profile.experiences else 60
    elif candidate_years >= jd.required_years:
        exp_score = 100
    else:
        exp_score = max(20, round((candidate_years / jd.required_years) * 100))

    # Project & Role Relevance mapping
    evidence_map: list[EvidenceItem] = []
    for exp in profile.experiences:
        exp_text = f"{exp.role_title} {' '.join(exp.bullets)}".lower()
        hits = [s for s in (jd.mandatory_skills + jd.preferred_skills) if s.lower() in exp_text]
        if hits:
            evidence_map.append(
                EvidenceItem(
                    requirement=", ".join(hits[:4]),
                    matched_source=f"Experience: {exp.role_title} @ {exp.company}",
                    evidence_detail=(exp.bullets[0] if exp.bullets else exp.role_title)[:180],
                )
            )

    for proj in profile.projects:
        proj_text = f"{proj.title} {' '.join(proj.tech_stack)} {proj.description} {' '.join(proj.bullets)}".lower()
        hits = [s for s in (jd.mandatory_skills + jd.preferred_skills) if s.lower() in proj_text]
        if hits:
            evidence_map.append(
                EvidenceItem(
                    requirement=", ".join(hits[:4]),
                    matched_source=f"Project: {proj.title}",
                    evidence_detail=(proj.bullets[0] if proj.bullets else proj.description)[:180],
                )
            )

    total_reqs = max(1, len(jd.mandatory_skills))
    covered_reqs = len({s.lower() for item in evidence_map for s in item.requirement.split(", ")})
    project_score = min(100, round((covered_reqs / total_reqs) * 100)) if (profile.experiences or profile.projects) else 0
    if evidence_map and project_score < 50:
        project_score = 55

    overall_score = round((skill_score * 0.50) + (exp_score * 0.25) + (project_score * 0.25))

    recommendations: list[str] = []
    if missing_skills:
        recommendations.append(
            f"Missing JD skills not in Master Profile: {', '.join(missing_skills[:5])}. "
            "Only add these if you have genuine, verified experience."
        )
    if evidence_map:
        top_ev = evidence_map[0]
        recommendations.append(
            f"Lead with {top_ev.matched_source} to directly prove {top_ev.requirement}."
        )
    if jd.required_years > candidate_years and jd.required_years > 0:
        recommendations.append(
            f"JD asks for {jd.required_years:g} yrs vs {candidate_years:g} yrs in profile — emphasize high-impact project delivery."
        )
    if not recommendations:
        recommendations.append("Strong alignment across skills, experience, and projects.")

    return MatchReport(
        overall_score=overall_score,
        skill_match_score=skill_score,
        experience_match_score=exp_score,
        project_relevance_score=project_score,
        matched_skills=matched_skills,
        missing_skills=missing_skills,
        evidence_map=evidence_map,
        recommendations=recommendations,
    )
