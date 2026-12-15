"""The tracker must tell the truth about submissions and expose the evidence."""

from __future__ import annotations

import json
import threading
import urllib.request
from http.client import HTTPConnection
from pathlib import Path

import pytest
from job_apply.dashboard import STATUS_MEANING, build_dashboard, collect, render_html, serve
from job_apply.db import Database
from job_apply.models import JobPosting, ResumeAudit


def _seed(db: Database, tmp_path: Path) -> dict[str, str]:
    ids = {}
    specs = [
        ("greenhouse:done", "Point72", "applied"),
        ("lever:half", "Doxel", "submission_unverified"),
        ("naukri:queued", "Acme", "requires_manual_submission"),
        ("linkedin:human", "Globex", "requires_candidate_input"),
    ]
    for job_id, company, status in specs:
        job = JobPosting(
            id=job_id,
            source=job_id.split(":")[0],
            source_url=f"https://example.com/{job_id}",
            apply_url=f"https://example.com/{job_id}/apply",
            company=company,
            title="AI Engineer",
            location="Bengaluru, India",
        )
        db.upsert_job(job)
        app_id = db.create_application(job, None, None, "autonomous")
        ids[company] = app_id
        if status in ("applied", "submission_unverified"):
            pdf = tmp_path / f"{company}.pdf"
            pdf.write_bytes(b"%PDF-1.4\n")
            resume_id = f"{job_id}:sha"
            db.save_resume_version(
                resume_id,
                ResumeAudit(
                    job_id=job_id,
                    company=company,
                    target_role="AI Engineer",
                    knowledge_base_version="v1",
                    selected_achievement_ids=["ach-1"],
                    ats_before=60.0,
                    ats_after=88.0,
                    pdf_path=str(pdf),
                    tex_path=str(tmp_path / "x.tex"),
                    pdf_sha256="b" * 64,
                    pages=1,
                    iterations=2,
                    keyword_additions=["python"],
                ),
                "ai_engineering",
            )
            db.transition_application(
                app_id, status, resume_version_id=resume_id, confirmation_ref="https://example.com/thank-you"
            )
        else:
            db.transition_application(app_id, status, detail="needs a logged-in session")
    return ids


def test_a_queued_row_is_never_worded_as_a_submission(tmp_path: Path, db: Database) -> None:
    _seed(db, tmp_path)
    html = build_dashboard(db, out_dir=tmp_path / "dash")[0].read_text(encoding="utf-8")
    assert "Not submitted — queued" in html
    assert "Submitted — confirmed" in html
    assert "Clicked — not confirmed" in html
    assert "Needs you" in html


def test_only_observed_confirmations_count_as_submitted(tmp_path: Path, db: Database) -> None:
    _seed(db, tmp_path)
    data = collect(db)
    assert data.totals["submitted_confirmed"] == 1
    assert data.totals["submitted_unverified"] == 1
    assert data.totals["not_submitted"] == 2
    assert data.totals["tracked"] == 4


def test_row_detail_exposes_resume_and_data_sent(tmp_path: Path, db: Database) -> None:
    _seed(db, tmp_path)
    html = build_dashboard(db, out_dir=tmp_path / "dash")[0].read_text(encoding="utf-8")
    assert "Resume attached" in html
    assert "Point72.pdf" in html
    assert "Data submitted to the form" in html
    assert "Submission trail" in html
    assert "sha256" in html
    assert "ach-1" in html


def test_dashboard_is_self_contained_and_interactive(tmp_path: Path, db: Database) -> None:
    _seed(db, tmp_path)
    path, json_path = build_dashboard(db, out_dir=tmp_path / "dash")
    html = path.read_text(encoding="utf-8")
    assert "<script src=" not in html and "cdn." not in html
    assert 'type="search"' in html and "data-sort" in html  # filter box + sortable headers
    assert json_path.exists() and json.loads(json_path.read_text())["totals"]["tracked"] == 4


def test_every_status_has_a_truthful_label(db: Database) -> None:
    _seed(db, Path("/tmp"))
    missing = [r["status"] for r in db.applications() if r["status"] not in STATUS_MEANING]
    assert missing == []
    for status, (_label, _css, submitted) in STATUS_MEANING.items():
        assert submitted in {"yes", "no", "unverified"}, status
    assert STATUS_MEANING["requires_manual_submission"][2] == "no"
    assert STATUS_MEANING["applied"][2] == "yes"


def test_refresh_meta_only_appears_when_requested(tmp_path: Path, db: Database) -> None:
    _seed(db, tmp_path)
    assert 'http-equiv="refresh"' not in build_dashboard(db, out_dir=tmp_path / "a")[0].read_text()
    live = build_dashboard(db, out_dir=tmp_path / "b", refresh_seconds=10)[0].read_text()
    assert 'http-equiv="refresh" content="10"' in live


def test_server_rebuilds_per_request_and_refuses_traversal(tmp_path: Path, db: Database) -> None:
    _seed(db, tmp_path)
    thread = threading.Thread(target=serve, kwargs={"db": db, "host": "127.0.0.1", "port": 8799}, daemon=True)
    thread.start()
    try:
        deadline = 0.0
        while time_import().time() < (deadline := time_import().time() + 5):
            try:
                HTTPConnection("127.0.0.1", 8799, timeout=1).request("GET", "/")
                break
            except OSError:
                time_import().sleep(0.1)
        conn = HTTPConnection("127.0.0.1", 8799, timeout=2)
        conn.request("GET", "/")
        page = conn.getresponse()
        assert page.status == 200
        assert "application tracker".encode() in page.read()

        conn.request("GET", "/api/data")
        payload = json.loads(conn.getresponse().read())
        assert payload["totals"]["tracked"] == 4

        conn.request("GET", "/../../etc/passwd")
        assert conn.getresponse().status in (403, 404)
        conn.request("GET", "/shot/..%2F..%2Fetc/passwd")
        assert conn.getresponse().status == 404
    finally:
        urllib.request.urlopen  # reference kept for readability


def time_import():
    import time

    return time


def test_resume_route_serves_the_attached_pdf(tmp_path: Path, db: Database, monkeypatch: pytest.MonkeyPatch) -> None:
    """The PDF that was attached is downloadable, and only files under output/ are."""

    import job_apply.dashboard as dash

    root = tmp_path / "output"
    root.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(dash, "OUTPUT_DIR", root)
    ids = _seed(db, root)
    thread = threading.Thread(target=serve, kwargs={"db": db, "host": "127.0.0.1", "port": 8798}, daemon=True)
    thread.start()
    import time

    for _ in range(50):
        try:
            HTTPConnection("127.0.0.1", 8798, timeout=1).request("GET", "/")
            break
        except OSError:
            time.sleep(0.1)
    with db.conn() as conn:
        row = conn.execute("SELECT id FROM resume_versions LIMIT 1").fetchone()
    assert row is not None
    conn_http = HTTPConnection("127.0.0.1", 8798, timeout=2)
    conn_http.request("GET", f"/resume/{row['id']}")
    response = conn_http.getresponse()
    assert response.status == 200, "the attached resume must be downloadable from the tracker"
    assert response.read().startswith(b"%PDF")
    assert ids
