"""Application preparation/submission tests.

A local mock ATS (``file://`` HTML form) exercises the real Playwright path
end-to-end: fill, attach resume, submit, detect confirmation. No real employer
is contacted, and policy gates are asserted separately.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from job_apply.apply import (
    PreparedApplication,
    decide_mode,
    prepare,
    submit_with_browser,
)
from job_apply.config import SubmissionAuthorization
from job_apply.models import (
    Contact,
    JobPosting,
    ResumeAudit,
    ScreeningAnswer,
    ValidationResult,
)


def job(source: str = "greenhouse") -> JobPosting:
    return JobPosting(
        id=f"{source}:acme:1",
        source=source,
        source_url="https://boards.greenhouse.io/acme/jobs/1",
        apply_url="https://boards.greenhouse.io/acme/jobs/1",
        company="Acme",
        title="AI Engineer",
        location="Bengaluru, India",
        description_text="Python LLM LiveKit agents",
    )


AUTH = SubmissionAuthorization(
    granted_by="tejas",
    granted_at="2026-12-08",
    platforms={"greenhouse": True},
)


def test_default_authorisation_denies_everything() -> None:
    default = SubmissionAuthorization()
    for platform in ("greenhouse", "lever", "ashby", "generic", "workday"):
        assert not default.permits(platform)


def test_autonomous_requires_authorisation_and_public_path() -> None:
    permitted, blocking = decide_mode(job(), authorization=SubmissionAuthorization(), execution_mode="autonomous")
    assert not permitted and any("authorisation" in b for b in blocking)

    permitted, blocking = decide_mode(job("generic"), authorization=AUTH, execution_mode="autonomous")
    assert not permitted and any("authorisation" in b for b in blocking)

    permitted, blocking = decide_mode(job(), authorization=AUTH, execution_mode="review")
    assert not permitted and blocking


def test_authorised_greenhouse_allows_auto_submit() -> None:
    permitted, blocking = decide_mode(job(), authorization=AUTH, execution_mode="autonomous")
    assert permitted and blocking == []


def test_prepare_writes_auditable_package(tmp_path: Path) -> None:
    audit = ResumeAudit(
        job_id="greenhouse:acme:1",
        company="Acme",
        target_role="AI Engineer",
        knowledge_base_version="v1",
        selected_achievement_ids=["ach-1"],
        ats_before=61.0,
        ats_after=88.5,
        validation=ValidationResult(passed=True, checks={"pages": True}),
        pdf_path="output/resumes/x.pdf",
        pdf_sha256="0" * 64,
    )
    contact = Contact(full_name="Tejas Abhuday Pandey", phone="+919999999999", email="a@example.com", github="https://github.com/x")
    prepared = prepare(
        job(),
        resume_pdf=None,
        resume_audit=audit,
        answers=[ScreeningAnswer(key="notice_period", question="Notice?", answer="30 days", verified=True)],
        cover_letter="Hello",
        authorization=AUTH,
        execution_mode="autonomous",
        contact=contact,
    )
    assert prepared.answers["email"] == "a@example.com"
    assert prepared.auto_submit_permitted is True
    d = prepared.directory()
    assert (d / "application.json").exists()
    assert (d / "cover_letter.txt").read_text() == "Hello"


def test_unverified_screening_answers_are_never_sent() -> None:
    prepared = prepare(
        job(),
        resume_pdf=None,
        resume_audit=None,
        answers=[ScreeningAnswer(key="salary", question="Expected CTC?", answer="99 LPA", verified=False)],
        cover_letter=None,
        authorization=AUTH,
        execution_mode="autonomous",
    )
    assert "salary" not in prepared.answers


MOCK_PORTAL = """<!doctype html><html><body>
<h1>Apply at Acme</h1>
<form id="f">
  <input name="first_name" required>
  <input name="last_name" required>
  <input name="email" required>
  <input name="phone">
  <input name="location">
  <input name="linkedin">
  <input name="github">
  <input type="file" name="resume">
  <button type="submit">Submit application</button>
</form>
<div id="done" style="display:none">Thank you, your application was submitted.</div>
<script>
document.getElementById('f').addEventListener('submit', (e) => {
  e.preventDefault();
  document.body.innerHTML = '<h1>Thank you</h1><p>Your application was submitted successfully.</p>';
});
</script>
</body></html>
"""


def test_mock_portal_submission_end_to_end(tmp_path: Path) -> None:
    pytest.importorskip("playwright")
    portal = tmp_path / "portal.html"
    portal.write_text(MOCK_PORTAL, encoding="utf-8")
    pdf = tmp_path / "resume.pdf"
    pdf.write_bytes(b"%PDF-1.4\n% mock\n")

    prepared = prepare(
        job(),
        resume_pdf=pdf,
        resume_audit=None,
        answers=[
            ScreeningAnswer(key="full_name", question="Name", answer="Tejas Abhuday Pandey", verified=True),
            ScreeningAnswer(key="email", question="Email", answer="tejas@example.com", verified=True),
        ],
        cover_letter=None,
        authorization=AUTH,
        execution_mode="autonomous",
    )
    prepared.apply_url = portal.as_uri()
    result = submit_with_browser(prepared, headless=True, timeout_ms=8000)
    assert result.status == "applied", result.reason
    assert result.evidence and result.evidence.startswith("file://")


CAPTCHA_PORTAL = """<!doctype html><html><body style="margin:0">
<h1>Verify you are human</h1>
<div class="g-recaptcha" style="width:302px;height:90px;background:#eee" onclick="window.__solved=(window.__solved||0)+1"></div>
<form id="f"><input name="Email"><input type="file" name="resume"><button type="submit">Submit application</button></form>
<script>document.getElementById('f').addEventListener('submit',(e)=>{e.preventDefault();
 document.body.innerHTML='<h1>Thank you</h1>';});</script>
</body></html>"""

BELOW_FOLD_PORTAL = """<!doctype html><html><body style="margin:0">
<form id="f"><input name="Email"><input type="file" name="resume"><button type="submit">Submit application</button></form>
<div style="height:4000px"></div>
<div class="g-recaptcha" style="width:302px;height:90px"></div>
<script>document.getElementById('f').addEventListener('submit',(e)=>{e.preventDefault();
 document.body.innerHTML='<h1>Thank you</h1><p>Your application was submitted.</p>';});</script>
</body></html>"""


def _prepared_job(tmp_path: Path, name: str, html: str):
    portal = tmp_path / name
    portal.write_text(html, encoding="utf-8")
    pdf = tmp_path / f"{name}.pdf"
    pdf.write_bytes(b"%PDF-1.4\n% mock\n")
    prepared = prepare(
        job(),
        resume_pdf=pdf,
        resume_audit=None,
        answers=[ScreeningAnswer(key="email", question="Email", answer="tejas@example.com", verified=True)],
        cover_letter=None,
        authorization=AUTH,
        execution_mode="autonomous",
    )
    prepared.apply_url = portal.as_uri()
    return prepared


def test_onscreen_captcha_is_never_solved(tmp_path: Path) -> None:
    """A challenge the candidate must answer stops the run; we never click it."""

    pytest.importorskip("playwright")
    from playwright.sync_api import sync_playwright

    from job_apply.apply import submit_with_browser

    prepared = _prepared_job(tmp_path, "captcha.html", CAPTCHA_PORTAL)
    result = submit_with_browser(prepared, headless=True, timeout_ms=6000)
    assert result.status == "requires_candidate_input", result.reason
    assert "verification" in (result.reason or "").lower()
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        page = browser.new_page()
        try:
            page.goto(prepared.apply_url, timeout=15000)
            assert page.evaluate("() => window.__solved || 0") == 0  # never touched
        finally:
            browser.close()


def test_offscreen_captcha_widget_does_not_block_submission(tmp_path: Path) -> None:
    """A widget laid out below the fold asks nothing of anyone; the form applies."""

    from job_apply.apply import submit_with_browser

    prepared = _prepared_job(tmp_path, "below.html", BELOW_FOLD_PORTAL)
    result = submit_with_browser(prepared, headless=True, timeout_ms=8000)
    assert result.status == "applied", result.reason


def test_login_wall_is_not_bypassed(tmp_path: Path) -> None:
    pytest.importorskip("playwright")
    portal = tmp_path / "login.html"
    portal.write_text("<html><body><h1>Sign in to continue</h1><input name='password'></body></html>", encoding="utf-8")
    prepared = prepare(job(), resume_pdf=None, resume_audit=None, answers=[], cover_letter=None, authorization=AUTH, execution_mode="autonomous")
    prepared.apply_url = portal.as_uri()
    result = submit_with_browser(prepared, headless=True, timeout_ms=8000)
    assert result.status == "requires_candidate_input"


def test_unauthorised_platform_never_opens_a_browser(tmp_path: Path) -> None:
    prepared = prepare(job(), resume_pdf=None, resume_audit=None, answers=[], cover_letter=None, authorization=SubmissionAuthorization(), execution_mode="review")
    result = submit_with_browser(prepared, headless=True, timeout_ms=1000)
    assert result.status == "requires_manual_submission"


def test_unknown_fields_do_not_fabricate_data() -> None:
    from job_apply.apply import fill_known_fields

    class FakeLocator:
        def __init__(self) -> None:
            self.count_value = 0

        @property
        def first(self) -> FakeLocator:
            return self

        @property
        def count(self) -> int:
            return self.count_value

        def is_visible(self) -> bool:
            return True

        def fill(self, *_: object, **__: object) -> None:
            raise AssertionError("must not fill without a known value")

    class FakePage:
        def locator(self, selector: str) -> FakeLocator:
            return FakeLocator()

    prepared = PreparedApplication(
        job=job(),
        resume_pdf=None,
        resume_audit=None,
        cover_letter=None,
        answers={},
        apply_url="https://x",
        platform="greenhouse",
        auto_submit_permitted=True,
        blocking=[],
    )
    assert fill_known_fields(FakePage(), prepared) == 0


def test_linkedin_needs_explicit_risk_acknowledgement() -> None:
    """No public API + ToS ban = the candidate must accept the risk by name."""

    auth = SubmissionAuthorization(granted_by="tejas", granted_at="2026-12-09", platforms={"linkedin": True})
    permitted, blocking = decide_mode(job("linkedin"), authorization=auth, execution_mode="autonomous")
    assert not permitted and any("risk" in b for b in blocking)

    acked = SubmissionAuthorization(
        granted_by="tejas",
        granted_at="2026-12-09",
        platforms={"linkedin": True, "naukri": True},
        risk_acknowledged=True,
        risk_statement="candidate accepts that browser automation on this platform may breach its terms",
    )
    permitted, blocking = decide_mode(job("linkedin"), authorization=acked, execution_mode="autonomous")
    assert permitted and blocking == []
    permitted, blocking = decide_mode(job("naukri"), authorization=acked, execution_mode="autonomous")
    assert permitted and blocking == []


def test_needs_human_ignores_captcha_script_text(tmp_path: Path) -> None:
    """A page embedding hCaptcha *javascript* is not a CAPTCHA the candidate must solve."""

    html = tmp_path / "form.html"
    html.write_text(
        """<!doctype html><html><body>
        <script>window.hcaptchaSitekey="x"; /* renderRecaptcha if needed */</script>
        <form><input name="FirstName"><input name="Email"><button type="submit">Submit</button></form>
        </body></html>""",
        encoding="utf-8",
    )

    class FakePage:
        def content(self) -> str:
            return html.read_text(encoding="utf-8")

        def inner_text(self, *_a: object, **_k: object) -> str:
            return "First name\nEmail\nSubmit application"

        def locator(self, _selector: str) -> object:
            class _L:
                def count(self) -> int:
                    return 0

            return _L()

    from job_apply.apply import _needs_human

    assert _needs_human(FakePage()) is False


def test_visible_captcha_gate_still_blocks(tmp_path: Path) -> None:
    html = tmp_path / "gate.html"
    html.write_text(
        """<!doctype html><html><body><div class="g-recaptcha">Select all squares with traffic lights
        </div></body></html>""",
        encoding="utf-8",
    )

    class FakePage:
        def content(self) -> str:
            return html.read_text(encoding="utf-8")

        def inner_text(self, *_a: object, **_k: object) -> str:
            return "Please verify you are a human. Select all squares with traffic lights."

        def locator(self, _selector: str) -> object:
            class _L:
                def count(self) -> int:
                    return 1

                def is_visible(self) -> bool:
                    return True

            return _L()

    from job_apply.apply import _needs_human

    assert _needs_human(FakePage()) is True


def test_capitalised_ats_field_names_are_filled(tmp_path: Path) -> None:
    """Greenhouse/Lever post `FirstName`, `Email`, `Phone`; a lowercase-only map fills nothing."""

    pytest.importorskip("playwright")
    from playwright.sync_api import sync_playwright

    from job_apply.apply import fill_known_fields

    portal = tmp_path / "greenhouse.html"
    portal.write_text(
        """<!doctype html><html><body><form>
        <input name="FirstName" required><input name="LastName" required>
        <input name="Email" type="email" required><input name="Phone" type="tel">
        <select name="Country"><option value="IN">India</option></select>
        </form></body></html>""",
        encoding="utf-8",
    )
    prepared = prepare(
        job(),
        resume_pdf=None,
        resume_audit=None,
        answers=[
            ScreeningAnswer(key="full_name", question="Name", answer="Tejas Abhuday Pandey", verified=True),
            ScreeningAnswer(key="email", question="Email", answer="tejas@example.com", verified=True),
            ScreeningAnswer(key="phone", question="Phone", answer="+91 9654339771", verified=True),
        ],
        cover_letter=None,
        authorization=AUTH,
        execution_mode="autonomous",
        contact=Contact(
            full_name="Tejas Abhuday Pandey",
            email="tejas@example.com",
            phone="+91 9654339771",
            location="Bengaluru, Karnataka, India",
        ),
    )
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        page = browser.new_page()
        try:
            page.goto(portal.as_uri(), timeout=15000)
            assert fill_known_fields(page, prepared) >= 4
            assert page.input_value("input[name='FirstName']") == "Tejas"
            assert page.input_value("input[name='LastName']") == "Abhuday Pandey"
            assert page.input_value("input[name='Email']") == "tejas@example.com"
        finally:
            browser.close()


def test_field_matching_is_normalised_not_literal() -> None:
    from job_apply.apply import _normalise

    for raw in ("FirstName", "first_name", "FIRST-NAME", " FirstName ", "firstname"):
        assert _normalise(raw) == "firstname", raw


def test_cookie_banner_is_declined_not_accepted(tmp_path: Path) -> None:
    """A consent dialog over the form is dismissed, preferring *decline*."""

    pytest.importorskip("playwright")
    from playwright.sync_api import sync_playwright

    from job_apply.apply import dismiss_cookie_banner

    page_html = tmp_path / "banner.html"
    page_html.write_text(
        """<!doctype html><html><body>
        <div id="banner">We use cookies
          <button id="dec">Decline all</button><button id="acc">Accept all</button>
        </div>
        <form><input name="Email"></form>
        <script>
          document.getElementById('dec').onclick = () => document.getElementById('banner').remove();
          document.getElementById('acc').onclick = () => document.getElementById('banner').remove();
        </script>
        </body></html>""",
        encoding="utf-8",
    )
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        page = browser.new_page()
        try:
            page.goto(page_html.as_uri(), timeout=15000)
            clicked = dismiss_cookie_banner(page)
            assert clicked == "Decline all"
            assert page.locator("#banner").count() == 0
        finally:
            browser.close()


def test_missing_cookie_banner_is_not_an_error(tmp_path: Path) -> None:
    pytest.importorskip("playwright")
    from playwright.sync_api import sync_playwright

    from job_apply.apply import dismiss_cookie_banner

    page_html = tmp_path / "clean.html"
    page_html.write_text("<html><body><form><input name='Email'></form></body></html>", encoding="utf-8")
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        page = browser.new_page()
        try:
            page.goto(page_html.as_uri(), timeout=15000)
            assert dismiss_cookie_banner(page) is None
        finally:
            browser.close()


def test_captcha_badge_is_not_a_challenge(tmp_path: Path) -> None:
    """ATS pages embed a 32px hCaptcha badge; only an on-screen box gates a human."""

    pytest.importorskip("playwright")
    from playwright.sync_api import sync_playwright

    from job_apply.apply import _challenge_visible

    badge = tmp_path / "badge.html"
    badge.write_text(
        """<!doctype html><html><body style="margin:0">
        <form><input name="Email"></form>
        <iframe src="about:blank" style="width:26px;height:26px;border:0"></iframe>
        </body></html>""",
        encoding="utf-8",
    )
    gate = tmp_path / "gate.html"
    gate.write_text(
        """<!doctype html><html><body style="margin:0">
        <div class="g-recaptcha" style="width:302px;height:90px;background:#eee"></div>
        </body></html>""",
        encoding="utf-8",
    )
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        page = browser.new_page(viewport={"width": 1280, "height": 800})
        try:
            page.goto(badge.as_uri(), timeout=15000)
            assert _challenge_visible(page) is False
            page.goto(gate.as_uri(), timeout=15000)
            assert _challenge_visible(page) is True
        finally:
            browser.close()


def test_apply_button_opens_the_hidden_form(tmp_path: Path) -> None:
    """Point72-style boards keep the form behind an Apply button."""

    pytest.importorskip("playwright")
    from playwright.sync_api import sync_playwright

    from job_apply.apply import open_application_form

    page_html = tmp_path / "modal.html"
    page_html.write_text(
        """<!doctype html><html><body>
        <button id="cta">Apply</button>
        <form id="f" style="display:none"><input name="Email"></form>
        <script>document.getElementById('cta').onclick = () =>
            document.getElementById('f').style.display = 'block';</script>
        </body></html>""",
        encoding="utf-8",
    )
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        page = browser.new_page()
        try:
            page.goto(page_html.as_uri(), timeout=15000)
            assert page.locator("input[name='Email']").is_visible() is False
            assert open_application_form(page) is True
            page.wait_for_timeout(300)
            assert page.locator("input[name='Email']").is_visible() is True
        finally:
            browser.close()


REJECTED_PORTAL = """<!doctype html><html><body>
<h1>Apply</h1><form id="f"><input name="Email">
<button type="submit">Submit application</button></form>
<script>document.getElementById('f').addEventListener('submit',(e)=>{e.preventDefault();
 document.body.innerHTML += '<p class="error">Resume/CV is required.</p>';});</script>
</body></html>"""


def test_a_form_that_still_shows_errors_is_never_reported_as_applied(tmp_path: Path) -> None:
    """Greenhouse answers "Resume/CV is required." — that must not read as success."""

    from job_apply.apply import submit_with_browser

    prepared = _prepared_job(tmp_path, "rejected.html", REJECTED_PORTAL)
    result = submit_with_browser(prepared, headless=True, timeout_ms=6000)
    assert result.status != "applied", "a rejected form was recorded as a submitted application"
    assert result.status in ("requires_candidate_input", "submission_unverified")


def test_confirmation_requires_the_form_to_be_gone(tmp_path: Path) -> None:
    from job_apply.apply import looks_confirmed

    class Ok:
        url = "https://boards.greenhouse.io/acme/jobs/1/thank-you"

        def content(self) -> str:
            return "<html><body><h1>Thank you for applying</h1></body></html>"

        def evaluate(self, _js: str) -> list[str]:
            return []

        def locator(self, _sel: str) -> object:
            class _L:
                def count(self) -> int:
                    return 0

                def all_inner_texts(self) -> list[str]:
                    return []

            return _L()

        def inner_text(self, *_a: object, **_k: object) -> str:
            return "Thank you for applying"

    class Rejected(Ok):
        def locator(self, _sel: str) -> object:
            class _L:
                def count(self) -> int:
                    return 1

                def all_inner_texts(self) -> list[str]:
                    return ["Resume/CV is required."]

            return _L()

        def evaluate(self, _js: str) -> list[str]:
            return ["Resume/CV is required."]

    assert looks_confirmed(Ok()) is True
    assert looks_confirmed(Rejected()) is False


QUESTIONNAIRE_PORTAL = """<!doctype html><html><body>
<div class="form-field"><label>Notice period
  <select id="n"><option value="">Select…</option><option>15 days or less</option><option>30 days or more</option></select>
</label></div>
<div class="form-field"><label>Are you willing to relocate?
  <select id="r"><option value="">Select…</option><option>Yes</option><option>No</option></select>
</label></div>
<div class="form-field"><label>Total years of experience
  <select id="y"><option value="">Select…</option><option>1</option><option>2</option><option>3</option></select>
</label></div>
</body></html>"""


def test_labelled_select_questions_are_answered_from_the_profile(tmp_path: Path) -> None:
    """LinkedIn/Naukri ask notice, relocation and experience as labelled dropdowns."""

    pytest.importorskip("playwright")
    from playwright.sync_api import sync_playwright

    from job_apply.apply import fill_labelled_selects

    page_html = tmp_path / "q.html"
    page_html.write_text(QUESTIONNAIRE_PORTAL, encoding="utf-8")
    prepared = prepare(
        job(),
        resume_pdf=None,
        resume_audit=None,
        answers=[
            ScreeningAnswer(key="notice_period_days", question="Notice", answer="15", verified=True),
            ScreeningAnswer(key="willing_to_relocate", question="Relocate", answer="Yes", verified=True),
            ScreeningAnswer(key="total_experience_years", question="Experience", answer="1.5", verified=True),
        ],
        cover_letter=None,
        authorization=AUTH,
        execution_mode="autonomous",
    )
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        page = browser.new_page()
        try:
            page.goto(page_html.as_uri(), timeout=15000)
            answered = fill_labelled_selects(page, prepared)
            assert answered == 3, answered
            assert page.input_value("#n") == "15 days or less"
            assert page.input_value("#r") == "Yes"
            # 1.5 must never round up into a claim of 2 years.
            assert page.input_value("#y") == "1"
        finally:
            browser.close()


def test_unanswered_selects_are_left_blank(tmp_path: Path) -> None:
    pytest.importorskip("playwright")
    from playwright.sync_api import sync_playwright

    from job_apply.apply import fill_labelled_selects

    page_html = tmp_path / "q2.html"
    page_html.write_text(
        """<html><body><label>Do you have a security clearance?
        <select id="s"><option value="">Select…</option><option>Yes</option><option>No</option></select>
        </label></body></html>""",
        encoding="utf-8",
    )
    prepared = prepare(job(), resume_pdf=None, resume_audit=None, answers=[], cover_letter=None,
                       authorization=AUTH, execution_mode="autonomous")
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        page = browser.new_page()
        try:
            page.goto(page_html.as_uri(), timeout=15000)
            assert fill_labelled_selects(page, prepared) == 0
            assert page.input_value("#s") == ""  # never guessed
        finally:
            browser.close()
