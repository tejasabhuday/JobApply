"""Persistence, idempotency, duplicate-prevention and crash-recovery tests."""

from __future__ import annotations

import threading
from pathlib import Path

import pytest

from job_apply.db import Database
from job_apply.models import (
    JobPosting,
    MatchResult,
    PlatformCapability,
    ResumeAudit,
    ScreeningAnswer,
    Skill,
    ValidationResult,
)


def make_job(i: int = 1) -> JobPosting:
    return JobPosting(
        id=f"greenhouse:acme:{i}",
        source="greenhouse",
        source_url=f"https://boards.greenhouse.io/acme/jobs/{i}",
        apply_url=f"https://boards.greenhouse.io/acme/jobs/{i}",
        company="Acme",
        title="AI Engineer",
        location="Bengaluru, India",
        description_text="Python LLM LiveKit",
        requisition_id=f"R{i}",
    )


def test_jobs_upsert_is_idempotent(db: Database) -> None:
    job = make_job()
    db.upsert_job(job)
    db.upsert_job(job)
    assert len(db.active_jobs()) == 1


def test_job_fingerprint_stable_and_content_based(db: Database) -> None:
    a = make_job(1).model_copy(update={"requisition_id": None})
    b = JobPosting(
        id="lever:acme:2",
        source="lever",
        source_url="https://jobs.lever.co/acme/2",
        apply_url="https://jobs.lever.co/acme/2",
        company="Acme Inc.",
        title="AI Engineer (Remote)",
        location="Bengaluru, India",
        description_text="same role, different board",
    )
    assert a.fingerprint == b.fingerprint  # cross-source duplicate detection
    assert a.id != b.id


def test_duplicate_application_prevented(db: Database) -> None:
    job = make_job()
    db.upsert_job(job)
    first = db.create_application(job, None, None, "review")
    second = db.create_application(job, None, None, "review")
    assert first == second
    assert db.application_exists(job.id)
    assert len(db.applications()) == 1


def test_status_transitions_are_validated(db: Database) -> None:
    job = make_job()
    app_id = db.create_application(job, None, None, "review")
    with pytest.raises(ValueError):
        db.transition_application(app_id, "made_up_status")
    db.transition_application(app_id, "shortlisted")
    row = db.get_application(app_id)
    assert row is not None and row["status"] == "shortlisted"


def test_transition_fields_are_allowlisted(db: Database) -> None:
    job = make_job()
    app_id = db.create_application(job, None, None, "review")
    with pytest.raises(ValueError):
        db.transition_application(app_id, "applied", arbitrary="x")


def test_confirmation_fields_survive_other_transitions(db: Database) -> None:
    job = make_job()
    app_id = db.create_application(job, None, None, "review")
    db.transition_application(app_id, "applied", confirmation_ref="REF-1", application_date="2026-12-08T10:00:00+00:00")
    db.transition_application(app_id, "interview_scheduled")
    row = db.get_application(app_id)
    assert row is not None
    assert row["confirmation_ref"] == "REF-1"
    assert row["status"] == "interview_scheduled"


def test_application_events_are_recorded(db: Database) -> None:
    job = make_job()
    app_id = db.create_application(job, None, None, "review")
    db.transition_application(app_id, "shortlisted")
    with db.conn() as conn:
        events = [r["event"] for r in conn.execute("SELECT event FROM application_events WHERE application_id = ?", (app_id,))]
    assert events == ["discovered", "shortlisted"]


def test_resume_version_audit_stored(db: Database) -> None:
    job = make_job()
    db.upsert_job(job)
    audit = ResumeAudit(
        job_id=job.id,
        company=job.company,
        target_role=job.title,
        knowledge_base_version="abc",
        selected_achievement_ids=["a1", "a2"],
        ats_before=70.0,
        ats_after=91.5,
        validation=ValidationResult(passed=True, checks={"x": True}),
        pdf_path="output/resumes/x.pdf",
        pdf_sha256="deadbeef",
    )
    db.save_resume_version("rid", audit, "ai_engineering")
    with db.conn() as conn:
        row = conn.execute("SELECT * FROM resume_versions WHERE id='rid'").fetchone()
    assert row["ats_after"] == 91.5
    assert "a1" in row["achievement_ids_json"]


def test_crash_recovery_reports_incomplete_run(db: Database) -> None:
    db.start_run("run1", "review", {"count": 3})
    assert db.last_incomplete_run() is not None
    db.finish_run("run1", "completed")
    assert db.last_incomplete_run() is None


def test_platform_registry_roundtrip(db: Database) -> None:
    cap = PlatformCapability(
        platform="greenhouse",
        discovery_supported=True,
        public_job_api=True,
        auth_required=False,
        browser_access_permitted=True,
        application_preparation_supported=True,
        automated_submission_permitted=False,
        manual_submission_required=True,
        official_docs="https://docs.greenhouse.io/job-board.html",
        policy_verified_on="2026-12-08",
    )
    db.upsert_platform(cap)
    with db.conn() as conn:
        row = conn.execute("SELECT payload_json FROM platform_capabilities WHERE platform='greenhouse'").fetchone()
    assert "manual_submission_required" in row["payload_json"]


def test_sync_state_is_incremental(db: Database) -> None:
    db.set_sync_state("src", sha256="aaa", path="/x")
    assert (db.get_sync_state("src") or {})["sha256"] == "aaa"
    db.set_sync_state("src", sha256="bbb")
    state = db.get_sync_state("src") or {}
    assert state["sha256"] == "bbb"
    assert state["path"] == "/x"


def test_screening_answer_and_skill_upsert(db: Database) -> None:
    db.upsert_screening_answer(ScreeningAnswer(key="notice_period_days", question="Notice period?", answer="30 days", verified=True))
    db.upsert_skill(Skill(name="Python", category="Languages", proficiency="expert"))
    with db.conn() as conn:
        assert conn.execute("SELECT answer FROM screening_answers").fetchone()["answer"] == "30 days"
        assert conn.execute("SELECT proficiency FROM skills").fetchone()["proficiency"] == "expert"


def test_concurrent_writers_do_not_corrupt(tmp_path: Path) -> None:
    db_path = tmp_path / "concurrent.sqlite3"
    errors: list[Exception] = []

    def worker(n: int) -> None:
        try:
            local = Database(db_path)
            for i in range(10):
                local.upsert_job(make_job(n * 100 + i))
        except Exception as exc:  # noqa: BLE001 - surfaced via the assertion below
            errors.append(exc)

    threads = [threading.Thread(target=worker, args=(n,)) for n in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert not errors
    assert len(Database(db_path).active_jobs(limit=1000)) == 40


def test_pending_actions(db: Database) -> None:
    db.add_pending_action("manual_submission", "job-1", None, "submit manually", {"url": "https://x"})
    rows = db.pending_actions()
    assert rows and rows[0]["kind"] == "manual_submission"


def test_save_match_and_requirements(db: Database) -> None:
    job = make_job()
    db.upsert_job(job)
    match = MatchResult(
        job_id=job.id,
        score=88.0,
        verdict="excellent",
        matched_skills=["python"],
        missing_requirements=["rust"],
        role_family="ai_engineering",
    )
    db.save_match(match)
    with db.conn() as conn:
        assert conn.execute("SELECT score FROM job_match_scores").fetchone()["score"] == 88.0
        assert conn.execute("SELECT required_json FROM job_requirements").fetchone() is not None
