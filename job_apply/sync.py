"""Incremental career-profile synchronisation.

Only allow-listed sources from ``config/approved_sources.yaml`` are read. Each
source records a hash/mtime/git-head so unchanged content is skipped. New claims
are queued for approval, never auto-published, unless the source is explicitly
marked ``auto_approve_disclosure`` *and* the claim is already evidenced.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import subprocess
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path

from .config import ApprovedSource, Settings
from .db import Database
from .http import HttpClient
from .models import Achievement, Evidence, utcnow
from .profile import KnowledgeBase, merge_achievement
from .safety import assert_externally_safe, find_confidential, neutralise_untrusted_text, scan_untrusted_text

log = logging.getLogger(__name__)


@dataclass
class SyncReport:
    checked: list[str] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)
    changed: list[str] = field(default_factory=list)
    new_achievements: list[str] = field(default_factory=list)
    duplicates: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)


def _expand(path: str) -> Path:
    return Path(os.path.expanduser(path)).resolve()


def _denied(path: Path, deny_globs: Iterable[str]) -> bool:
    import fnmatch

    text = str(path)
    return any(fnmatch.fnmatch(text, pat.replace("**/", "*")) or fnmatch.fnmatch(text, pat) for pat in deny_globs)


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def git_head(path: Path) -> str | None:
    try:
        out = subprocess.run(  # noqa: S603 - fixed argv, no shell
            ["git", "-C", str(path), "rev-parse", "HEAD"],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return out.stdout.strip() if out.returncode == 0 else None


def sync_all(
    settings: Settings,
    kb: KnowledgeBase,
    db: Database,
    *,
    client: HttpClient | None = None,
    dry_run: bool = False,
) -> SyncReport:
    report = SyncReport()
    own_client = client is None
    client = client or HttpClient()
    for source in settings.sources.sources:
        try:
            if source.type in {"resume_pdf", "work_report", "markdown", "directory"}:
                _sync_file_source(source, settings, kb, db, report, dry_run=dry_run)
            elif source.type == "git_repo":
                _sync_git_source(source, settings, kb, db, report, dry_run=dry_run)
            elif source.type == "github_repo":
                _sync_github_source(source, settings, kb, db, report, client=client, dry_run=dry_run)
            else:
                report.errors.append(f"unknown source type {source.type!r}")
        except Exception as exc:  # noqa: BLE001 - one bad source must not end a sync
            report.errors.append(f"{source.id}: {exc.__class__.__name__}: {exc}")
    if own_client:
        client.close()
    return report


def _sync_file_source(
    source: ApprovedSource,
    settings: Settings,
    kb: KnowledgeBase,
    db: Database,
    report: SyncReport,
    *,
    dry_run: bool,
) -> None:
    if not source.path:
        report.errors.append(f"{source.id}: missing path")
        return
    path = _expand(source.path)
    report.checked.append(source.id)
    if not path.exists():
        report.skipped.append(f"{source.id}: not found")
        return
    if _denied(path, settings.sources.deny_globs):
        report.skipped.append(f"{source.id}: denied by allowlist globs")
        return
    digest = sha256_file(path)
    previous = db.get_sync_state(source.id)
    if previous and previous.get("sha256") == digest and not dry_run:
        report.skipped.append(f"{source.id}: unchanged")
        return
    report.changed.append(source.id)
    if dry_run:
        return
    db.set_sync_state(
        source.id,
        path=str(path),
        sha256=digest,
        mtime=path.stat().st_mtime,
        payload_json=json.dumps({"type": source.type, "confidentiality": source.confidentiality}),
    )
    # A changed resume/report is evidence: record it, and require the extraction
    # step (agent-driven) to propose achievements. Nothing is auto-published.
    evidence_id = f"ev-sync-{source.id}"
    if evidence_id not in kb.evidence:
        kb.evidence[evidence_id] = Evidence(
            id=evidence_id,
            source_type="resume_pdf" if source.type == "resume_pdf" else "work_report",
            location=str(path),
            quote=f"source synchronised ({digest[:12]})",
            confidentiality="public" if source.confidentiality == "public" else "internal",
            sha256=digest,
        ).model_dump()
        (Path(kb.dir) / "evidence.json").write_text(
            json.dumps(list(kb.evidence.values()), indent=2, sort_keys=True), encoding="utf-8"
        )
        report.notes.append(f"{source.id}: registered evidence {evidence_id}")


def _sync_git_source(
    source: ApprovedSource,
    settings: Settings,
    kb: KnowledgeBase,
    db: Database,
    report: SyncReport,
    *,
    dry_run: bool,
) -> None:
    """Local repository the candidate authorised. Reads commit metadata only."""

    if not source.path:
        report.errors.append(f"{source.id}: missing path")
        return
    path = _expand(source.path)
    report.checked.append(source.id)
    if _denied(path, settings.sources.deny_globs):
        report.skipped.append(f"{source.id}: denied by allowlist globs")
        return
    head = git_head(path)
    if head is None:
        report.skipped.append(f"{source.id}: not a git repository")
        return
    previous = db.get_sync_state(source.id)
    if previous and previous.get("git_head") == head and not dry_run:
        report.skipped.append(f"{source.id}: unchanged ({head[:8]})")
        return
    report.changed.append(source.id)
    if dry_run:
        return
    db.set_sync_state(source.id, path=str(path), git_head=head)
    report.notes.append(f"{source.id}: git head {head[:8]} — run achievement extraction to propose claims")


def _sync_github_source(
    source: ApprovedSource,
    settings: Settings,
    kb: KnowledgeBase,
    db: Database,
    report: SyncReport,
    *,
    client: HttpClient,
    dry_run: bool,
) -> None:
    """Enumerate the candidate's *public* repositories. No private repos, no code copies."""

    if source.repo != "TejasAbhuday12":
        # Only the explicitly authorised account is enumerated.
        report.skipped.append(f"{source.id}: account {source.repo!r} not authorised in code")
        return
    if not settings.github_token:
        report.notes.append(f"{source.id}: GITHUB_TOKEN not set — skipped")
        return
    report.checked.append(source.id)
    headers = {"Authorization": f"Bearer {settings.github_token}", "Accept": "application/vnd.github+json"}
    try:
        repos = client.get_json("https://api.github.com/user/repos?per_page=100&affiliation=owner", headers=headers)
    except Exception as exc:  # noqa: BLE001
        report.errors.append(f"{source.id}: github listing failed: {exc}")
        return
    public = [r for r in repos if not r.get("private") and not r.get("fork")]
    payload = {r["full_name"]: {"pushed_at": r.get("pushed_at"), "description": r.get("description"), "html_url": r.get("html_url"), "language": r.get("language")} for r in public}
    digest = hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()
    previous = db.get_sync_state(source.id)
    if previous and previous.get("sha256") == digest and not dry_run:
        report.skipped.append(f"{source.id}: unchanged ({len(public)} public repos)")
        return
    report.changed.append(source.id)
    if dry_run:
        return
    db.set_sync_state(source.id, sha256=digest, payload_json=json.dumps(payload))
    report.notes.append(f"{source.id}: {len(public)} public repositories observed; no new claims auto-added")


def propose_achievements_from_text(
    kb: KnowledgeBase,
    db: Database,
    *,
    text: str,
    project_id: str,
    evidence_id: str,
    reviewer: str = "profile-sync",
) -> tuple[list[str], list[str]]:
    """Deterministically split a bulleted document into candidate achievements.

    This is the *extraction* step the agent then annotates. Claims are queued
    with ``approval_state="pending"`` and are unusable until approved.
    """

    lines = [ln.strip() for ln in neutralise_untrusted_text(text).splitlines()]
    bullets = [ln for ln in lines if re.match(r"^[-*+]\s+|^\d+[.)]\s+|^[A-Z][^.]{20,240}\.$", ln)]
    project = kb.project(project_id)
    if project is not None:
        db.upsert_project(project)
    created: list[str] = []
    duplicates: list[str] = []
    for i, raw in enumerate(bullets[:40]):
        claim = re.sub(r"^[-*+]\s+|^\d+[.)]\s+", "", raw).strip()
        if len(claim) < 25 or len(claim) > 400:
            continue
        if scan_untrusted_text(claim):
            continue
        candidate = Achievement(
            id=f"ach-sync-{project_id}-{i:03d}",
            project_id=project_id,
            title=claim[:70],
            employer_classification="professional",
            problem="(to be completed by the candidate during approval)",
            contribution=claim,
            evidence_ids=[evidence_id],
            status="unknown",
            target_roles=[],
            disclosure="internal_only",
            factual_verified=False,
            approval_state="pending",
            bullet_variants=[claim],
        ).model_dump()
        ok, msg = merge_achievement(kb, candidate, reviewer=reviewer)
        (created if ok else duplicates).append(msg)
        if ok:
            ach = kb.by_id(candidate["id"])
            if ach:
                db.upsert_achievement(ach)
    return created, duplicates


def redact_for_external(text: str) -> str:
    """Replace confidential markers with generic wording (for approved reuse)."""

    replacements = {
        "itaap": "enterprise",
        "philips": "a global health-technology company",
        "genesys sip agent": "telephony SIP agent",
        "cbot": "the voice assistant",
        "irhs": "healthcare support",
    }
    out = text
    for term, repl in replacements.items():
        out = re.sub(re.escape(term), repl, out, flags=re.I)
    if find_confidential(out):
        raise ValueError("redaction incomplete")
    assert_externally_safe(out)
    return out


def sync_summary(report: SyncReport) -> str:
    return (
        f"checked={len(report.checked)} changed={len(report.changed)} skipped={len(report.skipped)} "
        f"new={len(report.new_achievements)} errors={len(report.errors)} at={utcnow()}"
    )


def _noop() -> None:  # pragma: no cover - keeps type checkers quiet about unused imports
    _ = find_confidential


__all__ = ["SyncReport", "git_head", "propose_achievements_from_text", "redact_for_external", "sha256_file", "sync_all", "sync_summary"]
