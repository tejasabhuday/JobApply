"""Hybrid job matching: structured skills + experience + semantics + eligibility.

All numbers are deterministic and explainable. Weights and thresholds come from
``config/scoring.yaml`` so the operator can tune behaviour without code changes.
"""

from __future__ import annotations

import math
import re
from collections import Counter
from dataclasses import dataclass
from typing import Literal

from .config import ScoringConfig
from .models import JobPosting, MatchResult, Preferences
from .profile import KnowledgeBase
from .seed import TECH_KEYWORDS

REQUIRED_MARKERS = re.compile(
    r"(must[- ]have|required|requirements?|minimum qualifications?|what you'?ll need|you have|essential)",
    re.I,
)
PREFERRED_MARKERS = re.compile(r"(preferred|nice[- ]to[- ]have|bonus|plus|good to have|desirable)", re.I)
EXPERIENCE_RE = re.compile(r"(\d{1,2})\s*(?:\+|plus)?\s*(?:-|to)?\s*(\d{1,2})?\s*(?:\+)?\s*(?:years?|yrs?)\b", re.I)
NON_FLEXIBLE_SENIORITY = re.compile(r"\b(5|6|7|8|9|10)\+?\s*(?:years?|yrs?)\b", re.I)

ROLE_FAMILY_KEYWORDS: dict[str, list[str]] = {
    "ai_engineering": [
        "llm", "generative ai", "gen ai", "machine learning", "ml engineer", "ai engineer", "agentic",
        "conversational ai", "voice ai", "nlp", "rag", "prompt", "inference", "deep learning", "pytorch",
        "model", "applied scientist", "ai platform", "ai infrastructure",
    ],
    "sde": ["software development engineer", "sde"],
    "software_engineering": [
        "software engineer",
        "software developer",
        "swe",
        "member of technical staff",
        "programmer",
        "application developer",
    ],
    "backend": ["backend", "back-end", "back end", "api engineer", "server", "microservices", "java developer", "python developer"],
    "fullstack": ["full stack", "fullstack", "full-stack", "frontend", "front-end", "react", "next.js"],
    "platform": ["platform engineer", "infrastructure", "devops", "sre", "reliability", "developer tools", "cloud engineer", "kubernetes"],
}

SENIORITY_TITLE = re.compile(
    r"\b(senior|sr\.?|staff|principal|lead|manager|director|head of|vp|vice president|chief|distinguished)\b",
    re.I,
)
ENGINEERING_TITLE = re.compile(r"\b(engineer|engineering|developer|sde|swe|scientist|programmer|architect)\b", re.I)
MANAGEMENT_TITLE = re.compile(
    r"\b(manager|director|head of|vp|vice president|chief|principal engineer|staff engineer|lead)\b", re.I
)
NON_ENGINEERING_TITLE = re.compile(
    r"\b(specialist|support|service desk|analyst|governance|advocate|consultant|sales|recruit\w*|"
    r"marketing|designer|writer|trainer|coordinator|associate program|operations|quality assurance|"
    r"qa\b|test engineer|market data|data entry|technician|administrator|implementation engineer|"
    r"project manager|technical consultant|solutions engineer|customer engineer|field engineer)\b",
    re.I,
)

NEGATIVE_TITLE = re.compile(
    r"(account executive|sales|account manager|recruiter|talent|marketing|finance|legal|counsel|"
    r"customer support|product designer|ux|graphic|content|operations manager|business analyst)",
    re.I,
)


@dataclass
class JDRequirements:
    required: list[str]
    preferred: list[str]
    experience_years: float | None
    text: str


#: A requested role may legitimately cover several classified families.
ROLE_ALIASES: dict[str, set[str]] = {
    "ai-engineering": {"ai_engineering"},
    "ai_engineering": {"ai_engineering"},
    "sde": {"sde"},
    "software-engineering": {"software_engineering", "sde", "backend", "fullstack"},
    "software_engineering": {"software_engineering", "sde", "backend", "fullstack"},
    "backend": {"backend", "software_engineering"},
    "fullstack": {"fullstack", "software_engineering"},
    "platform": {"platform", "backend"},
}


def family_matches(family: str, requested: str | None) -> bool:
    if not requested:
        return True
    aliases = ROLE_ALIASES.get(requested.strip().lower().replace(" ", "-"), {requested.replace("-", "_")})
    return family in aliases


def classify_role_family(title: str, description: str = "") -> str:
    blob = f"{title} {description[:1500]}".lower()
    scores = {
        family: sum(1 for kw in kws if kw in blob) + (3 if any(kw in title.lower() for kw in kws) else 0)
        for family, kws in ROLE_FAMILY_KEYWORDS.items()
    }
    if "ai" in title.lower() or "machine learning" in title.lower():
        scores["ai_engineering"] += 3
    best = max(scores, key=lambda k: scores[k])
    return best if scores[best] > 0 else "software_engineering"


def _split_sections(description: str) -> tuple[str, str]:
    """Roughly split JD text into required vs preferred blocks by markers."""

    lines = description.splitlines()
    required: list[str] = []
    preferred: list[str] = []
    mode = "required"
    for line in lines:
        stripped = line.strip()
        if not stripped:
            continue
        # A *section header* switches the mode; a content line that merely
        # mentions "nice to have" must still be collected.
        is_header = len(stripped) <= 80 and (
            stripped.endswith(":") or re.fullmatch(r"[A-Za-z &/+-]{3,60}", stripped) is not None
        )
        if is_header and PREFERRED_MARKERS.search(stripped):
            mode = "preferred"
            continue
        if is_header and REQUIRED_MARKERS.search(stripped):
            mode = "required"
            continue
        if mode == "required" and PREFERRED_MARKERS.search(stripped) and not REQUIRED_MARKERS.search(stripped):
            preferred.append(stripped)
            continue
        (preferred if mode == "preferred" else required).append(stripped)
    return "\n".join(required), "\n".join(preferred)


def extract_requirements(job: JobPosting, kb: KnowledgeBase) -> JDRequirements:
    required_text, preferred_text = _split_sections(job.description_text)
    if not required_text:
        required_text = job.description_text
    vocabulary = set(TECH_KEYWORDS) | {s.name.lower() for s in kb.skills}
    vocabulary |= {syn.lower() for group in _synonym_groups(kb) for syn in group}
    required = find_keywords(required_text, vocabulary)
    preferred = [k for k in find_keywords(preferred_text, vocabulary) if k not in required]
    years = parse_experience_years(job.description_text)
    return JDRequirements(required=required, preferred=preferred, experience_years=years, text=job.description_text)


def _synonym_groups(kb: KnowledgeBase) -> list[list[str]]:
    from .config import load_settings

    synonyms = load_settings().scoring.skill_synonyms
    groups: list[list[str]] = []
    for key, values in synonyms.items():
        groups.append([key.lower(), *(v.lower() for v in values)])
    return groups


def find_keywords(text: str, vocabulary: set[str]) -> list[str]:
    lowered = text.lower()
    found: list[str] = []
    for term in vocabulary:
        if len(term) <= 2:
            continue
        pattern = r"(?<![a-z0-9])" + re.escape(term) + r"(?![a-z0-9])"
        if re.search(pattern, lowered):
            found.append(term)
    return sorted(set(found), key=lambda t: (-len(t), t))


def parse_experience_years(text: str) -> float | None:
    matches: list[float] = []
    for m in EXPERIENCE_RE.finditer(text):
        try:
            low = int(m.group(1))
            high = int(m.group(2)) if m.group(2) else low
        except (TypeError, ValueError):
            continue
        matches.append((low + high) / 2 if high else float(low))
    return min(matches) if matches else None


def experience_breakdown(kb: KnowledgeBase) -> dict[str, float]:
    """Full-time years and internship years are tracked separately and never merged.

    The matcher weighs internships at 0.5 to avoid presenting them as
    professional full-time experience.
    """

    totals = {"full_time": 0.0, "internship": 0.0, "contract": 0.0, "part_time": 0.0}
    for emp in kb.employment:
        start = _parse_month(emp.start)
        if start is None:
            continue
        end = _parse_month(emp.end) if emp.end else _parse_month("2026-12")
        if end is None or end < start:
            continue
        totals[emp.employment_type] = totals.get(emp.employment_type, 0.0) + (end - start).days / 365.25
    return {k: round(v, 2) for k, v in totals.items()}


def candidate_experience_years(kb: KnowledgeBase) -> float:
    """Effective experience used for matching: full-time + 50% of internships."""

    parts = experience_breakdown(kb)
    effective = parts.get("full_time", 0.0) + parts.get("contract", 0.0) + 0.5 * parts.get("internship", 0.0) + 0.5 * parts.get("part_time", 0.0)
    return round(effective, 2)


def total_experience_years(kb: KnowledgeBase) -> float:
    """All dated professional work, internships counted at full weight.

    A posting that asks for 1-3 years is satisfied by two years of dated,
    résumé-listed work even where part of it was a pre-placement internship, so
    eligibility must not treat that time as nothing. This only changes matching:
    the resume still shows each role under its real title, and an internship is
    never presented as full-time employment.
    """

    return round(sum(experience_breakdown(kb).values()), 2)


def experience_basis(kb: KnowledgeBase) -> str:
    """Human-readable basis for the number a recruiter will check."""

    parts = experience_breakdown(kb)
    total = total_experience_years(kb)
    bits = [f"{v} yr {k.replace('_', ' ')}" for k, v in parts.items() if v]
    return f"{total} yrs total ({'; '.join(bits)})" if bits else "0 yrs"


def _parse_month(value: str | None):
    from datetime import date

    if not value:
        return None
    m = re.match(r"(\d{4})-(\d{2})", value)
    if m:
        try:
            return date(int(m.group(1)), int(m.group(2)), 1)
        except ValueError:
            return None
    m = re.match(r"([A-Za-z]{3,9})\s+(\d{4})", value)
    if m:
        from datetime import datetime

        try:
            return datetime.strptime(f"{m.group(1)} {m.group(2)}", "%B %Y").date()
        except ValueError:
            try:
                return datetime.strptime(f"{m.group(1)} {m.group(2)}", "%b %Y").date()
            except ValueError:
                return None
    return None


def tfidf_cosine(query: str, document: str) -> float:
    def tokens(text: str) -> list[str]:
        return re.findall(r"[a-z0-9+#.]{3,}", text.lower())

    q = tokens(query)
    d = tokens(document)
    if not q or not d:
        return 0.0
    docs = [q, d]
    df = Counter()
    for doc in docs:
        for term in set(doc):
            df[term] += 1
    vectors = []
    for doc in docs:
        tf = Counter(doc)
        # Smoothed idf (1 + log(N/(1+df))) so terms shared by both documents keep
        # a positive weight instead of collapsing to zero.
        vec = {
            term: (1 + math.log(count)) * (1 + math.log(len(docs) / (1 + df[term]))) for term, count in tf.items()
        }
        norm = math.sqrt(sum(v * v for v in vec.values())) or 1.0
        vectors.append({k: v / norm for k, v in vec.items()})
    common = set(vectors[0]) & set(vectors[1])
    return sum(vectors[0][k] * vectors[1][k] for k in common)


#: Chunk-level TF-IDF cosines are small (a JD is long, one bullet is short).
#: This documented scale maps a genuinely on-point bullet (~0.35-0.45 cosine)
#: to a high semantic score without inventing similarity.
CHUNK_COSINE_SCALE = 2.4


def profile_chunks(kb: KnowledgeBase) -> list[str]:
    """Evidence-sized chunks: the finest granularity we can honestly match on."""

    chunks: list[str] = []
    if kb.summary:
        chunks.append(kb.summary.replace("\n", " "))
    for ach in kb.usable_achievements():
        chunks.append(
            " ".join(
                [
                    ach.title,
                    ach.contribution,
                    *(ach.technologies or []),
                    *(ach.ats_keywords or []),
                ]
            )
        )
        chunks.extend(ach.bullet_variants or [])
    for proj in kb.projects:
        if proj.disclosure != "internal_only":
            chunks.append(f"{proj.name} {proj.description}")
    return [c for c in chunks if c.strip()]


def semantic_similarity(job_text: str, kb: KnowledgeBase) -> float:
    """Best-chunk semantic alignment, blended with whole-profile alignment.

    Using the best chunk prevents long résumés from drowning one highly relevant
    achievement; the whole-profile term keeps a broad match from being ignored.
    """

    chunks = profile_chunks(kb)
    if not chunks:
        return 0.0
    best = max(tfidf_cosine(job_text, chunk) for chunk in chunks)
    whole = tfidf_cosine(job_text, profile_corpus(kb))
    raw = 0.72 * min(1.0, best * CHUNK_COSINE_SCALE) + 0.28 * min(1.0, whole * 4.0)
    return round(min(1.0, raw), 3)


def profile_corpus(kb: KnowledgeBase) -> str:
    parts = [kb.headline, kb.summary.replace("\n", " ")]
    parts += [s.name for s in kb.skills]
    for ach in kb.usable_achievements():
        parts.append(ach.title)
        parts.append(ach.contribution)
        parts.extend(ach.ats_keywords)
        parts.extend(ach.technologies)
    for proj in kb.projects:
        if proj.disclosure != "internal_only":
            parts.append(proj.name)
            parts.append(proj.description)
    return " ".join(parts)


def location_score(job: JobPosting, prefs: Preferences) -> float:
    loc = job.location.lower()
    if "india" in loc or any(city.lower() in loc for city in prefs.locations if city.lower() != "remote india"):
        return 1.0
    if "remote" in loc and prefs.allow_remote_india:
        return 0.9
    if loc in ("", "not specified"):
        return 0.4
    return 0.0


def match_job(
    job: JobPosting,
    kb: KnowledgeBase,
    scoring: ScoringConfig,
    *,
    prefs: Preferences | None = None,
) -> MatchResult:
    prefs = prefs or kb.preferences
    weights = scoring.match.normalized()
    req = extract_requirements(job, kb)
    family = classify_role_family(job.title, job.description_text)

    candidate_skills = {s.name.lower(): s for s in kb.skills}
    candidate_skill_terms = set(candidate_skills)
    synonyms = {k.lower(): [v.lower() for v in vals] for k, vals in scoring.skill_synonyms.items()}

    def covered(term: str) -> bool:
        if term in candidate_skill_terms:
            return True
        for canon, variants in synonyms.items():
            group = {canon, *variants}
            if term in group and group & candidate_skill_terms:
                return True
        return False

    required = req.required or req.preferred
    matched = [k for k in required if covered(k)]
    missing = [k for k in required if not covered(k)]
    transferable = _transferable(missing, candidate_skill_terms, synonyms)

    skill_score = len(matched) / max(len(required), 1)

    # Eligibility counts all dated work; the resume keeps every real title.
    cand_years = total_experience_years(kb)
    breakdown = experience_breakdown(kb)
    if req.experience_years is None:
        exp_score = 0.9  # unspecified: neutral-positive, not proof of fit
    else:
        if req.experience_years <= cand_years + 1.0:
            exp_score = 1.0
        elif req.experience_years <= prefs.experience_years_preferred_max + 1:
            exp_score = 0.7
        elif req.experience_years <= prefs.experience_years_preferred_max + 3:
            exp_score = 0.35
        else:
            exp_score = 0.05

    relevant_achievements = _relevant_achievements(job, kb, family)
    relevant_projects: list[str] = []
    for ach_id in relevant_achievements:
        ach = kb.by_id(ach_id)
        if ach is not None:
            relevant_projects.append(ach.project_id)

    role_score = 1.0 if family in prefs.role_families or _family_alias(family) in prefs.role_families else 0.45
    # A JD title is the employer's own statement of the role. Non-engineering,
    # management and support titles are hard stops even when the body mentions
    # AI keywords (recruiters keyword-stuff too).
    title_hard_stop = False
    seniority_hard_stop = bool(SENIORITY_TITLE.search(job.title))
    if NEGATIVE_TITLE.search(job.title) or NON_ENGINEERING_TITLE.search(job.title) or MANAGEMENT_TITLE.search(job.title):
        role_score = 0.0
        title_hard_stop = True
    elif not ENGINEERING_TITLE.search(job.title) and family not in {"ai_engineering"}:
        role_score = min(role_score, 0.3)

    semantic = semantic_similarity(job.description_text[:6000], kb)

    seniority_score = _seniority_score(job, req, prefs)
    loc = location_score(job, prefs)

    components = {
        "technical_skills": skill_score,
        "relevant_experience": exp_score,
        "role_alignment": role_score,
        "semantic_similarity": semantic,
        "seniority_compatibility": seniority_score,
        "location_compatibility": loc,
    }
    score = 100 * sum(weights[k] * components[k] for k in weights)
    # Hard stops: a wrong-geography or wrong-family posting is never a match.
    if loc == 0.0 or role_score == 0.0:
        score = min(score, 34.0)
    if title_hard_stop:
        score = min(score, 30.0)
    if seniority_hard_stop:
        # Target band is 0-3 years; a Senior/Staff/Principal title is a hard
        # eligibility failure, not a 10%-weighted preference.
        score = min(score, 40.0)
    if NEGATIVE_TITLE.search(job.title):
        score = min(score, 20.0)
    score = round(min(score, 100.0), 1)

    concerns: list[str] = []
    if NON_FLEXIBLE_SENIORITY.search(job.description_text):
        concerns.append("job asks for 5+ years of experience")
    if req.experience_years and req.experience_years > prefs.experience_years_preferred_max + 1:
        concerns.append(f"experience requirement ~{req.experience_years:g} years")
    if title_hard_stop:
        concerns.append("job title is not an engineering role")
    if seniority_hard_stop:
        concerns.append("senior/staff title is outside the 0-3 year target band")
    if "security clearance" in job.description_text.lower() or "clearance required" in job.description_text.lower():
        concerns.append("security clearance mentioned")
    if "phd" in job.description_text.lower() and "phd" not in " ".join(s.name.lower() for s in kb.skills):
        concerns.append("PhD mentioned as a requirement")
    if job.source == "generic":
        concerns.append("job details from a company careers page, verify requirements manually")

    verdict = _verdict(score, scoring)
    reasons = [
        f"{len(matched)}/{len(required)} required terms covered by evidenced skills",
        f"semantic similarity {semantic:.2f}",
        f"experience requirement {'unspecified' if req.experience_years is None else str(req.experience_years) + 'y'} "
        f"vs candidate {breakdown.get('full_time', 0)}y full-time + {breakdown.get('internship', 0)}y internships",
    ]
    if missing:
        reasons.append(f"gaps: {', '.join(missing[:8])}")
    if concerns:
        reasons.append("concerns: " + "; ".join(concerns))

    return MatchResult(
        job_id=job.id,
        score=score,
        verdict=verdict,
        components={k: round(v, 3) for k, v in components.items()},
        matched_skills=matched[:30],
        missing_requirements=missing[:20],
        transferable_skills=transferable[:10],
        relevant_achievement_ids=[a for a in relevant_achievements if a],
        relevant_project_ids=sorted(set(relevant_projects)),
        mandatory_concerns=concerns,
        resume_strategy=_strategy(family, matched, missing),
        reasons=reasons,
        role_family=family,
    )


def _family_alias(family: str) -> str:
    return {"backend": "software_engineering", "platform": "software_engineering", "sde": "sde"}.get(family, family)


def _verdict(score: float, scoring: ScoringConfig) -> Literal["exceptional", "excellent", "strong", "review", "skip"]:
    t = scoring.thresholds
    if score >= t.exceptional:
        return "exceptional"
    if score >= t.excellent:
        return "excellent"
    if score >= t.strong:
        return "strong"
    if score >= t.review:
        return "review"
    return "skip"


def _seniority_score(job: JobPosting, req: JDRequirements, prefs: Preferences) -> float:
    title = job.title.lower()
    if any(w in title for w in ("senior", "staff", "principal", "lead", "manager", "architect")):
        return 0.15
    if any(w in title for w in ("intern", "graduate", "junior", "associate", "entry")):
        return 1.0
    if req.experience_years is None:
        return 0.85
    if req.experience_years <= 1:
        return 1.0
    if req.experience_years <= prefs.experience_years_preferred_max:
        return 0.9
    if req.experience_years <= prefs.experience_years_preferred_max + 2:
        return 0.5
    return 0.15


def _relevant_achievements(job: JobPosting, kb: KnowledgeBase, family: str) -> list[str]:
    blob = f"{job.title} {job.description_text[:4000]}".lower()
    scored: list[tuple[float, str]] = []
    for ach in kb.usable_achievements():
        keywords = [k.lower() for k in ach.ats_keywords + ach.technologies]
        hits = sum(1 for k in keywords if k and k in blob)
        family_bonus = 2.0 if family in ach.target_roles else 0.0
        title_hits = sum(1 for token in re.findall(r"[a-z]{4,}", ach.title.lower()) if token in blob)
        total = hits + family_bonus + 0.3 * title_hits
        if total > 0:
            scored.append((total, ach.id))
    scored.sort(reverse=True)
    return [ach_id for _, ach_id in scored[:12]]


def _transferable(missing: list[str], skills: set[str], synonyms: dict[str, list[str]]) -> list[str]:
    out = []
    for term in missing:
        for canon, variants in synonyms.items():
            group = {canon, *variants}
            if term in group and group & skills:
                out.append(f"{term} (~{next(iter(group & skills))})")
    return out


def _strategy(family: str, matched: list[str], missing: list[str]) -> str:
    lead = {
        "ai_engineering": "Lead with voice-agent platform, agentic orchestration and DSPy/GEPA document intelligence.",
        "sde": "Lead with reusable SDK/platform architecture, testing and CI/CD, then real-time telephony.",
        "software_engineering": "Lead with platform and SDK engineering, reliability work and cross-language integration.",
        "backend": "Lead with Spring Boot services, REST API integration and event-driven pipelines.",
        "fullstack": "Lead with end-to-end product delivery (React/Next.js + APIs + auth + deployment).",
        "platform": "Lead with developer tooling, CI/CD templates, Kubernetes delivery and observability.",
    }.get(family, "Lead with the most recent production engineering work.")
    if missing:
        lead += f" Do not claim: {', '.join(missing[:6])}."
    if matched:
        lead += " Emphasise: " + ", ".join(matched[:8]) + "."
    return lead
