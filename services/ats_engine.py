"""Hybrid ATS Compatibility & JD Match Scoring Engine + Spell-Check & Grammar Guardian."""

from __future__ import annotations

import re

from services.jd_service import _deterministic_parse_jd
from services.llm_client import call_llm_json
from services.matching_service import _canonical_skill
from services.schemas import (
    ATSScoreBreakdown,
    MasterProfile,
    ParsedJD,
    ProofreadIssue,
    ProofreadResponse,
)

METRIC_REGEX = re.compile(
    r"(\d+(?:\.\d+)?\s*%|\$\s*\d[\d,]*(?:\.\d+)?[kKmMbB]?|\b\d+[xX]\b|\b\d{2,}\+?\s*(?:users?|clients?|requests?|ms|hrs?|hours?|days?|tickets?|endpoints?|pipelines?))",
    re.IGNORECASE,
)

STRONG_VERBS: tuple[str, ...] = (
    "accelerated", "architected", "automated", "built", "created", "delivered", "deployed",
    "designed", "developed", "drove", "engineered", "enhanced", "established", "executed",
    "implemented", "improved", "increased", "integrated", "launched", "led", "migrated",
    "optimized", "orchestrated", "reduced", "refactored", "scaled", "spearheaded", "streamlined",
)

WEAK_PHRASES: tuple[str, ...] = (
    "responsible for",
    "worked on",
    "helped with",
    "assisted with",
    "tasked with",
    "duties included",
    "was part of",
    "did ",
)

COMMON_TYPOS: dict[str, str] = {
    "teh": "the",
    "recieve": "receive",
    "seperate": "separate",
    "managment": "management",
    "experiance": "experience",
    "developement": "development",
    "devlopment": "development",
    "responsiblity": "responsibility",
    "responsibilities": "responsibilities",
    "succesfully": "successfully",
    "sucessfully": "successfully",
    "perfomance": "performance",
    "databse": "database",
    "javscript": "JavaScript",
    "pyhton": "Python",
    "reacct": "React",
    "framewrok": "framework",
    "architecure": "architecture",
    "enviroment": "environment",
    "independant": "independent",
    "occured": "occurred",
    "untill": "until",
    "implmented": "implemented",
    "optmized": "optimized",
    "maintianed": "maintained",
    "collabrated": "collaborated",
}

PAST_TENSE_MAP: dict[str, str] = {
    "build": "Built",
    "manage": "Managed",
    "lead": "Led",
    "develop": "Developed",
    "design": "Designed",
    "create": "Created",
    "implement": "Implemented",
    "optimize": "Optimized",
    "deploy": "Deployed",
    "integrate": "Integrated",
    "automate": "Automated",
    "maintain": "Maintained",
    "working": "Worked",
    "building": "Built",
    "developing": "Developed",
    "managing": "Managed",
}


def _check_text_issues(text: str, field_name: str, check_past_tense: bool = False) -> tuple[list[ProofreadIssue], str]:
    """Detect spelling typos, double spaces, and tense inconsistencies in a single text field."""
    if not text or not text.strip():
        return [], text

    issues: list[ProofreadIssue] = []
    fixed = text

    # 1. Double spaces
    if "  " in fixed:
        issues.append(
            ProofreadIssue(
                field=field_name,
                original="Multiple consecutive spaces",
                suggestion="Single space",
                reason="Clean whitespace formatting",
            )
        )
        fixed = re.sub(r" {2,}", " ", fixed).strip()

    # 2. Common typos (word-boundary aware)
    for bad, good in COMMON_TYPOS.items():
        pat = re.compile(rf"\b{re.escape(bad)}\b", re.IGNORECASE)
        if pat.search(fixed):
            issues.append(
                ProofreadIssue(
                    field=field_name,
                    original=bad,
                    suggestion=good,
                    reason=f"Spelling typo: '{bad}' -> '{good}'",
                )
            )
            fixed = pat.sub(good, fixed)

    # 3. Past-role tense consistency (present/gerund starting verb -> past tense)
    if check_past_tense:
        first_word_m = re.match(r"^([A-Za-z]+)\b", fixed.strip())
        if first_word_m:
            fw = first_word_m.group(1)
            fw_low = fw.lower()
            if fw_low in PAST_TENSE_MAP:
                replacement = PAST_TENSE_MAP[fw_low]
                issues.append(
                    ProofreadIssue(
                        field=field_name,
                        original=fw,
                        suggestion=replacement,
                        reason=f"Use past tense '{replacement}' for previous role",
                    )
                )
                fixed = re.sub(rf"^{re.escape(fw)}\b", replacement, fixed.strip(), count=1)

    return issues, fixed


def deterministic_proofread(profile: MasterProfile) -> ProofreadResponse:
    """Run deterministic spell-check and tense guardian across all MasterProfile fields."""
    corrected = profile.model_copy(deep=True)
    all_issues: list[ProofreadIssue] = []

    sum_issues, fixed_sum = _check_text_issues(corrected.summary, "Summary")
    all_issues.extend(sum_issues)
    corrected.summary = fixed_sum

    head_issues, fixed_head = _check_text_issues(corrected.headline, "Headline")
    all_issues.extend(head_issues)
    corrected.headline = fixed_head

    for exp_idx, exp in enumerate(corrected.experiences):
        is_past_role = not exp.current and "present" not in exp.end_date.lower()
        new_bullets: list[str] = []
        for b_idx, bullet in enumerate(exp.bullets):
            b_issues, fixed_b = _check_text_issues(
                bullet,
                f"Experience {exp_idx + 1} Bullet {b_idx + 1}",
                check_past_tense=is_past_role,
            )
            all_issues.extend(b_issues)
            new_bullets.append(fixed_b)
        exp.bullets = new_bullets

    for p_idx, proj in enumerate(corrected.projects):
        d_issues, fixed_desc = _check_text_issues(proj.description, f"Project {p_idx + 1} Description")
        all_issues.extend(d_issues)
        proj.description = fixed_desc

        new_pb: list[str] = []
        for b_idx, bullet in enumerate(proj.bullets):
            b_issues, fixed_b = _check_text_issues(bullet, f"Project {p_idx + 1} Bullet {b_idx + 1}")
            all_issues.extend(b_issues)
            new_pb.append(fixed_b)
        proj.bullets = new_pb

    return ProofreadResponse(
        issues=all_issues,
        corrected_profile=corrected,
        fixed_count=len(all_issues),
    )


async def proofread_profile(profile: MasterProfile, apply_fixes: bool = False) -> ProofreadResponse:
    """Proofread profile using deterministic guardian (+ optional LLM polish)."""
    det_result = deterministic_proofread(profile)
    if not apply_fixes:
        return det_result

    llm_data = await call_llm_json(
        "Fix ONLY spelling, grammar, and verb tense inconsistencies in this MasterProfile JSON "
        "without inventing any new skills, employers, dates, or metrics. "
        f"Return JSON with key 'corrected_profile' matching the input schema.\n\n{det_result.corrected_profile.model_dump_json()}"
    )
    if llm_data and isinstance(llm_data.get("corrected_profile"), dict):
        try:
            llm_prof = MasterProfile(**llm_data["corrected_profile"])
            # Preserve personal/dates verbatim from input
            llm_prof.personal = profile.personal
            return ProofreadResponse(
                issues=det_result.issues,
                corrected_profile=llm_prof,
                fixed_count=max(len(det_result.issues), 1),
            )
        except Exception:
            pass

    return det_result


def compute_ats_score(
    profile: MasterProfile,
    jd_text: str = "",
    template_id: str = "faang_minimalist",
) -> ATSScoreBreakdown:
    """Compute 4-part hybrid ATS compatibility & JD match score (0-100%)."""
    # 1. Keyword & Skill Match (40%)
    verified_skills = profile.all_verified_skills()
    verified_canon = {_canonical_skill(s): s for s in verified_skills}
    profile_full_text = (
        f"{profile.headline} {profile.summary} {' '.join(verified_skills)} "
        + " ".join(f"{e.role_title} {' '.join(e.bullets)}" for e in profile.experiences)
        + " ".join(f"{p.title} {p.description} {' '.join(p.bullets)}" for p in profile.projects)
    ).lower()

    matched_keywords: list[str] = []
    missing_keywords: list[str] = []

    if jd_text.strip():
        parsed_jd: ParsedJD = _deterministic_parse_jd(jd_text)
        target_kws = list(dict.fromkeys(parsed_jd.mandatory_skills + parsed_jd.preferred_skills))
        if target_kws:
            for kw in target_kws:
                canon = _canonical_skill(kw)
                if canon in verified_canon or kw.lower() in profile_full_text:
                    matched_keywords.append(kw)
                else:
                    missing_keywords.append(kw)
            keyword_score = round((len(matched_keywords) / len(target_kws)) * 100)
        else:
            keyword_score = 78 if verified_skills else 30
    else:
        matched_keywords = verified_skills[:10]
        keyword_score = min(100, len(verified_skills) * 10) if verified_skills else 0

    # 2. Impact & Actionability (25%)
    all_bullets = [b for e in profile.experiences for b in e.bullets if b.strip()] + [
        b for p in profile.projects for b in p.bullets if b.strip()
    ]
    weak_bullets: list[str] = []
    if all_bullets:
        quantified_hits = 0
        strong_verb_hits = 0
        for b in all_bullets:
            low = b.lower().strip()
            if METRIC_REGEX.search(b):
                quantified_hits += 1
            first_word = low.split()[0].strip(".,;:-") if low.split() else ""
            if first_word in STRONG_VERBS:
                strong_verb_hits += 1
            if any(wp in low for wp in WEAK_PHRASES) or (not METRIC_REGEX.search(b) and first_word not in STRONG_VERBS):
                weak_bullets.append(b[:110])

        metric_ratio = quantified_hits / len(all_bullets)
        verb_ratio = strong_verb_hits / len(all_bullets)
        impact_score = min(100, round((metric_ratio * 55) + (verb_ratio * 45)))
        if impact_score < 35 and len(all_bullets) > 0:
            impact_score = max(impact_score, 35)
    else:
        impact_score = 20 if profile.summary.strip() else 0

    # 3. Formatting & Parser Readability (20%)
    fmt_points = 40  # Clean single-column ATS-safe template baseline
    if profile.summary.strip():
        fmt_points += 15
    if verified_skills:
        fmt_points += 15
    if profile.experiences or profile.projects:
        fmt_points += 15
    if profile.education:
        fmt_points += 15
    formatting_score = min(100, fmt_points)

    # 4. Spelling, Grammar & Completeness (15%)
    proof = deterministic_proofread(profile)
    completeness_points = 0
    if profile.personal.full_name.strip():
        completeness_points += 25
    if profile.personal.email.strip():
        completeness_points += 25
    if profile.personal.phone.strip():
        completeness_points += 15
    if profile.personal.location.strip():
        completeness_points += 15
    if profile.experiences or profile.projects:
        completeness_points += 20

    penalty = min(40, len(proof.issues) * 8)
    grammar_score = max(0, completeness_points - penalty)

    overall = round(
        (keyword_score * 0.40)
        + (impact_score * 0.25)
        + (formatting_score * 0.20)
        + (grammar_score * 0.15)
    )

    checklist: list[str] = []
    if missing_keywords:
        checklist.append(f"Add missing JD keywords (if verified): {', '.join(missing_keywords[:5])}")
    if weak_bullets:
        checklist.append(f"Strengthen {len(weak_bullets)} bullet(s) with quantified metrics (%, $, time saved) & action verbs.")
    if proof.issues:
        checklist.append(f"Fix {len(proof.issues)} spelling/tense issue(s) using the Grammar Guardian.")
    if not profile.personal.email or not profile.personal.phone:
        checklist.append("Complete email and phone in Personal Info for ATS contact parsing.")
    if overall >= 85 and not checklist:
        checklist.append("Excellent! Your CV is well-optimized for ATS parsers and recruiter review.")

    return ATSScoreBreakdown(
        overall_score=overall,
        keyword_skill_score=keyword_score,
        impact_action_score=impact_score,
        formatting_readability_score=formatting_score,
        grammar_completeness_score=grammar_score,
        matched_keywords=matched_keywords,
        missing_keywords=missing_keywords,
        weak_bullets=weak_bullets[:6],
        spelling_issues=proof.issues[:10],
        checklist=checklist,
    )
