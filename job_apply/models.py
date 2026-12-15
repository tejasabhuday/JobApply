"""Pydantic schemas: the contract between every stage of the pipeline.

Design rule: the LLM (or the orchestrating agent) may only ever hand back
*validated structured content* — never raw LaTeX, never a whole resume document
as a blob. Every free-text field here is escaped at render time by
``job_apply.latex``.
"""

from __future__ import annotations

import hashlib
import re
from datetime import UTC, date, datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

RoleFamily = Literal["ai_engineering", "sde", "software_engineering", "backend", "fullstack", "platform"]

DISCLOSURE = Literal["public", "generalised", "internal_only"]
APPROVAL = Literal["approved", "pending", "rejected"]
WORK_STATUS = Literal["deployed", "completed", "prototype", "experimental", "in_progress", "unknown"]
EMPLOYER_CLASS = Literal["professional", "personal", "education", "open_source"]


def utcnow() -> str:
    return datetime.now(UTC).replace(microsecond=0).isoformat()


class Metric(BaseModel):
    model_config = ConfigDict(extra="forbid")

    label: str
    value: str
    unit: str | None = None
    context: str | None = None
    approved_for_external: bool = False


class Evidence(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    source_type: Literal["resume_pdf", "work_report", "github", "local_git", "manual", "portfolio", "certificate"]
    location: str
    quote: str
    confidentiality: Literal["public", "internal", "confidential"] = "internal"
    sha256: str | None = None
    captured_at: str = Field(default_factory=utcnow)


class Achievement(BaseModel):
    """One atomic, traceable professional claim."""

    model_config = ConfigDict(extra="forbid")

    id: str
    project_id: str
    title: str
    employer_classification: EMPLOYER_CLASS
    date_start: str | None = None
    date_end: str | None = None
    period_label: str | None = None
    technologies: list[str] = Field(default_factory=list)
    problem: str
    contribution: str
    implementation: str | None = None
    verified_outcome: str | None = None
    metrics: list[Metric] = Field(default_factory=list)
    evidence_ids: list[str] = Field(default_factory=list)
    evidence_quote: str | None = None
    last_updated: str = Field(default_factory=utcnow)
    confidence: float = Field(default=0.9, ge=0.0, le=1.0)
    status: WORK_STATUS = "completed"
    target_roles: list[str] = Field(default_factory=list)
    ats_keywords: list[str] = Field(default_factory=list)
    disclosure: DISCLOSURE = "generalised"
    factual_verified: bool = False
    approval_state: APPROVAL = "pending"
    approved_by: str | None = None
    approved_at: str | None = None
    bullet_variants: list[str] = Field(default_factory=list)
    sanitised: bool = False

    @field_validator("technologies", "ats_keywords", "target_roles", "evidence_ids")
    @classmethod
    def _dedupe(cls, v: list[str]) -> list[str]:
        seen, out = set(), []
        for item in v:
            key = item.strip()
            if key and key.lower() not in seen:
                seen.add(key.lower())
                out.append(key)
        return out

    @model_validator(mode="after")
    def _approved_requires_evidence(self) -> Achievement:
        if self.approval_state == "approved" and not self.factual_verified:
            raise ValueError(f"{self.id}: cannot be approved without factual verification")
        if self.approval_state == "approved" and not self.evidence_ids:
            raise ValueError(f"{self.id}: cannot be approved without evidence")
        return self

    def usable(self, *, allow_generalised: bool = True) -> bool:
        """The single gate the resume generator must respect."""

        if self.approval_state != "approved" or not self.factual_verified:
            return False
        if self.disclosure == "internal_only":
            return False
        return not (self.disclosure == "generalised" and not allow_generalised)

    def best_bullet(self, role_family: str | None = None) -> str:
        for b in self.bullet_variants:
            if role_family and b.startswith(f"[{role_family}]"):
                return b.split("]", 1)[1].strip()
        plain = [b for b in self.bullet_variants if not b.startswith("[")]
        if plain:
            return plain[0]
        return self.contribution


class Skill(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str
    category: str
    proficiency: Literal["expert", "advanced", "proficient", "familiar", "learning"] = "proficient"
    years: float | None = None
    evidence_ids: list[str] = Field(default_factory=list)
    last_used: str | None = None


class Project(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    name: str
    employer: str | None = None
    employer_classification: EMPLOYER_CLASS
    description: str
    role: str | None = None
    tech: list[str] = Field(default_factory=list)
    url: str | None = None
    repo: str | None = None
    start: str | None = None
    end: str | None = None
    status: WORK_STATUS = "completed"
    disclosure: DISCLOSURE = "generalised"
    evidence_ids: list[str] = Field(default_factory=list)
    ats_keywords: list[str] = Field(default_factory=list)
    resume_priority: int = Field(default=5, ge=0, le=10)


class Employment(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    employer: str
    employer_public_name: str
    title: str
    employment_type: Literal["full_time", "internship", "contract", "part_time"]
    location: str
    start: str
    end: str | None = None
    current: bool = False
    project_ids: list[str] = Field(default_factory=list)
    description: str | None = None


class Education(BaseModel):
    model_config = ConfigDict(extra="forbid")

    institution: str
    location: str
    degree: str
    detail: str | None = None
    start: str | None = None
    end: str | None = None
    score: str | None = None
    highlights: list[str] = Field(default_factory=list)


class Contact(BaseModel):
    model_config = ConfigDict(extra="forbid")

    full_name: str
    phone: str
    email: str
    linkedin: str | None = None
    github: str | None = None
    portfolio: str | None = None
    location: str = ""


class Preferences(BaseModel):
    """User-editable job search preferences (config/preferences.yaml)."""

    model_config = ConfigDict(extra="forbid")

    country: str = "India"
    role_families: list[str] = Field(default_factory=lambda: ["ai_engineering", "sde", "software_engineering"])
    role_titles: list[str] = Field(default_factory=lambda: ["AI Engineer", "Software Development Engineer", "Software Engineer"])
    locations: list[str] = Field(default_factory=lambda: ["Bengaluru", "Hyderabad", "Gurugram", "Noida", "Delhi NCR", "Pune", "Mumbai", "Chennai", "Remote India"])
    experience_years_min: float = 0.0
    experience_years_preferred_max: float = 3.0
    applications_per_run: int = 25
    minimum_job_match_score: float = 75.0
    preferred_posting_age_days: int = 7
    maximum_posting_age_days: int = 30
    target_estimated_ats_score: float = 90.0
    max_resume_optimisation_iterations: int = 3
    execution_mode: Literal["discovery", "review", "autonomous"] = "review"
    allow_remote_india: bool = True
    max_search_requests: int = 120
    max_runtime_seconds: int = 5400
    max_application_attempts: int = 40
    request_timeout_seconds: float = 20.0
    per_host_min_interval_seconds: float = 0.8
    retry_limit: int = 15
    checkpoint_interval_seconds: int = 60
    minimum_ctc_lpa: float | None = None
    notice_period_days: int | None = None
    current_ctc_lpa: float | None = None
    expected_ctc_lpa: float | None = None
    willing_to_relocate: bool | None = None
    # safety rails
    allow_fabricated_experience: Literal[False] = False
    allow_unapproved_confidential_claims: Literal[False] = False
    allow_automatic_assessment_completion: Literal[False] = False
    respect_platform_policies: Literal[True] = True
    verify_application_submission: Literal[True] = True


class JobPosting(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    source: str  # greenhouse | lever | ashby | workday | smartrecruiters | workable | generic
    source_url: str
    apply_url: str
    company: str
    title: str
    location: str
    description_text: str = ""
    employment_type: str | None = None
    experience_required: str | None = None
    required_skills: list[str] = Field(default_factory=list)
    preferred_skills: list[str] = Field(default_factory=list)
    compensation: str | None = None
    posted_at: date | None = None
    posted_at_unknown: bool = False
    deadline: date | None = None
    work_arrangement: Literal["onsite", "hybrid", "remote", "unknown"] = "unknown"
    requisition_id: str | None = None
    discovered_at: str = Field(default_factory=utcnow)
    verified_at: str | None = None
    active: bool | None = None
    raw: dict = Field(default_factory=dict)

    @field_validator("source_url", "apply_url")
    @classmethod
    def _https_only(cls, v: str) -> str:
        if not re.match(r"^https?://[^\s<>\"']+$", v):
            raise ValueError(f"invalid job url: {v!r}")
        if re.match(r"^https?://(localhost|127\.|0\.0\.0\.0|\[::1\])", v):
            raise ValueError("refusing loopback job url")
        return v

    @property
    def fingerprint(self) -> str:
        """Stable id used for cross-source dedupe."""

        blob = "|".join(
            [
                normalize_company(self.company),
                normalize_title(self.title),
                normalize_location(self.location),
                (self.requisition_id or "").lower(),
            ]
        )
        return hashlib.sha256(blob.encode()).hexdigest()[:16]


_STOP = {
    "senior",
    "sr",
    "jr",
    "junior",
    "lead",
    "staff",
    "principal",
    "i",
    "ii",
    "iii",
    "1",
    "2",
    "3",
    # Work-arrangement noise in titles must not defeat cross-board dedupe.
    "remote",
    "hybrid",
    "onsite",
    "india",
    "urgent",
    "hiring",
}


def normalize_company(name: str) -> str:
    n = re.sub(r"[^a-z0-9 ]", "", name.lower())
    n = re.sub(r"\b(inc|llc|ltd|limited|pvt|private|technologies|technology|labs|india|global)\b", "", n)
    return re.sub(r"\s+", " ", n).strip()


def normalize_title(title: str) -> str:
    t = re.sub(r"[^a-z0-9+# ]", " ", title.lower())
    tokens = [w for w in t.split() if w not in _STOP]
    return " ".join(tokens).strip()


def normalize_location(loc: str) -> str:
    lowered = loc.lower()
    if "remote" in lowered or "anywhere" in lowered:
        return "remote"
    lowered = re.sub(r"[^a-z, ]", "", lowered)
    parts = [p.strip() for p in lowered.split(",") if p.strip()]
    return parts[0] if parts else "unknown"


class MatchResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    job_id: str
    score: float = Field(ge=0, le=100)
    verdict: Literal["exceptional", "excellent", "strong", "review", "skip"]
    components: dict[str, float] = Field(default_factory=dict)
    matched_skills: list[str] = Field(default_factory=list)
    missing_requirements: list[str] = Field(default_factory=list)
    transferable_skills: list[str] = Field(default_factory=list)
    relevant_achievement_ids: list[str] = Field(default_factory=list)
    relevant_project_ids: list[str] = Field(default_factory=list)
    mandatory_concerns: list[str] = Field(default_factory=list)
    resume_strategy: str = ""
    reasons: list[str] = Field(default_factory=list)
    role_family: str = "software_engineering"


class ATSScore(BaseModel):
    model_config = ConfigDict(extra="forbid")

    total: float = Field(ge=0, le=100)
    components: dict[str, float] = Field(default_factory=dict)
    matched_required: list[str] = Field(default_factory=list)
    missing_required: list[str] = Field(default_factory=list)
    matched_preferred: list[str] = Field(default_factory=list)
    missing_preferred: list[str] = Field(default_factory=list)
    parsing_issues: list[str] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)


class ResumeSelection(BaseModel):
    model_config = ConfigDict(extra="forbid")

    experience_bullets: dict[str, list[str]] = Field(default_factory=dict)  # employment_id -> bullets
    project_ids: list[str] = Field(default_factory=list)
    skills: dict[str, list[str]] = Field(default_factory=dict)
    achievement_ids: list[str] = Field(default_factory=list)
    keyword_additions: list[str] = Field(default_factory=list)
    removed: list[str] = Field(default_factory=list)
    explanation: list[str] = Field(default_factory=list)


class ValidationResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    passed: bool
    checks: dict[str, bool] = Field(default_factory=dict)
    failures: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    page_count: int | None = None
    text_chars: int | None = None


class ResumeAudit(BaseModel):
    model_config = ConfigDict(extra="forbid")

    job_id: str
    company: str
    target_role: str
    generated_at: str = Field(default_factory=utcnow)
    knowledge_base_version: str
    selected_achievement_ids: list[str]
    ats_before: float | None = None
    ats_after: float | None = None
    iterations: int = 0
    validation: ValidationResult | None = None
    pdf_sha256: str | None = None
    pdf_path: str | None = None
    tex_path: str | None = None
    pages: int | None = None
    selection_explanation: list[str] = Field(default_factory=list)
    keyword_additions: list[str] = Field(default_factory=list)


class ScreeningAnswer(BaseModel):
    model_config = ConfigDict(extra="forbid")

    key: str
    question: str
    answer: str
    category: str = "general"
    verified: bool = False
    source: str = "candidate_provided"
    updated_at: str = Field(default_factory=utcnow)


class ApplicationStatus(str):
    """Status strings kept as plain strings in SQLite; documented values below."""


STATUSES = [
    "discovered",
    "verified",
    "shortlisted",
    "resume_generated",
    "ready_to_apply",
    "applying",
    "applied",
    "submission_unverified",
    "requires_candidate_input",
    "requires_manual_submission",
    "failed",
    "duplicate",
    "position_closed",
    "rejected",
    "interview_scheduled",
    "offer_received",
]


class PlatformCapability(BaseModel):
    model_config = ConfigDict(extra="forbid")

    platform: str
    discovery_supported: bool
    public_job_api: bool
    auth_required: bool
    browser_access_permitted: bool
    application_preparation_supported: bool
    automated_submission_permitted: bool
    manual_submission_required: bool
    official_docs: str
    policy_verified_on: str
    rate_limit: str | None = None
    adapter_status: Literal["implemented", "manual_only", "unsupported", "planned"] = "implemented"
    notes: str = ""


def jaccard_descriptions(a: str, b: str, *, limit: int = 4000) -> float:
    """Token-set similarity for job descriptions (cheap, deterministic dedupe)."""

    ta = set(re.findall(r"[a-z0-9+#.]{3,}", a[:limit].lower()))
    tb = set(re.findall(r"[a-z0-9+#.]{3,}", b[:limit].lower()))
    if not ta or not tb:
        # Both empty descriptions must not be treated as duplicates.
        return 0.0 if not ta and not tb else len(ta & tb) / max(len(ta | tb), 1)
    return len(ta & tb) / len(ta | tb)


# ---------------------------------------------------------------------------
# Structured resume document (the only thing the renderer consumes)
# ---------------------------------------------------------------------------


class ContactItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    text: str
    url: str | None = None


class EducationEntry(BaseModel):
    model_config = ConfigDict(extra="forbid")

    institution: str
    location: str
    degree_line: str
    date_line: str = ""
    bullets: list[str] = Field(default_factory=list)


class RoleLine(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str
    dates: str
    indent: bool = False


class ExperienceEntry(BaseModel):
    model_config = ConfigDict(extra="forbid")

    employer: str
    location: str
    roles: list[RoleLine]
    bullets: list[str] = Field(default_factory=list)


class ProjectEntry(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str
    description: str


class SkillEntry(BaseModel):
    model_config = ConfigDict(extra="forbid")

    label: str
    values: str


class ResumeDoc(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str
    contact_items: list[ContactItem]
    education: list[EducationEntry] = Field(default_factory=list)
    experience: list[ExperienceEntry] = Field(default_factory=list)
    projects: list[ProjectEntry] = Field(default_factory=list)
    skills: list[SkillEntry] = Field(default_factory=list)
    section_titles: dict[str, str] = Field(
        default_factory=lambda: {
            "education": "EDUCATION",
            "experience": "EXPERIENCE",
            "projects": "PROJECTS",
            "skills": "PROGRAMMING SKILLS",
        }
    )
    meta: dict[str, str] = Field(default_factory=dict)
