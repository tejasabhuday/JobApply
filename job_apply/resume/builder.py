"""Build a structured ``ResumeDoc`` for a job from a selection."""

from __future__ import annotations

from ..models import (
    ContactItem,
    EducationEntry,
    ExperienceEntry,
    JobPosting,
    ProjectEntry,
    ResumeDoc,
    ResumeSelection,
    RoleLine,
    SkillEntry,
)
from ..profile import KnowledgeBase
from ..safety import clamp_text

MONTHS = {
    "01": "January",
    "02": "February",
    "03": "March",
    "04": "April",
    "05": "May",
    "06": "June",
    "07": "July",
    "08": "August",
    "09": "September",
    "10": "October",
    "11": "November",
    "12": "December",
}


def pretty_date(value: str | None, *, present: bool = False) -> str:
    if not value:
        return "Present" if present else ""
    year, _, month = value.partition("-")
    if month and month in MONTHS:
        return f"{MONTHS[month]} {year}"
    return year


def date_range(start: str | None, end: str | None, current: bool = False) -> str:
    left = pretty_date(start)
    right = "Present" if current else pretty_date(end)
    if left and right:
        return f"{left} \u2013 {right}".replace("\u2013", "-")
    return left or right


def contact_items(kb: KnowledgeBase) -> list[ContactItem]:
    c = kb.contact
    items = [ContactItem(text=c.phone)]
    items.append(ContactItem(text=c.email, url=f"mailto:{c.email}"))
    if c.linkedin:
        items.append(ContactItem(text="LinkedIn", url=c.linkedin))
    if c.github:
        items.append(ContactItem(text="GitHub", url=c.github))
    if c.portfolio:
        items.append(ContactItem(text="Portfolio", url=c.portfolio))
    return items


def build_resume_doc(
    job: JobPosting | None,
    kb: KnowledgeBase,
    selection: ResumeSelection,
    *,
    target_role: str | None = None,
    education_cap: int = 1,
) -> ResumeDoc:
    education = [
        EducationEntry(
            institution=e.institution,
            location=e.location,
            degree_line=", ".join(x for x in [e.degree, e.detail] if x),
            date_line=pretty_date(e.end),
            bullets=[clamp_text(h, 150) for h in e.highlights[:3]] if e.end == "2026-08" else [],
        )
        for e in kb.education[:education_cap]
    ]

    experience: list[ExperienceEntry] = []
    roles_by_emp: dict[str, list[RoleLine]] = {}
    for emp in kb.employment:
        roles_by_emp.setdefault(emp.id, []).append(
            RoleLine(title=emp.title, dates=date_range(emp.start, emp.end, emp.current), indent=False)
        )
    # Collapse repeated employers into one entry (Philips SD1 + Philips internship).
    for employer in dict.fromkeys(e.employer_public_name for e in kb.employment):
        emps = [e for e in kb.employment if e.employer_public_name == employer]
        emps.sort(key=lambda e: e.start, reverse=True)
        bullets: list[str] = []
        for emp in emps:
            for b in selection.experience_bullets.get(emp.id, []):
                if b not in bullets:
                    bullets.append(clamp_text(b, 260))
        if not bullets and not any(emp.current for emp in emps):
            continue
        roles = []
        for idx, emp in enumerate(emps):
            roles.append(RoleLine(title=emp.title, dates=date_range(emp.start, emp.end, emp.current), indent=idx > 0))
        experience.append(
            ExperienceEntry(employer=employer, location=emps[0].location, roles=roles, bullets=bullets)
        )

    projects: list[ProjectEntry] = []
    for pid in selection.project_ids:
        proj = kb.project(pid)
        if proj is None or proj.disclosure == "internal_only":
            continue
        if proj.employer_classification == "professional":
            continue
        tech = ", ".join(proj.tech[:6])
        description = clamp_text(proj.description, 210)
        projects.append(ProjectEntry(name=proj.name, description=description))
        if tech and len(projects) and "(" not in projects[-1].description:
            projects[-1] = ProjectEntry(name=proj.name, description=f"{description}")
    if not projects:
        # Fall back to the strongest personal projects so the section is never empty.
        for proj in sorted(kb.projects, key=lambda p: -p.resume_priority):
            if proj.employer_classification == "personal" and proj.disclosure != "internal_only":
                projects.append(ProjectEntry(name=proj.name, description=clamp_text(proj.description, 210)))
            if len(projects) >= 2:
                break

    skills: list[SkillEntry] = []
    for category, names in selection.skills.items():
        if not names:
            continue
        label = {
            "Languages": "Languages",
            "Frameworks": "Frameworks & Tools",
            "AI/LLM": "AI & LLM",
            "AI/Realtime": "Realtime & Voice",
            "AI/Infrastructure": "AI Infrastructure",
            "AI/Speech": "Speech AI",
            "Infrastructure": "Cloud & Infrastructure",
            "Telephony": "Telephony",
            "Integrations": "Integrations",
            "Testing": "Testing",
            "Quality": "Quality",
            "Security": "Security",
            "ML": "Machine Learning",
            "Tools": "Tools",
        }.get(category, category)
        skills.append(SkillEntry(label=label, values=", ".join(names[:14])))

    doc = ResumeDoc(
        name=kb.contact.full_name,
        contact_items=contact_items(kb),
        education=education,
        experience=experience,
        projects=projects,
        skills=skills,
        meta={
            "job_id": job.id if job else "",
            "company": job.company if job else "",
            "target_role": target_role or (job.title if job else ""),
        },
    )
    return doc
