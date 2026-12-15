"""Assisted-apply mode.

Why this exists: LinkedIn, Naukri, Indeed and most Indian portals have no
candidate-facing apply API, and their terms prohibit automated submission. This
module therefore never submits. It opens a *visible* browser using the
candidate's own already-logged-in profile, prefills the fields it can prove
(name, email, phone, location, links, résumé upload), highlights the submit
button, and hands control to the human.

Hard rules enforced here:
  * refuses unless ``config/assist.yaml`` enables the platform *and* records a
    named risk acknowledgement;
  * always visible — a headless request is refused;
  * never clicks submit, never solves CAPTCHA/MFA, never spoofs a fingerprint;
  * only records ``applied`` when the candidate clicked submit and confirmation
    text was observed afterwards.
"""

from __future__ import annotations

import contextlib
import logging
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, ConfigDict, Field

from .apply import PreparedApplication, _attach_resume, _needs_human, fill_known_fields
from .db import Database
from .paths import CONFIG_DIR

log = logging.getLogger(__name__)

CONFIRMATION_MARKERS = (
    "thank you",
    "application received",
    "application submitted",
    "we've received",
    "successfully submitted",
)


class AssistPolicy(BaseModel):
    """Operator-supplied risk acceptance for assisted apply."""

    model_config = ConfigDict(extra="forbid")

    enabled: bool = False
    risk_acknowledged_by: str | None = None
    risk_acknowledged_at: str | None = None
    platforms: dict[str, bool] = Field(default_factory=dict)
    browser_profile_dir: str | None = None
    browser_channel: str | None = None
    keep_open_seconds: int = 0

    def allows(self, platform: str) -> bool:
        return bool(self.enabled and self.risk_acknowledged_by and self.platforms.get(platform, False))


def assist_policy(path: Path | str | None = None) -> AssistPolicy:
    candidate = Path(path) if path else CONFIG_DIR / "assist.yaml"
    if not candidate.exists():
        return AssistPolicy()
    data = yaml.safe_load(candidate.read_text(encoding="utf-8")) or {}
    if not isinstance(data, dict):
        raise ValueError(f"{candidate}: expected a mapping")
    return AssistPolicy.model_validate(data)


@dataclass
class AssistResult:
    status: str  # refused | requires_candidate_input | awaiting_manual_submit | submitted_by_candidate
    filled_fields: int = 0
    resume_attached: bool = False
    evidence: str | None = None
    reason: str | None = None


def _refuse(reason: str) -> AssistResult:
    return AssistResult(status="refused", reason=reason)


def _open_context(pw: Any, profile_dir: Path | None, *, headless: bool = True) -> tuple[Any, Any]:
    """Return (browser_or_context, context). Background (headless) is the default."""

    if profile_dir is not None:
        context = pw.chromium.launch_persistent_context(
            user_data_dir=str(profile_dir),
            headless=headless,
            accept_downloads=False,
        )
        return context, context
    browser = pw.chromium.launch(headless=headless)
    context = browser.new_context(accept_downloads=False)
    return browser, context


def rendered_text(page: Any) -> str:
    """Visible text only.

    ``page.content()`` includes inline scripts and attribute values, so a form
    whose ``onsubmit`` handler contains the word "thank you" would look like a
    successful submission. Only rendered text counts as evidence.
    """

    with contextlib.suppress(Exception):  # page may be closing
        text = page.inner_text("body")
        if text:
            return text
    try:
        return page.evaluate("() => document.body ? document.body.innerText : ''") or ""
    except Exception:  # noqa: BLE001
        return ""


def observe_confirmation(page: Any) -> str | None:
    """Confirmation evidence, or None. Only meaningful *after* a human click."""

    content = rendered_text(page).lower()
    if any(marker in content for marker in CONFIRMATION_MARKERS):
        try:
            return page.url
        except Exception:  # noqa: BLE001
            return "confirmation-observed"
    return None


def _prefill(page: Any, prepared: PreparedApplication) -> tuple[int, bool]:
    from .apply import fill_labelled_selects

    filled = fill_known_fields(page, prepared) + fill_labelled_selects(page, prepared)
    attached = False
    if prepared.resume_pdf is not None:
        attached = _attach_resume(page, prepared.resume_pdf)
    _highlight_submit(page)
    return filled, attached


def _highlight_submit(page: Any) -> None:
    """Scroll the submit control into view and outline it — no clicking."""

    for selector in ('button[type="submit"]', 'input[type="submit"]', "button:has-text('Submit')", "button:has-text('Apply')"):
        try:
            locator = page.locator(selector).first
            if locator.count() and locator.is_visible():
                locator.scroll_into_view_if_needed(timeout=2000)
                page.evaluate(
                    """(el) => { el.style.outline = '3px solid #d97706'; el.style.outlineOffset = '2px'; }""",
                    locator.element_handle(),
                )
                return
        except Exception as exc:  # noqa: BLE001 - cosmetic only
            log.debug("submit highlight skipped for %s: %s", selector, exc)


def assist(
    prepared: PreparedApplication,
    *,
    policy: AssistPolicy | None = None,
    profile_dir: Path | None = None,
    wait_seconds: int | None = None,
    headless: bool = True,
) -> AssistResult:
    """Prefill and hand over. Never submits. Human clicks submit.

    Runs in the background by default: a window only appears when the caller
    explicitly asks for a visible session, because assist needs a human click.
    """

    policy = policy or assist_policy()
    if not policy.enabled:
        return _refuse("assist mode is disabled (config/assist.yaml: enabled: false)")
    if not policy.risk_acknowledged_by:
        return _refuse("no risk acknowledgement recorded (risk_acknowledged_by is empty)")
    if not policy.platforms.get(prepared.platform, False):
        return _refuse(
            f"assist mode is not enabled for {prepared.platform!r}; enable it in config/assist.yaml after reading "
            "that platform's candidate terms"
        )
    if headless:
        return _refuse("assisted apply must be visible; headless mode is refused")

    try:
        from playwright.sync_api import sync_playwright  # type: ignore[import-not-found]
    except ImportError:
        return _refuse("playwright not installed (pip install 'playwright' && playwright install chromium)")

    window = policy.keep_open_seconds if wait_seconds is None else wait_seconds
    target = Path(profile_dir) if profile_dir else (Path(policy.browser_profile_dir).expanduser() if policy.browser_profile_dir else None)

    with sync_playwright() as pw:
        browser, context = _open_context(pw, target, headless=headless)
        page = context.new_page()
        try:
            page.goto(prepared.apply_url, timeout=45_000, wait_until="domcontentloaded")
            if _needs_human(page):
                return AssistResult(
                    status="requires_candidate_input",
                    reason="login, MFA or CAPTCHA present — finish it yourself, then rerun; nothing is bypassed",
                    evidence=page.url,
                )
            filled, attached = _prefill(page, prepared)
            if filled == 0:
                return AssistResult(
                    status="requires_candidate_input",
                    reason="no recognised application fields on this page; open it manually",
                    resume_attached=attached,
                    evidence=page.url,
                )
            if window > 0:
                deadline = time.monotonic() + window
                while time.monotonic() < deadline:
                    page.wait_for_timeout(1000)
                    confirmed = observe_confirmation(page)
                    if confirmed:
                        return AssistResult(
                            status="submitted_by_candidate",
                            filled_fields=filled,
                            resume_attached=attached,
                            evidence=confirmed,
                            reason="candidate clicked submit; confirmation text observed",
                        )
            return AssistResult(
                status="awaiting_manual_submit",
                filled_fields=filled,
                resume_attached=attached,
                evidence=page.url,
                reason="form prefilled; submit button highlighted — click it yourself",
            )
        finally:
            try:
                context.close()
            finally:
                if browser is not context:
                    browser.close()


def record_assist_result(db: Database, app_id: str, result: AssistResult, *, job_id: str | None = None) -> None:
    """Persist an assist outcome without ever inventing a submission."""

    if result.status == "submitted_by_candidate":
        from .models import utcnow

        db.transition_application(
            app_id,
            "applied",
            confirmation_evidence=result.evidence,
            application_date=utcnow(),
        )
        return
    if result.status == "requires_candidate_input":
        db.transition_application(app_id, "requires_candidate_input", detail=result.reason)
        db.add_pending_action("candidate_action", job_id, app_id, result.reason, {"evidence": result.evidence})
        return
    db.transition_application(app_id, "requires_manual_submission", detail=result.reason)
    db.add_pending_action(
        "manual_click_submit",
        job_id,
        app_id,
        result.reason,
        {"filled_fields": result.filled_fields, "resume_attached": result.resume_attached, "evidence": result.evidence},
    )


__all__ = [
    "LOGIN_URLS",
    "AssistPolicy",
    "AssistResult",
    "assist",
    "assist_login",
    "assist_policy",
    "observe_confirmation",
    "profile_dir_for",
    "record_assist_result",
    "rendered_text",
]


LOGIN_URLS = {
    "linkedin": "https://www.linkedin.com/login",
    "naukri": "https://www.naukri.com/nlogin/login",
    "indeed": "https://secure.indeed.com/account/login",
    "greenhouse": "https://my.greenhouse.io/users/sign_in",
    "lever": "https://jobs.lever.co/",
    "ashby": "https://jobs.ashbyhq.com/",
    "generic": "https://example.com/",
}


def profile_dir_for(platform: str, policy: AssistPolicy | None = None) -> Path:
    """Per-board persistent profile directory under the configured base."""

    policy = policy or assist_policy()
    base = Path(policy.browser_profile_dir or "private/browser-profile").expanduser()
    return base if not platform else base / platform


def assist_login(
    platform: str,
    *,
    policy: AssistPolicy | None = None,
    wait_seconds: int = 600,
    headless: bool = False,
) -> AssistResult:
    """Open the platform's login page in the persistent profile and wait.

    Logging in once is what makes later assisted runs usable: the session lives
    in ``browser_profile_dir``, never in a credential file this skill can read.
    """

    policy = policy or assist_policy()
    if not policy.enabled:
        return _refuse("assist mode is disabled (config/assist.yaml: enabled: false)")
    if not policy.risk_acknowledged_by:
        return _refuse("no risk acknowledgement recorded (risk_acknowledged_by is empty)")
    if not policy.platforms.get(platform, False):
        return _refuse(f"assist mode is not enabled for {platform!r}")
    if not policy.browser_profile_dir:
        return _refuse("set browser_profile_dir in config/assist.yaml so the session can persist")
    if headless:
        return _refuse("login must be visible; headless mode is refused")
    try:
        from playwright.sync_api import sync_playwright  # type: ignore[import-not-found]
    except ImportError:
        return _refuse("playwright not installed")

    url = LOGIN_URLS.get(platform)
    if not url:
        return _refuse(f"unknown platform {platform!r}")
    # One profile per board: sharing a directory makes the second login overwrite
    # the first, which silently destroyed a Naukri session here.
    profile_dir = profile_dir_for(platform, policy)
    profile_dir.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as pw:
        context, _ = _open_context(pw, profile_dir, headless=False)
        page = context.new_page()
        try:
            page.goto(url, timeout=60_000, wait_until="domcontentloaded")
        except Exception as exc:  # noqa: BLE001 - user may still log in
            log.warning("login page load issue: %s", exc)
        deadline = time.monotonic() + max(wait_seconds, 0)
        while time.monotonic() < deadline:
            if not context.pages:
                break
            try:
                page.wait_for_timeout(1000)
            except Exception:  # noqa: BLE001 - window closed
                break
        with contextlib.suppress(Exception):
            context.close()
    return AssistResult(
        status="awaiting_manual_submit",
        evidence=url,
        reason=f"login window closed; session persisted in {profile_dir}",
    )
