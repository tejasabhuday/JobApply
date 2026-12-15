"""Assisted-apply mode: a human clicks submit, the agent never does.

These tests pin the safety properties, not just the happy path:
  * refuses unless the operator enabled the platform and accepted the risk,
  * always visible (never headless),
  * fills fields and attaches the resume, never submits,
  * stops at CAPTCHA/login walls,
  * records "applied" only when confirmation text is observed after a human click.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from job_apply.apply import PreparedApplication
from job_apply.config import SubmissionAuthorization
from job_apply.models import JobPosting


def job(source: str = "linkedin") -> JobPosting:
    return JobPosting(
        id=f"{source}:acme:1",
        source=source,
        source_url="https://www.linkedin.com/jobs/view/1",
        apply_url="https://www.linkedin.com/jobs/view/1",
        company="Acme",
        title="AI Engineer",
        location="Bengaluru, India",
        description_text="Python LLM LiveKit agents",
    )


def prepared(source: str = "linkedin", pdf: Path | None = None) -> PreparedApplication:
    return PreparedApplication(
        job=job(source),
        resume_pdf=pdf,
        resume_audit=None,
        cover_letter="Hello",
        answers={
            "full_name": "Tejas Abhuday Pandey",
            "email": "tejas@example.com",
            "phone": "+919999999999",
            "linkedin": "https://linkedin.com/in/tejas",
        },
        apply_url=job(source).apply_url,
        platform=source,
        auto_submit_permitted=False,
        blocking=["assist mode"],
    )


def write_policy(tmp_path: Path, **overrides: object) -> Path:
    data: dict[str, object] = {
        "enabled": True,
        "risk_acknowledged_by": "tejas",
        "risk_acknowledged_at": "2026-12-09",
        "platforms": {"linkedin": True, "naukri": True, "indeed": False},
        "keep_open_seconds": 0,
    }
    data.update(overrides)
    path = tmp_path / "assist.yaml"
    path.write_text(yaml.safe_dump(data), encoding="utf-8")
    return path


PORTAL = """<!doctype html><html><body>
<h1>Apply at Acme</h1>
<form id="f" onsubmit="event.preventDefault();document.body.innerHTML='<h1>Thank you</h1><p>Application submitted</p>'">
  <input name="first_name"><input name="last_name"><input name="email"><input name="phone">
  <input name="location"><input name="linkedin"><input name="github">
  <input type="file" name="resume">
  <button id="submit" type="submit">Submit application</button>
</form>
</body></html>
"""


def portal_page(tmp_path: Path, html: str = PORTAL) -> str:
    p = tmp_path / "portal.html"
    p.write_text(html, encoding="utf-8")
    return p.as_uri()


def test_refuses_when_disabled(tmp_path: Path) -> None:
    from job_apply.assist import assist, assist_policy

    policy = assist_policy(write_policy(tmp_path, enabled=False))
    result = assist(prepared(), policy=policy)
    assert result.status == "refused"
    assert "disabled" in (result.reason or "")


def test_refuses_without_risk_acknowledgement(tmp_path: Path) -> None:
    from job_apply.assist import assist, assist_policy

    policy = assist_policy(write_policy(tmp_path, risk_acknowledged_by=None))
    result = assist(prepared(), policy=policy)
    assert result.status == "refused"
    assert "risk" in (result.reason or "").lower()


def test_refuses_platform_not_enabled(tmp_path: Path) -> None:
    from job_apply.assist import assist, assist_policy

    policy = assist_policy(write_policy(tmp_path))
    result = assist(prepared("naukri"), policy=policy)  # naukri enabled
    assert result.status in {"awaiting_manual_submit", "requires_candidate_input", "refused"}
    # indeed is explicitly disabled -> must refuse before touching the network
    result = assist(prepared("indeed"), policy=policy)
    assert result.status == "refused"
    assert "not enabled" in (result.reason or "")


def test_headless_is_never_used(tmp_path: Path) -> None:
    from job_apply.assist import assist, assist_policy

    policy = assist_policy(write_policy(tmp_path))
    result = assist(prepared(), policy=policy, headless=True)
    assert result.status == "refused"
    assert "headless" in (result.reason or "").lower()


def test_fills_but_never_submits(tmp_path: Path) -> None:
    pytest.importorskip("playwright")
    from job_apply.assist import assist, assist_policy

    policy = assist_policy(write_policy(tmp_path))
    pdf = tmp_path / "resume.pdf"
    pdf.write_bytes(b"%PDF-1.4\n% mock\n")
    app = prepared(pdf=pdf)
    app.apply_url = portal_page(tmp_path)
    result = assist(app, policy=policy, wait_seconds=0, headless=False)
    assert result.status == "awaiting_manual_submit", result.reason
    assert result.filled_fields >= 3
    assert result.resume_attached is True
    assert result.evidence and result.evidence.startswith("file://")


def test_confirmation_only_after_human_click(tmp_path: Path) -> None:
    """The page must still be an unsubmitted form when we hand over."""

    pytest.importorskip("playwright")
    from playwright.sync_api import sync_playwright

    from job_apply.assist import _open_context, _prefill, observe_confirmation

    portal = portal_page(tmp_path)
    pdf = tmp_path / "resume.pdf"
    pdf.write_bytes(b"%PDF-1.4\n% mock\n")
    app = prepared(pdf=pdf)
    app.apply_url = portal
    with sync_playwright() as pw:
        browser, context = _open_context(pw, None, headless=False)
        page = context.new_page()
        page.goto(portal)
        filled, attached = _prefill(page, app)
        assert filled >= 3 and attached
        assert observe_confirmation(page) is None, "agent must not submit"
        # a human clicks submit
        page.click("#submit")
        assert observe_confirmation(page) is not None
        context.close()
        browser.close()


def test_captcha_wall_stops_before_filling(tmp_path: Path) -> None:
    pytest.importorskip("playwright")
    from job_apply.assist import assist, assist_policy

    policy = assist_policy(write_policy(tmp_path))
    html = "<html><body><h1>Verify you are human</h1><div class='g-recaptcha'></div></body></html>"
    app = prepared()
    app.apply_url = portal_page(tmp_path, html)
    result = assist(app, policy=policy, wait_seconds=0, headless=False)
    assert result.status == "requires_candidate_input"
    assert "captcha" in (result.reason or "").lower() or "login" in (result.reason or "").lower()


def test_assist_never_authorises_submission() -> None:
    """Assist mode is not an automation authorisation."""

    from job_apply.apply import decide_mode
    from job_apply.assist import assist_policy

    policy = assist_policy(Path(__file__).parent / "no-such-file.yaml")
    assert policy.enabled is False
    permitted, blocking = decide_mode(job("linkedin"), authorization=SubmissionAuthorization(), execution_mode="autonomous")
    assert permitted is False
    assert any("authorisation" in b for b in blocking)


def test_record_assist_awaiting_queues_manual_click(db, tmp_path: Path) -> None:
    from job_apply.assist import AssistResult, record_assist_result

    j = job()
    db.upsert_job(j)
    app_id = db.create_application(j, None, None, "review")
    record_assist_result(db, app_id, AssistResult("awaiting_manual_submit", filled_fields=4, resume_attached=True), job_id=j.id)
    row = db.get_application(app_id)
    assert row is not None and row["status"] == "requires_manual_submission"
    pending = db.pending_actions()
    assert pending and pending[0]["kind"] == "manual_click_submit"
    assert "filled_fields" in pending[0]["payload_json"]


def test_record_assist_candidate_confirmation_is_applied(db) -> None:
    from job_apply.assist import AssistResult, record_assist_result

    j = job()
    db.upsert_job(j)
    app_id = db.create_application(j, None, None, "review")
    record_assist_result(
        db,
        app_id,
        AssistResult("submitted_by_candidate", filled_fields=4, evidence="https://linkedin.com/jobs/view/1"),
        job_id=j.id,
    )
    row = db.get_application(app_id)
    assert row is not None and row["status"] == "applied"
    assert row["confirmation_evidence"] == "https://linkedin.com/jobs/view/1"
    assert row["application_date"]


def test_record_assist_refusal_never_marks_applied(db) -> None:
    from job_apply.assist import AssistResult, record_assist_result

    j = job()
    db.upsert_job(j)
    app_id = db.create_application(j, None, None, "review")
    record_assist_result(db, app_id, AssistResult("refused", reason="disabled"), job_id=j.id)
    row = db.get_application(app_id)
    assert row is not None and row["status"] == "requires_manual_submission"
    assert row["confirmation_ref"] is None


def test_rendered_text_ignores_inline_script(tmp_path: Path) -> None:
    pytest.importorskip("playwright")
    from playwright.sync_api import sync_playwright

    from job_apply.assist import _open_context, observe_confirmation, rendered_text

    portal = portal_page(tmp_path)
    with sync_playwright() as pw:
        browser, context = _open_context(pw, None, headless=False)
        page = context.new_page()
        page.goto(portal)
        assert "thank you" not in rendered_text(page).lower()
        assert observe_confirmation(page) is None
        context.close()
        browser.close()


def test_nothing_but_an_explicit_login_ever_opens_a_window() -> None:
    """Background is the default everywhere; a window needs an explicit opt-in."""

    import inspect

    from job_apply import apply, assist, dashboard, orchestrator
    from job_apply.adapters import browser_search

    for module in (dashboard, apply, browser_search):
        for number, line in enumerate(inspect.getsource(module).splitlines(), start=1):
            assert "headless=False" not in line, f"{module.__name__}:{number} opens a window: {line.strip()}"

    # orchestrator opens a window in exactly one place: --assist, which the
    # candidate opts into because a human has to click submit.
    orch_src = inspect.getsource(orchestrator)
    window_lines = [
        (number, line)
        for number, line in enumerate(orch_src.splitlines(), start=1)
        if "headless=False" in line
    ]
    assert len(window_lines) == 1, window_lines
    assert "run_assist" in orch_src[: orch_src.index("headless=False")][-600:], window_lines

    # assist.py may only open a window in the interactive login the candidate runs himself
    login_src = inspect.getsource(assist.assist_login)
    submit_src = "".join(
        line for line in inspect.getsource(assist).splitlines() if "headless=False" in line
    )
    assert "headless=False" in login_src
    assert submit_src.count("headless=False") == 1, submit_src


def test_assist_defaults_to_background() -> None:
    import inspect

    from job_apply.assist import assist

    assert inspect.signature(assist).parameters["headless"].default is True
