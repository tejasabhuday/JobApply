"""Estimated ATS compatibility evaluator.

Everything here is an *internal estimate* from a documented heuristic. It is not
an employer's ATS score and the report always labels it that way. The evaluator
is explainable: it returns the matched/missing terms and per-component scores.

Weights (config/scoring.yaml → ats):
  required keyword coverage 30% | relevant experience 25% | semantic relevance 15%
  preferred keyword coverage 10% | project relevance 10% | parsing & formatting 10%
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from ..config import ScoringConfig
from ..matching import extract_requirements, find_keywords, tfidf_cosine
from ..models import ATSScore, JobPosting, ResumeDoc
from ..profile import KnowledgeBase
from .latex import doc_plain_text

HEADINGS = ("EDUCATION", "EXPERIENCE", "PROJECTS", "SKILLS", "PROGRAMMING SKILLS")
SECTION_ALIASES = {
    "education": ("education", "academic"),
    "experience": ("experience", "employment", "work history", "professional experience"),
    "projects": ("projects", "selected projects"),
    "skills": ("skills", "technical skills", "programming skills"),
}
REPLACEMENT_CHARS = re.compile(r"[\ufffd\uf0b7\u25a0]")
DATE_RE = re.compile(r"\b(January|February|March|April|May|June|July|August|September|October|November|December)\s+\d{4}\b")


@dataclass
class ATSContext:
    job: JobPosting
    kb: KnowledgeBase
    scoring: ScoringConfig


def score_doc(
    doc: ResumeDoc,
    ctx: ATSContext,
    *,
    pdf_text: str | None = None,
    validation_ok: bool | None = None,
) -> ATSScore:
    """Score a structured resume (optionally against its extracted PDF text)."""

    text = pdf_text if pdf_text is not None else doc_plain_text(doc)
    lowered = text.lower()
    req = extract_requirements(ctx.job, ctx.kb)

    required = req.required or req.preferred
    preferred = [k for k in req.preferred if k not in required]
    matched_required = [k for k in required if _present(k, lowered)]
    missing_required = [k for k in required if k not in matched_required]
    matched_preferred = [k for k in preferred if _present(k, lowered)]
    missing_preferred = [k for k in preferred if k not in matched_preferred]

    no_requirements = not required
    req_cov = len(matched_required) / max(len(required), 1) if required else 0.3
    pref_cov = len(matched_preferred) / max(len(preferred), 1) if preferred else (1.0 if matched_required else 0.2)

    # Relevant experience: evidenced achievements in the resume that overlap the JD.
    achievement_hits = sum(
        1 for kw in {*required, *preferred} if _present(kw, lowered) and _present(kw, _achievement_text(ctx.kb))
    )
    # A JD routinely lists 10-20 terms; requiring all of them for a full
    # experience score is not a real ATS behaviour. Six well-covered
    # requirements is treated as full coverage, and the documented cap is
    # surfaced in the notes.
    exp_component = min(achievement_hits / max(min(len(required), 6), 1), 1.0)
    exp_component = 0.6 * exp_component + 0.4 * min(len(doc.experience) / 3, 1.0)

    # Long résumé vs short JD cosine is inherently small; scale documented in
    # matching.CHUNK_COSINE_SCALE. This is an estimate, not a promise.
    semantic = min(1.0, tfidf_cosine(ctx.job.description_text[:6000], text) * 4.0)

    project_text = " ".join(p.name + " " + p.description for p in doc.projects).lower()
    project_coverage = (
        len([k for k in required if _present(k, project_text)]) / max(min(len(required), 4), 1) if required else 0.0
    )
    project_component = min(project_coverage, 1.0) if doc.projects else 0.0

    parsing_issues: list[str] = []
    parsing_component = 1.0
    if validation_ok is False:
        parsing_component -= 0.4
        parsing_issues.append("resume validation failed")
    if REPLACEMENT_CHARS.search(text):
        parsing_component -= 0.2
        parsing_issues.append("replacement/glyph characters in extracted text")
    present_sections = [s for s, aliases in SECTION_ALIASES.items() if any(a in lowered for a in aliases)]
    if len(present_sections) < 4:
        parsing_component -= 0.1 * (4 - len(present_sections))
        parsing_issues.append(f"only {len(present_sections)}/4 standard sections detected")
    if not DATE_RE.search(text):
        parsing_component -= 0.15
        parsing_issues.append("no month-year dates detected")
    if len(text) < 400:
        parsing_component -= 0.3
        parsing_issues.append("very little extractable text")
    parsing_component = max(parsing_component, 0.0)

    w = ctx.scoring.ats
    total_weight = sum(vars(w).values()) or 1.0
    components = {
        "required_keywords": req_cov,
        "relevant_experience": exp_component,
        "semantic_relevance": semantic,
        "preferred_keywords": pref_cov,
        "project_relevance": project_component,
        "parsing_formatting": parsing_component,
    }
    weights = {
        "required_keywords": w.required_keywords,
        "relevant_experience": w.relevant_experience,
        "semantic_relevance": w.semantic_relevance,
        "preferred_keywords": w.preferred_keywords,
        "project_relevance": w.project_relevance,
        "parsing_formatting": w.parsing_formatting,
    }
    total = round(100 * sum(components[k] * weights[k] for k in components) / total_weight, 1)
    return ATSScore(
        total=total,
        components={k: round(v, 3) for k, v in components.items()},
        matched_required=matched_required,
        missing_required=missing_required,
        matched_preferred=matched_preferred,
        missing_preferred=missing_preferred,
        parsing_issues=parsing_issues,
        notes=[
            "Internal compatibility estimate from a documented heuristic; not an employer ATS score.",
            "Score is computed from the text extracted from the generated PDF.",
            "Experience coverage saturates at 6 covered requirements; project relevance saturates at 4.",
            *(["JD exposes no detectable requirements; keyword components are conservative (0.3)."] if no_requirements else []),
        ],
    )


def _present(term: str, lowered_text: str) -> bool:
    if len(term) <= 2:
        return False
    return re.search(r"(?<![a-z0-9])" + re.escape(term) + r"(?![a-z0-9])", lowered_text) is not None


def _achievement_text(kb: KnowledgeBase) -> str:
    return " ".join(
        f"{a.title} {a.contribution} {' '.join(a.ats_keywords)} {' '.join(a.technologies)}"
        for a in kb.usable_achievements()
    ).lower()


def suggest_keyword_additions(score: ATSScore, kb: KnowledgeBase, limit: int = 8) -> list[str]:
    """Terms the JD wants that the knowledge base genuinely evidences."""

    kb_blob = _achievement_text(kb) + " " + " ".join(s.name.lower() for s in kb.skills)
    out = []
    for term in score.missing_required + score.missing_preferred:
        if _present(term, kb_blob):
            out.append(term)
        if len(out) >= limit:
            break
    return out


__all__ = ["ATSContext", "score_doc", "suggest_keyword_additions", "find_keywords", "HEADINGS"]
