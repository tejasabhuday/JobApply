"""Orchestrator end-to-end with mocked network, plus report/email units."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from job_apply import orchestrator as orch
from job_apply.db import Database
from job_apply.discovery import DiscoveryResult
from job_apply.emails import EmailEvent, classify, draft_follow_up, match_application, store_events
from job_apply.models import JobPosting
from job_apply.report import RunReport, skill_frequency, to_json, to_markdown, write_report


def job(i: int, **kw: object) -> JobPosting:
    base: dict[str, object] = {
        "id": f"greenhouse:acme:{i}",
        "source": "greenhouse",
        "source_url": f"https://boards.greenhouse.io/acme/jobs/{i}",
        "apply_url": f"https://boards.greenhouse.io/acme/jobs/{i}",
        "company": "Acme",
        "title": "AI Engineer",
        "location": "Bengaluru, India",
        "description_text": "Requirements: Python, LLM, LiveKit. You have 1+ years experience.",
        "posted_at": datetime.now(UTC).date() - timedelta(days=2),
    }
    base.update(kw)
    return JobPosting(**base)  # type: ignore[arg-type]


def test_report_markdown_and_json_are_consistent() -> None:
    report = RunReport(
        run_id="r1",
        mode="review",
        started_at="2026-12-08T10:00:00+00:00",
        finished_at="2026-12-08T10:01:00+00:00",
        counters={"jobs_discovered": 30, "prepared": 4, "applied": 1},
        applications=[
            {
                "Company": "Acme",
                "Role": "AI Engineer",
                "Location": "Bengaluru, India",
                "Match": 88.1,
                "Status": "applied",
                "Confirmation": "REF-1",
            }
        ],
        top_requested_skills=[("Python", 9)],
        skill_gaps=[("Kubernetes", 3)],
        warnings=["one board timed out"],
    )
    md = to_markdown(report)
    assert "# Job application run — r1" in md
    assert "| Acme |" in md and "REF-1" in md
    assert "Python" in md and "Kubernetes" in md
    assert "one board timed out" in md
    js = to_json(report)
    assert '"run_id"' in js and '"r1"' in js


def test_report_files_written(tmp_path: Path) -> None:
    report = RunReport(run_id="r2", mode="discovery", started_at="2026-12-08T10:00:00+00:00")
    paths = write_report(report, tmp_path)
    assert paths["markdown"].exists() and paths["json"].exists()
    assert "r2" in paths["markdown"].name


def test_skill_frequency() -> None:
    jobs = [job(1), job(2, description_text="Rust and Kubernetes required")]
    top, gaps = skill_frequency(jobs)
    assert top and gaps


def test_email_classification() -> None:
    assert classify("Interview invitation", "we would like to schedule") == "interview"
    assert classify("Unfortunately", "we will not be proceeding") == "rejection"
    assert classify("Your application was received", "thanks for applying") == "confirmation"
    assert classify("Weekly newsletter", "hello") == "other"


def test_email_matching_and_follow_up(db: Database) -> None:
    j = job(1)
    db.upsert_job(j)
    app_id = db.create_application(j, None, None, "applied")
    assert match_application("Acme recruiter update", "talent@acme.com", db) == app_id
    row = db.get_application(app_id) or {}
    row.setdefault("company", "Acme")
    draft = draft_follow_up({"company": "Acme", "title": "AI Engineer", "confirmation_ref": "REF"}, days_since=8)
    assert "Acme" in draft and "follow" in draft.lower()


def test_email_events_stored(tmp_path: Path) -> None:
    events = [
        EmailEvent(
            id="m1",
            thread_id="t1",
            subject="Interview invitation",
            sender="talent@acme.com",
            received_at="2026-12-08T10:00:00+00:00",
            classification="interview",
            evidence="snippet",
        )
    ]
    out = tmp_path / "emails.json"
    store_events(events, out)
    assert '"interview"' in out.read_text()


@pytest.fixture()
def isolated_db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Point the orchestrator at a throwaway database + output tree."""

    from job_apply import db as db_mod, paths as paths_mod

    db_file = tmp_path / "pipeline.sqlite3"
    monkeypatch.setattr(db_mod, "DB_PATH", db_file)
    for name in ("APPLICATION_DIR", "RESUME_DIR", "REPORT_DIR"):
        monkeypatch.setattr(paths_mod, name, tmp_path / "output" / name.lower())
    monkeypatch.setattr(paths_mod, "OUTPUT_DIR", tmp_path / "output")
    return db_file


def test_orchestrator_end_to_end_review_mode(monkeypatch: pytest.MonkeyPatch, isolated_db: Path) -> None:
    """Full pipeline: discover -> match -> tailor -> compile -> validate -> queue."""

    jobs = [job(1), job(2, title="Software Engineer", description_text="Requirements: Java, Spring Boot, 2+ years."), job(3, title="Rust Engineer", description_text="Rust only")]
    monkeypatch.setattr(
        orch,
        "discover",
        lambda *a, **k: DiscoveryResult(jobs=jobs, stats={"boards_ok": 1, "duplicates": 0}, search_provider="none"),
    )
    monkeypatch.setattr(orch, "verify_jobs", lambda jobs, **k: {"checked": len(jobs), "active": len(jobs), "unverifiable": 0, "closed": 0})
    monkeypatch.setattr(orch.Orchestrator, "_profile_sync", lambda self, report: None)
    monkeypatch.setattr(orch.Orchestrator, "_monitor_email", lambda self, report: None)

    report = orch.run_pipeline(orch.RunOptions(count=2, mode="review", skip_email=True, skip_sync=True))
    assert report.errors == [], report.errors
    assert report.counters["jobs_discovered"] == 3
    assert report.counters.get("prepared", 0) >= 1

    db = Database()
    apps = db.applications()
    assert apps, "expected queued applications"
    statuses = {a["status"] for a in apps}
    assert statuses <= {"ready_to_apply", "requires_candidate_input", "prepared", "requires_manual_submission"}, statuses
    # No real submission may ever be recorded without confirmation evidence.
    assert "applied" not in statuses


def test_autonomous_mode_still_queues_without_authorisation(
    monkeypatch: pytest.MonkeyPatch, isolated_db: Path
) -> None:
    jobs = [job(1)]
    monkeypatch.setattr(
        orch, "discover", lambda *a, **k: DiscoveryResult(jobs=jobs, stats={"boards_ok": 1}, search_provider="none")
    )
    monkeypatch.setattr(orch, "verify_jobs", lambda jobs, **k: {"checked": len(jobs), "active": len(jobs), "unverifiable": 0, "closed": 0})
    monkeypatch.setattr(orch.Orchestrator, "_profile_sync", lambda self, report: None)
    monkeypatch.setattr(orch.Orchestrator, "_monitor_email", lambda self, report: None)
    report = orch.run_pipeline(orch.RunOptions(count=1, mode="autonomous", skip_email=True, skip_sync=True))
    assert report.errors == [], report.errors
    assert report.counters.get("prepared", 0) >= 1
    db = Database()
    assert all(a["status"] != "applied" for a in db.applications())


def test_drain_pending_submits_the_queue_and_records_results(tmp_path, monkeypatch) -> None:
    """A queued application is submitted once the fill path works, and is recorded."""

    from job_apply.db import Database
    from job_apply.models import JobPosting, ResumeAudit
    from job_apply.orchestrator import Orchestrator, RunOptions
    from job_apply.paths import job_dir
    import job_apply.orchestrator as orch

    db = Database(tmp_path / "drain.sqlite3")
    j = JobPosting(
        id="greenhouse:queue-1",
        source="greenhouse",
        source_url="https://boards.greenhouse.io/acme/jobs/9",
        apply_url="https://boards.greenhouse.io/acme/jobs/9",
        company="Acme",
        title="AI Engineer",
        location="Bengaluru, India",
        description_text="Build LLM services with Python",
    )
    db.upsert_job(j)
    app_id = db.create_application(j, None, None, "autonomous")

    d = job_dir(j.id.replace(":", "_"))
    d.mkdir(parents=True, exist_ok=True)
    pdf = d / "resume.pdf"
    pdf.write_bytes(b"%PDF-1.4\n% mock\n")
    audit = ResumeAudit(
        job_id=j.id,
        company=j.company,
        target_role=j.title,
        knowledge_base_version="test",
        selected_achievement_ids=[],
        ats_before=60.0,
        ats_after=80.0,
        pdf_path=str(pdf),
        tex_path=str(d / "resume.tex"),
        pdf_sha256="a" * 64,
    )
    resume_id = f"{j.id}:aaaa"
    db.save_resume_version(resume_id, audit, "ai_engineering")
    db.transition_application(app_id, "requires_manual_submission", resume_version_id=resume_id)

    calls: list[str] = []

    class FakeResult:
        status = "applied"
        confirmation_ref = "https://boards.greenhouse.io/acme/jobs/9/thank-you"
        evidence = "https://example/thank-you"
        screenshot = None
        reason = None

    def fake_submit(prepared, **_kwargs):
        calls.append(prepared.job.id)
        return FakeResult()

    monkeypatch.setattr(orch, "submit_with_browser", fake_submit)
    monkeypatch.setattr(orch, "record_result", lambda *_a, **_k: None)

    options = RunOptions(mode="autonomous", drain_pending=True, reuse_cache=True)
    report = Orchestrator(db=db, options=options).run()

    assert calls == [j.id]
    assert report.counters.get("applied") == 1
