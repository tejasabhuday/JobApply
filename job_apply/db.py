"""SQLite persistence with idempotent, transactional state transitions."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .models import (
    Achievement,
    JobPosting,
    MatchResult,
    PlatformCapability,
    Project,
    ResumeAudit,
    ScreeningAnswer,
    Skill,
    utcnow,
)
from .paths import DB_PATH, ensure_dirs

MIGRATIONS = Path(__file__).resolve().parent / "migrations"


def _connect(path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(path, timeout=30, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA busy_timeout=30000")
    return conn


class Database:
    def __init__(self, path: Path | None = None) -> None:
        ensure_dirs()
        self.path = Path(path or DB_PATH)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._apply_migrations()

    def _apply_migrations(self) -> None:
        with self.conn() as conn:
            conn.execute("CREATE TABLE IF NOT EXISTS schema_migrations (version TEXT PRIMARY KEY, applied_at TEXT NOT NULL)")
            applied = {r["version"] for r in conn.execute("SELECT version FROM schema_migrations")}
            for sql_file in sorted(MIGRATIONS.glob("*.sql")):
                if sql_file.stem in applied:
                    continue
                # Local, repository-controlled migration files only (see MIGRATIONS).
                conn.executescript(sql_file.read_text(encoding="utf-8"))  # noqa: S608
                # Concurrent first-time starts can race here; the DDL above is
                # idempotent (IF NOT EXISTS), so insert-or-ignore is correct.
                conn.execute(
                    "INSERT OR IGNORE INTO schema_migrations (version, applied_at) VALUES (?, ?)",
                    (sql_file.stem, utcnow()),
                )

    @contextmanager
    def conn(self) -> Iterator[sqlite3.Connection]:
        conn = _connect(self.path)
        try:
            yield conn
        finally:
            conn.close()

    @contextmanager
    def tx(self) -> Iterator[sqlite3.Connection]:
        """Explicit transaction: all-or-nothing, safe for concurrent runs."""

        conn = _connect(self.path)
        try:
            conn.execute("BEGIN IMMEDIATE")
            yield conn
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise
        finally:
            conn.close()

    # ---------------- profile / knowledge base ----------------
    def save_profile(self, profile: dict[str, Any], version: str) -> None:
        contact = profile.get("contact", {})
        prefs = profile.get("preferences", {})
        with self.tx() as conn:
            conn.execute(
                """INSERT INTO candidate_profiles
                   (id, full_name, email, phone, location, linkedin, github, portfolio,
                    preferences_json, profile_json, version, updated_at)
                   VALUES ('self',?,?,?,?,?,?,?,?,?,?,?)
                   ON CONFLICT(id) DO UPDATE SET
                     full_name=excluded.full_name, email=excluded.email, phone=excluded.phone,
                     location=excluded.location, linkedin=excluded.linkedin, github=excluded.github,
                     portfolio=excluded.portfolio, preferences_json=excluded.preferences_json,
                     profile_json=excluded.profile_json, version=excluded.version, updated_at=excluded.updated_at""",
                (
                    contact.get("full_name", ""),
                    contact.get("email", ""),
                    contact.get("phone"),
                    contact.get("location"),
                    contact.get("linkedin"),
                    contact.get("github"),
                    contact.get("portfolio"),
                    json.dumps(prefs),
                    json.dumps(profile, sort_keys=True),
                    version,
                    utcnow(),
                ),
            )

    def upsert_project(self, project: Project) -> None:
        with self.tx() as conn:
            conn.execute(
                """INSERT INTO projects (id, name, employer, employer_classification, disclosure, status,
                                         tech_json, payload_json, updated_at)
                   VALUES (?,?,?,?,?,?,?,?,?)
                   ON CONFLICT(id) DO UPDATE SET name=excluded.name, employer=excluded.employer,
                     employer_classification=excluded.employer_classification, disclosure=excluded.disclosure,
                     status=excluded.status, tech_json=excluded.tech_json, payload_json=excluded.payload_json,
                     updated_at=excluded.updated_at""",
                (
                    project.id,
                    project.name,
                    project.employer,
                    project.employer_classification,
                    project.disclosure,
                    project.status,
                    json.dumps(project.tech),
                    project.model_dump_json(),
                    utcnow(),
                ),
            )

    def upsert_achievement(self, ach: Achievement) -> None:
        with self.tx() as conn:
            conn.execute(
                """INSERT INTO achievements (id, project_id, title, employer_classification, status, disclosure,
                                              factual_verified, approval_state, confidence, payload_json, updated_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?)
                   ON CONFLICT(id) DO UPDATE SET project_id=excluded.project_id, title=excluded.title,
                     employer_classification=excluded.employer_classification, status=excluded.status,
                     disclosure=excluded.disclosure, factual_verified=excluded.factual_verified,
                     approval_state=excluded.approval_state, confidence=excluded.confidence,
                     payload_json=excluded.payload_json, updated_at=excluded.updated_at""",
                (
                    ach.id,
                    ach.project_id,
                    ach.title,
                    ach.employer_classification,
                    ach.status,
                    ach.disclosure,
                    int(ach.factual_verified),
                    ach.approval_state,
                    ach.confidence,
                    ach.model_dump_json(),
                    utcnow(),
                ),
            )

    def log_approval(
        self,
        achievement_id: str,
        action: str,
        previous_state: str | None,
        new_state: str,
        disclosure: str | None,
        reviewer: str,
        reason: str | None = None,
    ) -> None:
        with self.tx() as conn:
            conn.execute(
                """INSERT INTO achievement_approvals
                   (achievement_id, action, previous_state, new_state, disclosure, reviewer, reason, created_at)
                   VALUES (?,?,?,?,?,?,?,?)""",
                (achievement_id, action, previous_state, new_state, disclosure, reviewer, reason, utcnow()),
            )

    def upsert_skill(self, skill: Skill) -> None:
        with self.tx() as conn:
            conn.execute(
                """INSERT INTO skills (name, category, proficiency, years, evidence_ids_json, last_used)
                   VALUES (?,?,?,?,?,?)
                   ON CONFLICT(name, category) DO UPDATE SET proficiency=excluded.proficiency,
                     years=excluded.years, evidence_ids_json=excluded.evidence_ids_json,
                     last_used=excluded.last_used""",
                (skill.name, skill.category, skill.proficiency, skill.years, json.dumps(skill.evidence_ids), skill.last_used),
            )

    def upsert_screening_answer(self, ans: ScreeningAnswer) -> None:
        with self.tx() as conn:
            conn.execute(
                """INSERT INTO screening_answers (key, question, answer, category, verified, source, updated_at)
                   VALUES (?,?,?,?,?,?,?)
                   ON CONFLICT(key) DO UPDATE SET question=excluded.question, answer=excluded.answer,
                     category=excluded.category, verified=excluded.verified, source=excluded.source,
                     updated_at=excluded.updated_at""",
                (ans.key, ans.question, ans.answer, ans.category, int(ans.verified), ans.source, ans.updated_at),
            )

    # ---------------- discovery ----------------
    def upsert_job(self, job: JobPosting) -> None:
        with self.tx() as conn:
            conn.execute(
                """INSERT INTO companies (id, name, normalized_name, careers_url, ats_platform, first_seen, last_seen)
                   VALUES (?,?,?,?,?,?,?)
                   ON CONFLICT(id) DO UPDATE SET last_seen=excluded.last_seen,
                     careers_url=COALESCE(excluded.careers_url, companies.careers_url),
                     ats_platform=COALESCE(excluded.ats_platform, companies.ats_platform)""",
                (
                    _slug(job.company),
                    job.company,
                    _slug(job.company),
                    job.source_url,
                    job.source,
                    utcnow(),
                    utcnow(),
                ),
            )
            conn.execute(
                """INSERT INTO jobs (id, fingerprint, source, company, title, location, source_url, apply_url,
                                     requisition_id, description_text, posted_at, posted_at_unknown,
                                     verified_at, active, payload_json, discovered_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                   ON CONFLICT(id) DO UPDATE SET fingerprint=excluded.fingerprint, title=excluded.title,
                     location=excluded.location, apply_url=excluded.apply_url, requisition_id=excluded.requisition_id,
                     description_text=excluded.description_text, posted_at=excluded.posted_at,
                     posted_at_unknown=excluded.posted_at_unknown, verified_at=excluded.verified_at,
                     active=excluded.active, payload_json=excluded.payload_json""",
                (
                    job.id,
                    job.fingerprint,
                    job.source,
                    job.company,
                    job.title,
                    job.location,
                    job.source_url,
                    job.apply_url,
                    job.requisition_id,
                    job.description_text,
                    job.posted_at.isoformat() if job.posted_at else None,
                    int(job.posted_at_unknown),
                    job.verified_at,
                    None if job.active is None else int(job.active),
                    job.model_dump_json(),
                    job.discovered_at,
                ),
            )
            conn.execute("DELETE FROM job_search WHERE job_id = ?", (job.id,))
            conn.execute(
                "INSERT INTO job_search (job_id, title, company, description) VALUES (?,?,?,?)",
                (job.id, job.title, job.company, job.description_text[:20000]),
            )

    def mark_job_verified(self, job_id: str, active: bool) -> None:
        with self.tx() as conn:
            conn.execute(
                "UPDATE jobs SET active = ?, verified_at = ? WHERE id = ?",
                (int(active), utcnow(), job_id),
            )

    def save_match(self, match: MatchResult) -> None:
        with self.tx() as conn:
            conn.execute(
                """INSERT INTO job_match_scores (job_id, score, verdict, role_family, payload_json, computed_at)
                   VALUES (?,?,?,?,?,?)
                   ON CONFLICT(job_id) DO UPDATE SET score=excluded.score, verdict=excluded.verdict,
                     role_family=excluded.role_family, payload_json=excluded.payload_json, computed_at=excluded.computed_at""",
                (match.job_id, match.score, match.verdict, match.role_family, match.model_dump_json(), utcnow()),
            )
            conn.execute(
                """INSERT INTO job_requirements (job_id, required_json, preferred_json, experience_required, mandatory_concerns_json)
                   VALUES (?,?,?,?,?)
                   ON CONFLICT(job_id) DO UPDATE SET required_json=excluded.required_json,
                     preferred_json=excluded.preferred_json, experience_required=excluded.experience_required,
                     mandatory_concerns_json=excluded.mandatory_concerns_json""",
                (
                    match.job_id,
                    json.dumps(match.matched_skills),
                    json.dumps(match.missing_requirements),
                    "",
                    json.dumps(match.mandatory_concerns),
                ),
            )

    def existing_fingerprints(self) -> dict[str, str]:
        with self.conn() as conn:
            return {r["fingerprint"]: r["id"] for r in conn.execute("SELECT fingerprint, id FROM jobs")}

    def active_jobs(self, limit: int = 500) -> list[JobPosting]:
        with self.conn() as conn:
            rows = conn.execute(
                "SELECT payload_json FROM jobs WHERE active IS NOT 0 ORDER BY discovered_at DESC LIMIT ?", (limit,)
            ).fetchall()
        return [JobPosting.model_validate_json(r["payload_json"]) for r in rows]

    # ---------------- resumes ----------------
    def save_resume_version(self, resume_id: str, audit: ResumeAudit, role_family: str) -> None:
        with self.tx() as conn:
            conn.execute(
                """INSERT INTO resume_versions (id, job_id, role_family, company, target_role, pdf_path, tex_path,
                                                 pdf_sha256, ats_before, ats_after, achievement_ids_json,
                                                 audit_json, created_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)
                   ON CONFLICT(id) DO UPDATE SET pdf_path=excluded.pdf_path, tex_path=excluded.tex_path,
                     pdf_sha256=excluded.pdf_sha256, ats_before=excluded.ats_before, ats_after=excluded.ats_after,
                     achievement_ids_json=excluded.achievement_ids_json, audit_json=excluded.audit_json""",
                (
                    resume_id,
                    audit.job_id,
                    role_family,
                    audit.company,
                    audit.target_role,
                    audit.pdf_path,
                    audit.tex_path,
                    audit.pdf_sha256,
                    audit.ats_before,
                    audit.ats_after,
                    json.dumps(audit.selected_achievement_ids),
                    audit.model_dump_json(),
                    utcnow(),
                ),
            )

    # ---------------- applications ----------------
    def application_exists(self, job_id: str) -> bool:
        with self.conn() as conn:
            row = conn.execute("SELECT 1 FROM applications WHERE job_id = ?", (job_id,)).fetchone()
        return row is not None

    def create_application(self, job: JobPosting, match: MatchResult | None, resume_id: str | None, mode: str) -> str:
        app_id = hashlib.sha256(f"{job.id}:{job.source_url}".encode()).hexdigest()[:20]
        with self.tx() as conn:
            conn.execute(
                """INSERT INTO applications (id, job_id, company, title, location, source, apply_url, requisition_id,
                                             discovery_date, match_score, resume_version_id, status, mode, updated_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                   ON CONFLICT(job_id) DO UPDATE SET updated_at=excluded.updated_at""",
                (
                    app_id,
                    job.id,
                    job.company,
                    job.title,
                    job.location,
                    job.source,
                    job.apply_url,
                    job.requisition_id,
                    job.discovered_at,
                    match.score if match else None,
                    resume_id,
                    "discovered",
                    mode,
                    utcnow(),
                ),
            )
            conn.execute(
                "INSERT INTO application_events (application_id, event, detail, created_at) VALUES (?,?,?,?)",
                (app_id, "discovered", f"mode={mode}", utcnow()),
            )
        return app_id

    def transition_application(self, app_id: str, status: str, *, detail: str | None = None, **fields: Any) -> None:
        if status not in _STATUS_SET:
            raise ValueError(f"unknown application status: {status}")
        allowed = {
            "confirmation_ref",
            "confirmation_evidence",
            "failure_reason",
            "application_date",
            "screening_json",
            "ats_before",
            "ats_after",
            "resume_version_id",
            "follow_up_date",
        }
        unknown = set(fields) - allowed
        if unknown:
            raise ValueError(f"unsupported application fields: {sorted(unknown)}")
        values = {
            "confirmation_ref": fields.get("confirmation_ref"),
            "confirmation_evidence": fields.get("confirmation_evidence"),
            "failure_reason": fields.get("failure_reason"),
            "application_date": fields.get("application_date"),
            "screening_json": fields.get("screening_json"),
            "ats_before": fields.get("ats_before"),
            "ats_after": fields.get("ats_after"),
            "resume_version_id": fields.get("resume_version_id"),
            "follow_up_date": fields.get("follow_up_date"),
        }
        params: list[Any] = [status, utcnow(), *values.values(), app_id]
        # Every value is a bound parameter; COALESCE keeps existing values when a
        # caller omits a field, so no SQL identifiers are ever interpolated.
        with self.tx() as conn:
            conn.execute(
                "UPDATE applications SET status = ?, updated_at = ?, "
                "confirmation_ref = COALESCE(?, confirmation_ref), "
                "confirmation_evidence = COALESCE(?, confirmation_evidence), "
                "failure_reason = COALESCE(?, failure_reason), "
                "application_date = COALESCE(?, application_date), "
                "screening_json = COALESCE(?, screening_json), "
                "ats_before = COALESCE(?, ats_before), "
                "ats_after = COALESCE(?, ats_after), "
                "resume_version_id = COALESCE(?, resume_version_id), "
                "follow_up_date = COALESCE(?, follow_up_date) WHERE id = ?",
                params,
            )
            conn.execute(
                "INSERT INTO application_events (application_id, event, detail, created_at) VALUES (?,?,?,?)",
                (app_id, status, detail, utcnow()),
            )
    def get_application(self, app_id: str) -> dict[str, Any] | None:
        with self.conn() as conn:
            row = conn.execute("SELECT * FROM applications WHERE id = ?", (app_id,)).fetchone()
        return dict(row) if row else None

    def applications(self, statuses: list[str] | None = None) -> list[dict[str, Any]]:
        with self.conn() as conn:
            rows = [dict(r) for r in conn.execute("SELECT * FROM applications ORDER BY updated_at DESC")]
        if statuses:
            wanted = set(statuses)
            return [r for r in rows if r["status"] in wanted]
        return rows

    def add_pending_action(self, kind: str, job_id: str | None, application_id: str | None, question: str | None, payload: dict[str, Any]) -> None:
        with self.tx() as conn:
            conn.execute(
                """INSERT INTO pending_actions (application_id, job_id, kind, question, payload_json, created_at)
                   VALUES (?,?,?,?,?,?)""",
                (application_id, job_id, kind, question, json.dumps(payload, sort_keys=True), utcnow()),
            )

    def pending_actions(self) -> list[dict[str, Any]]:
        with self.conn() as conn:
            return [
                dict(r)
                for r in conn.execute("SELECT * FROM pending_actions WHERE status='open' ORDER BY created_at")
            ]

    # ---------------- platforms / sync / runs ----------------
    def upsert_platform(self, cap: PlatformCapability) -> None:
        with self.tx() as conn:
            conn.execute(
                """INSERT INTO platform_capabilities (platform, payload_json, updated_at) VALUES (?,?,?)
                   ON CONFLICT(platform) DO UPDATE SET payload_json=excluded.payload_json, updated_at=excluded.updated_at""",
                (cap.platform, cap.model_dump_json(), utcnow()),
            )

    def get_sync_state(self, source_id: str) -> dict[str, Any] | None:
        with self.conn() as conn:
            row = conn.execute("SELECT * FROM sync_state WHERE source_id = ?", (source_id,)).fetchone()
        return dict(row) if row else None

    def set_sync_state(self, source_id: str, **fields: Any) -> None:
        allowed = {"path", "sha256", "mtime", "git_head", "payload_json"}
        unknown = set(fields) - allowed
        if unknown:
            raise ValueError(f"unsupported sync_state fields: {sorted(unknown)}")
        data = {k: fields.get(k) for k in allowed}
        with self.tx() as conn:
            conn.execute("""INSERT INTO sync_state (source_id, path, sha256, mtime, git_head, payload_json, last_sync)
                  VALUES (?,?,?,?,?,?,?)
                  ON CONFLICT(source_id) DO UPDATE SET
                    path = COALESCE(excluded.path, sync_state.path),
                    sha256 = COALESCE(excluded.sha256, sync_state.sha256),
                    mtime = COALESCE(excluded.mtime, sync_state.mtime),
                    git_head = COALESCE(excluded.git_head, sync_state.git_head),
                    payload_json = COALESCE(excluded.payload_json, sync_state.payload_json),
                    last_sync = excluded.last_sync""",
                (
                    source_id,
                    data["path"],
                    data["sha256"],
                    data["mtime"],
                    data["git_head"],
                    data["payload_json"],
                    utcnow(),
                ),
            )

    def start_run(self, run_id: str, mode: str, args: dict[str, Any]) -> None:
        with self.tx() as conn:
            conn.execute(
                """INSERT INTO execution_runs (id, started_at, mode, args_json, state, counters_json)
                   VALUES (?,?,?,?,?,?)""",
                (run_id, utcnow(), mode, json.dumps(args, sort_keys=True), "running", "{}"),
            )

    def update_run(self, run_id: str, stage: str, counters: dict[str, Any], state: str = "running", error: str | None = None) -> None:
        with self.tx() as conn:
            conn.execute(
                "UPDATE execution_runs SET stage=?, counters_json=?, state=?, error=? WHERE id=?",
                (stage, json.dumps(counters, sort_keys=True), state, error, run_id),
            )

    def finish_run(self, run_id: str, state: str, error: str | None = None) -> None:
        with self.tx() as conn:
            conn.execute(
                "UPDATE execution_runs SET finished_at=?, state=?, error=? WHERE id=?",
                (utcnow(), state, error, run_id),
            )

    def last_incomplete_run(self) -> dict[str, Any] | None:
        with self.conn() as conn:
            row = conn.execute(
                "SELECT * FROM execution_runs WHERE state = 'running' ORDER BY started_at DESC LIMIT 1"
            ).fetchone()
        return dict(row) if row else None

    def record_email_event(self, **kw: Any) -> None:
        with self.tx() as conn:
            conn.execute(
                """INSERT INTO email_events (id, thread_id, subject, sender, received_at, classification,
                                              application_id, evidence, processed_at)
                   VALUES (?,?,?,?,?,?,?,?,?)
                   ON CONFLICT(id) DO UPDATE SET classification=excluded.classification,
                     application_id=excluded.application_id, evidence=excluded.evidence,
                     processed_at=excluded.processed_at""",
                (
                    kw["id"],
                    kw.get("thread_id"),
                    kw.get("subject"),
                    kw.get("sender"),
                    kw.get("received_at"),
                    kw.get("classification"),
                    kw.get("application_id"),
                    kw.get("evidence"),
                    utcnow(),
                ),
            )


_STATUS_SET = {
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
}


def _slug(name: str) -> str:
    return hashlib.sha256(name.lower().strip().encode()).hexdigest()[:16]


def now_iso() -> str:
    return datetime.now(UTC).replace(microsecond=0).isoformat()
