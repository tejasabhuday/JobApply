"""Achievement/project selection for a specific job.

Selection is the part that must not be a keyword swap: it scores every approved
achievement against the job description, keeps employer attribution intact, and
caps bullets so the page stays readable. Every decision is recorded with the
achievement id so the audit trail can explain the resume.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from .matching import JDRequirements, classify_role_family, extract_requirements
from .models import Achievement, JobPosting, MatchResult, ResumeSelection
from .profile import KnowledgeBase

ROLE_BOOST = {
    "ai_engineering": ["ai_engineering", "platform"],
    "sde": ["sde", "software_engineering", "platform"],
    "software_engineering": ["software_engineering", "sde", "platform", "backend"],
    "backend": ["backend", "software_engineering", "sde"],
    "fullstack": ["fullstack", "software_engineering"],
    "platform": ["platform", "software_engineering", "sde"],
}

BULLET_CAP = {"current": 5, "previous": 3, "internship": 2}
PROJECT_CAP = {"ai_engineering": 2, "sde": 2, "software_engineering": 2, "backend": 1, "fullstack": 2, "platform": 2}


@dataclass
class SelectionContext:
    job: JobPosting
    requirements: JDRequirements
    family: str
    match: MatchResult
    keyword_priority: list[str] = field(default_factory=list)


def _jd_blob(job: JobPosting) -> str:
    return f"{job.title} {job.description_text}".lower()


def score_achievement(ach: Achievement, ctx: SelectionContext) -> float:
    blob = _jd_blob(ctx.job)
    keywords = {k.lower() for k in ach.ats_keywords + ach.technologies}
    hits = sum(1.0 for k in keywords if k and k in blob)
    title_tokens = [t for t in re.findall(r"[a-z]{4,}", ach.title.lower()) if t in blob]
    family_bonus = 4.0 if ctx.family in ach.target_roles else 0.0
    role_boost = 0.0
    for role in ROLE_BOOST.get(ctx.family, []):
        if role in ach.target_roles:
            role_boost = max(role_boost, 1.5)
    recency = 1.5 if (ach.date_end or "") >= "2026-06" else 0.5
    verified = 20.0 if ach.status in ("deployed", "completed") else 0.0
    return hits * 2.0 + len(title_tokens) * 0.7 + family_bonus + role_boost + recency + verified


def select(
    job: JobPosting,
    kb: KnowledgeBase,
    *,
    match: MatchResult | None = None,
    extra_keywords: list[str] | None = None,
    allow_generalised: bool = True,
) -> tuple[ResumeSelection, list[Achievement]]:
    family = (match.role_family if match else None) or classify_role_family(job.title, job.description_text)
    requirements = extract_requirements(job, kb)
    ctx = SelectionContext(
        job=job,
        requirements=requirements,
        family=family,
        match=match or MatchResult(job_id=job.id, score=0, verdict="skip"),
        keyword_priority=[*requirements.required, *(extra_keywords or [])],
    )

    usable = list(kb.usable_achievements(allow_generalised=allow_generalised))
    scored = sorted(((score_achievement(a, ctx), a) for a in usable), key=lambda t: -t[0])

    # Group by employment so caps apply per role and attribution is preserved.
    by_employment: dict[str, list[tuple[float, Achievement]]] = {}
    orphans: list[tuple[float, Achievement]] = []
    for score, ach in scored:
        emp = kb.employment_for(ach.project_id)
        if emp is None:
            orphans.append((score, ach))
        else:
            by_employment.setdefault(emp.id, []).append((score, ach))

    bullets: dict[str, list[str]] = {}
    chosen: list[Achievement] = []
    explanation: list[str] = []
    for emp in kb.employment:
        entries = by_employment.get(emp.id, [])
        if not entries:
            continue
        if emp.current:
            cap, band = BULLET_CAP["current"], "current"
        elif emp.employment_type == "internship":
            cap, band = BULLET_CAP["internship"], "internship"
        else:
            cap, band = BULLET_CAP["previous"], "previous"
        taken: list[str] = []
        for score, ach in entries:
            if len(taken) >= cap:
                break
            if score <= 0.5:
                continue
            bullet = _pick_bullet(ach, family, ctx)
            if not bullet or bullet in taken:
                continue
            taken.append(bullet)
            chosen.append(ach)
            explanation.append(f"{ach.id}: score {score:.1f} → {band} bullet")
        if taken:
            bullets[emp.id] = taken

    # Orphans: achievements without an employment (e.g. personal projects) are
    # represented in the projects section instead of experience bullets.
    project_ids = _select_projects(kb, ctx, chosen)
    skills = _order_skills(kb, ctx, extra_keywords or [])
    keyword_additions = [k for k in ctx.keyword_priority if k and k in _jd_blob(job)]

    selection = ResumeSelection(
        experience_bullets=bullets,
        project_ids=project_ids,
        skills=skills,
        achievement_ids=[a.id for a in chosen],
        keyword_additions=keyword_additions[:20],
        removed=[a.id for a in kb.usable_achievements() if a.id not in {c.id for c in chosen}][:40],
        explanation=explanation,
    )
    return selection, chosen


def _pick_bullet(ach: Achievement, family: str, ctx: SelectionContext) -> str:
    candidates = []
    for variant in ach.bullet_variants:
        if variant.startswith(f"[{family}]"):
            candidates.insert(0, variant.split("]", 1)[1].strip())
        elif not variant.startswith("["):
            candidates.append(variant)
    for variant in candidates:
        if len(variant) > 240:
            continue
        if ctx.keyword_priority and not any(k in variant.lower() for k in ctx.keyword_priority[:5]):
            # keep the fallback list, but prefer keyword-carrying bullets
            pass
        return variant
    return ach.contribution


def _select_projects(kb: KnowledgeBase, ctx: SelectionContext, chosen: list[Achievement]) -> list[str]:
    chosen_projects = {a.project_id for a in chosen}
    blob = _jd_blob(ctx.job)
    scored: list[tuple[float, str]] = []
    for proj in kb.projects:
        if proj.disclosure == "internal_only":
            continue
        # Professional projects are represented inside their employment entry.
        if proj.employer_classification == "professional" and proj.id not in chosen_projects:
            continue
        keywords = {k.lower() for k in proj.ats_keywords + proj.tech}
        hits = sum(1 for k in keywords if k and k in blob)
        family_fit = 3.0 if ctx.family in ("ai_engineering",) and any(
            t in {"Python", "LLM", "PyTorch", "OpenCV", "CNN", "Deep Learning"} for t in proj.tech
        ) else 0.0
        if ctx.family not in ("fullstack", "software_engineering") and proj.id == "proj-pyop":
            family_fit -= 1.0
        score = hits * 1.5 + family_fit + proj.resume_priority * 0.4 + (2.0 if proj.id in chosen_projects else 0.0)
        if score > 0:
            scored.append((score, proj.id))
    scored.sort(reverse=True)
    cap = PROJECT_CAP.get(ctx.family, 2)
    return [pid for _, pid in scored[:cap]]


def _order_skills(kb: KnowledgeBase, ctx: SelectionContext, extra: list[str]) -> dict[str, list[str]]:
    blob = _jd_blob(ctx.job) + " " + " ".join(extra).lower()
    groups: dict[str, list[tuple[int, str]]] = {}
    for skill in kb.skills:
        relevance = 2 if skill.name.lower() in blob else 0
        relevance += {"expert": 3, "advanced": 2, "proficient": 1}.get(skill.proficiency, 0)
        groups.setdefault(skill.category, []).append((relevance, skill.name))
    ordered: dict[str, list[str]] = {}
    for category, items in groups.items():
        items.sort(key=lambda t: (-t[0], t[1]))
        ordered[category] = [name for _, name in items]
    # Keep the original section ordering for readability.
    priority = ["Languages", "AI/LLM", "AI/Realtime", "Frameworks", "Infrastructure", "Telephony", "Integrations", "Testing", "Quality", "Security", "ML", "AI/Infrastructure", "AI/Speech", "Tools"]
    return {cat: ordered[cat] for cat in [*priority, *sorted(ordered)] if cat in ordered}
