"""Career knowledge base: load, validate, version and approve claims."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

from .models import (
    Achievement,
    Contact,
    Education,
    Employment,
    Preferences,
    Project,
    ScreeningAnswer,
    Skill,
    utcnow,
)
from .paths import PROFILE_DIR, ensure_dirs
from .seed import ACHIEVEMENTS, CANDIDATE, EVIDENCE, PROJECTS, SCREENING_ANSWERS, UNKNOWN_FACTS

PROFILE_FILES = (
    "candidate.json",
    "projects.json",
    "achievements.json",
    "evidence.json",
    "screening_answers.json",
    "approval_queue.json",
)


class ProfileNotInitialised(RuntimeError):
    pass


def _read(path: Path) -> Any:
    if not path.exists():
        return None
    with path.open("r", encoding="utf-8") as fh:
        return json.load(fh)


def _write(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    with tmp.open("w", encoding="utf-8") as fh:
        json.dump(data, fh, indent=2, sort_keys=True)
        fh.write("\n")
    tmp.replace(path)


def seed_profile(profile_dir: Path | None = None, *, force: bool = False) -> list[str]:
    """Create profile files from the curated seed if absent. Idempotent."""

    pdir = Path(profile_dir or PROFILE_DIR)
    pdir.mkdir(parents=True, exist_ok=True)
    written: list[str] = []
    payloads = {
        "candidate.json": {**CANDIDATE, "known_facts": dict(UNKNOWN_FACTS), "updated_at": utcnow()},
        "projects.json": PROJECTS,
        "achievements.json": ACHIEVEMENTS,
        "evidence.json": EVIDENCE,
        "screening_answers.json": SCREENING_ANSWERS,
        "approval_queue.json": {
            "generated_at": utcnow(),
            "pending": [a["id"] for a in ACHIEVEMENTS if a["approval_state"] == "pending"],
            "decisions": {},
        },
    }
    for name, data in payloads.items():
        path = pdir / name
        if path.exists() and not force:
            continue
        _write(path, data)
        written.append(str(path))
    return written


class KnowledgeBase:
    """Validated, versioned view of the profile directory."""

    def __init__(self, profile_dir: Path | None = None) -> None:
        self.dir = Path(profile_dir or PROFILE_DIR)
        if not (self.dir / "candidate.json").exists():
            raise ProfileNotInitialised(
                f"{self.dir} is empty — run `python scripts/setup.py` (or job-apply --profile-sync) first"
            )
        candidate = _read(self.dir / "candidate.json") or {}
        self.contact = Contact(**candidate["contact"])
        self.headline = candidate.get("headline", "")
        self.summary = candidate.get("summary", "")
        self.education = [Education(**e) for e in candidate.get("education", [])]
        self.employment = [Employment(**e) for e in candidate.get("employment", [])]
        self.skills = [Skill(**s) for s in candidate.get("skills", [])]
        self.preferences = Preferences(**candidate.get("preferences", {}))
        self.known_facts: dict[str, Any] = candidate.get("known_facts", {})
        self.projects = [Project(**p) for p in (_read(self.dir / "projects.json") or [])]
        self.achievements = [Achievement(**a) for a in (_read(self.dir / "achievements.json") or [])]
        self.evidence = {e["id"]: e for e in (_read(self.dir / "evidence.json") or [])}
        self.screening = [ScreeningAnswer(**s) for s in (_read(self.dir / "screening_answers.json") or [])]
        self._validate()

    # -- validation -----------------------------------------------------
    def _validate(self) -> None:
        ids = [a.id for a in self.achievements]
        dupes = {i for i in ids if ids.count(i) > 1}
        if dupes:
            raise ValueError(f"duplicate achievement ids: {dupes}")
        project_ids = {p.id for p in self.projects}
        problems: list[str] = []
        for ach in self.achievements:
            if ach.project_id not in project_ids:
                problems.append(f"{ach.id}: unknown project {ach.project_id}")
            for ev_id in ach.evidence_ids:
                if ev_id not in self.evidence:
                    problems.append(f"{ach.id}: unknown evidence {ev_id}")
        if problems:
            raise ValueError("; ".join(problems))

    # -- queries --------------------------------------------------------
    @property
    def version(self) -> str:
        payload = json.dumps(
            [a.model_dump() for a in self.achievements] + [p.model_dump() for p in self.projects],
            sort_keys=True,
        )
        return hashlib.sha256(payload.encode()).hexdigest()[:12]

    def usable_achievements(self, *, allow_generalised: bool = True) -> list[Achievement]:
        return [a for a in self.achievements if a.usable(allow_generalised=allow_generalised)]

    def pending_achievements(self) -> list[Achievement]:
        return [a for a in self.achievements if a.approval_state == "pending"]

    def by_id(self, ach_id: str) -> Achievement | None:
        return next((a for a in self.achievements if a.id == ach_id), None)

    def project(self, project_id: str) -> Project | None:
        return next((p for p in self.projects if p.id == project_id), None)

    def employment_for(self, project_id: str) -> Employment | None:
        return next((e for e in self.employment if project_id in e.project_ids), None)

    def evidence_quote(self, ach: Achievement) -> str:
        quotes = [self.evidence[e].get("quote", "") for e in ach.evidence_ids if e in self.evidence]
        return " ".join(quotes)

    def fact(self, key: str) -> Any:
        """Return an approved screening fact or raise if genuinely unknown."""

        for ans in self.screening:
            if ans.key == key and ans.verified:
                return ans.answer
        if key in self.known_facts and self.known_facts[key] is not None:
            return self.known_facts[key]
        raise MissingFactError(key)

    def all_skill_names(self) -> list[str]:
        return [s.name for s in self.skills]

    def save(self) -> None:
        _write(self.dir / "achievements.json", [a.model_dump() for a in self.achievements])
        _write(self.dir / "projects.json", [p.model_dump() for p in self.projects])
        _write(self.dir / "screening_answers.json", [s.model_dump() for s in self.screening])
        cand_path = self.dir / "candidate.json"
        candidate = _read(cand_path) or {}
        candidate.update(
            {
                "contact": self.contact.model_dump(),
                "headline": self.headline,
                "summary": self.summary,
                "education": [e.model_dump() for e in self.education],
                "employment": [e.model_dump() for e in self.employment],
                "skills": [s.model_dump() for s in self.skills],
                "preferences": self.preferences.model_dump(),
                "known_facts": self.known_facts,
                "updated_at": utcnow(),
            }
        )
        _write(cand_path, candidate)


class MissingFactError(KeyError):
    """A screening question needs a fact the candidate has not provided."""

    def __init__(self, key: str) -> None:
        super().__init__(key)
        self.key = key

    def __str__(self) -> str:
        return f"candidate fact not provided: {self.key}"


# ---------------------------------------------------------------------------
# Approval workflow
# ---------------------------------------------------------------------------


def queue_pending(kb: KnowledgeBase) -> dict[str, Any]:
    return {
        "generated_at": utcnow(),
        "pending": [
            {
                "id": a.id,
                "title": a.title,
                "project_id": a.project_id,
                "disclosure": a.disclosure,
                "metrics": [
                    {"label": m.label, "value": m.value, "approved_for_external": m.approved_for_external}
                    for m in a.metrics
                ],
                "evidence_ids": a.evidence_ids,
                "current_bullet": a.best_bullet(),
                "proposed_metrics_approved": [m.label for m in a.metrics if m.approved_for_external],
            }
            for a in kb.pending_achievements()
        ],
    }


def apply_decisions(
    kb: KnowledgeBase,
    decisions: list[dict[str, Any]],
    *,
    reviewer: str = "candidate",
    db: Any | None = None,
) -> list[str]:
    """Apply batch approval decisions. Returns a human-readable changelog."""

    changes: list[str] = []
    by_id = {a.id: a for a in kb.achievements}
    for decision in decisions:
        ach_id = decision.get("id")
        action = decision.get("action")
        if ach_id not in by_id:
            changes.append(f"skip unknown achievement {ach_id}")
            continue
        ach = by_id[ach_id]
        previous = ach.approval_state
        if action in {"approve", "reject"}:
            ach.approval_state = "approved" if action == "approve" else "rejected"
            ach.approved_by = reviewer
            ach.approved_at = utcnow()
        elif action == "edit":
            new_text = decision.get("bullet")
            if new_text:
                ach.bullet_variants = [new_text, *ach.bullet_variants]
            if decision.get("disclosure"):
                ach.disclosure = decision["disclosure"]
            ach.approval_state = "approved"
            ach.approved_by = reviewer
            ach.approved_at = utcnow()
        elif action == "sanitise":
            ach.disclosure = "generalised"
            ach.sanitised = True
            ach.approval_state = "approved"
            ach.approved_by = reviewer
            ach.approved_at = utcnow()
        elif action == "hold":
            ach.approval_state = "pending"
            changes.append(f"held {ach_id}")
            continue
        else:
            changes.append(f"skip {ach_id}: unknown action {action!r}")
            continue
        for metric in ach.metrics:
            if decision.get("approve_metrics"):
                metric.approved_for_external = True
        if decision.get("disclosure"):
            ach.disclosure = decision["disclosure"]
        changes.append(f"{ach_id}: {previous} -> {ach.approval_state} ({ach.disclosure})")
        if db is not None:
            db.log_approval(
                ach_id,
                action,
                previous,
                ach.approval_state,
                ach.disclosure,
                reviewer,
                decision.get("reason"),
            )
            db.upsert_achievement(ach)
    kb.save()
    return changes


def merge_achievement(kb: KnowledgeBase, candidate: dict[str, Any], *, reviewer: str) -> tuple[bool, str]:
    """Insert a newly discovered achievement unless it duplicates an existing one.

    Duplicate detection: identical id, or >=0.86 token Jaccard similarity on
    (title + contribution) against an achievement of the same project.
    """

    ach = Achievement(**candidate)
    if any(a.id == ach.id for a in kb.achievements):
        return False, f"duplicate id {ach.id}"
    for existing in kb.achievements:
        if existing.project_id != ach.project_id:
            continue
        sim = jaccard(f"{existing.title} {existing.contribution}", f"{ach.title} {ach.contribution}")
        if sim >= 0.86:
            return False, f"duplicate of {existing.id} (similarity {sim:.2f})"
    ach.approval_state = "pending"
    ach.approved_by = reviewer
    ach.approved_at = None
    kb.achievements.append(ach)
    kb.save()
    return True, f"queued {ach.id} for approval"


def jaccard(a: str, b: str) -> float:
    ta = set(_tokens(a))
    tb = set(_tokens(b))
    if not ta or not tb:
        return 0.0
    return len(ta & tb) / len(ta | tb)


def _tokens(text: str) -> list[str]:
    import re

    return re.findall(r"[a-z0-9+#.]{2,}", text.lower())


def ensure_profile() -> KnowledgeBase:
    ensure_dirs()
    seed_profile()
    return KnowledgeBase()
