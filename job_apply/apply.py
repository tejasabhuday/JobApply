"""Application submission engine.

Ground rules enforced here:
  * Automated submission only happens when the platform's own terms permit it
    *and* the candidate has written a per-platform authorisation file
    (``private/auth/submission_authorization.yaml``). Default: prepare + queue.
  * No CAPTCHA/MFA bypass, no fingerprint spoofing, no proxy rotation.
  * A submission is only recorded as ``applied`` when confirmation evidence was
    observed. Otherwise the state is ``submission_unverified``.
  * Blocked applications become ``requires_candidate_input`` and the run
    continues.
"""

from __future__ import annotations

import json
import logging
import re
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .chrome import ChromeAccess, close_context, open_context
from .config import SubmissionAuthorization
from .db import Database
from .models import Contact, JobPosting, MatchResult, ResumeAudit, ScreeningAnswer
from .paths import job_dir
from .safety import find_confidential

log = logging.getLogger(__name__)


@dataclass
class PreparedApplication:
    job: JobPosting
    resume_pdf: Path | None
    resume_audit: ResumeAudit | None
    cover_letter: str | None
    answers: dict[str, str]
    apply_url: str
    platform: str
    auto_submit_permitted: bool
    blocking: list[str]

    def directory(self) -> Path:
        return job_dir(self.job.id.replace(":", "_"))

    def write_package(self) -> Path:
        d = self.directory()
        payload = {
            "company": self.job.company,
            "title": self.job.title,
            "location": self.job.location,
            "apply_url": self.apply_url,
            "platform": self.platform,
            "resume_pdf": str(self.resume_pdf) if self.resume_pdf else None,
            "resume_audit": self.resume_audit.model_dump(mode="json") if self.resume_audit else None,
            "cover_letter": self.cover_letter,
            "screening_answers": self.answers,
            "auto_submit_permitted": self.auto_submit_permitted,
            "blocking": self.blocking,
        }
        (d / "application.json").write_text(json.dumps(payload, indent=2, sort_keys=True), encoding="utf-8")
        if self.cover_letter:
            (d / "cover_letter.txt").write_text(self.cover_letter, encoding="utf-8")
        if self.answers:
            (d / "screening_answers.json").write_text(
                json.dumps(self.answers, indent=2, sort_keys=True), encoding="utf-8"
            )
        return d


class SubmissionResult:
    def __init__(
        self,
        status: str,
        *,
        confirmation_ref: str | None = None,
        evidence: str | None = None,
        reason: str | None = None,
        screenshot: str | None = None,
    ) -> None:
        self.status = status
        self.confirmation_ref = confirmation_ref
        self.evidence = evidence
        self.reason = reason
        self.screenshot = screenshot


def platform_policy(platform: str) -> dict[str, Any]:
    """Static policy facts (verified dates live in config/platforms.yaml)."""

    return {
        "greenhouse": {
            "public_api": True,
            "submission_api": "employer-side only (Basic Auth job board key)",
            "browser_submission": "candidate-facing form; automation not authorised by default",
        },
        "lever": {
            "public_api": True,
            "submission_api": "requires company API key",
            "browser_submission": "candidate-facing form; automation not authorised by default",
        },
        "ashby": {
            "public_api": True,
            "submission_api": "authenticated employer endpoints only",
            "browser_submission": "candidate-facing form; automation not authorised by default",
        },
        "workday": {
            "public_api": False,
            "browser_submission": "requires account; manual by default",
        },
        "smartrecruiters": {
            "public_api": True,
            "browser_submission": "candidate-facing form; automation not authorised by default",
        },
        "generic": {
            "public_api": False,
            "browser_submission": "unknown; always manual",
        },
        "linkedin": {"discovery": "manual/search-engine only", "submission": "manual"},
        "naukri": {"discovery": "manual/search-engine only", "submission": "manual (platform AI applies for you)"},
        "indeed": {"discovery": "manual/search-engine only", "submission": "manual"},
    }


def decide_mode(
    job: JobPosting,
    *,
    authorization: SubmissionAuthorization,
    execution_mode: str,
) -> tuple[bool, list[str]]:
    """Return (auto_submit_permitted, blocking_reasons)."""

    policy = platform_policy(job.source).get(job.source, {})
    blocking: list[str] = []
    if execution_mode != "autonomous":
        blocking.append(f"execution mode is {execution_mode}")
    if not authorization.permits(job.source):
        blocking.append(f"no candidate authorisation for automated submission on {job.source}")
    no_public_path = not policy.get("public_api", False) or job.source in {
        "generic",
        "workday",
        "linkedin",
        "naukri",
        "indeed",
    }
    if no_public_path and not (authorization.risk_acknowledged and authorization.risk_statement):
        blocking.append(
            f"{job.source} has no documented public submission path and automation may breach its "
            "terms; explicit risk acknowledgement is required"
        )
    return (not blocking, blocking)


def prepare(
    job: JobPosting,
    *,
    resume_pdf: Path | None,
    resume_audit: ResumeAudit | None,
    answers: list[ScreeningAnswer],
    cover_letter: str | None,
    authorization: SubmissionAuthorization,
    execution_mode: str,
    contact: Contact | None = None,
) -> PreparedApplication:
    # An unverified screening answer is a guess; never send it.
    answer_map = {a.key: a.answer for a in answers if a.verified}
    if contact is not None:
        # Verified profile facts only; never guessed. Screening answers win on
        # collision because they are job-specific.
        contact_facts = {
            "full_name": contact.full_name,
            "email": str(contact.email),
            "phone": contact.phone,
            "current_location": contact.location,
            "linkedin": contact.linkedin or "",
            "github": contact.github or "",
            "portfolio": contact.portfolio or "",
        }
        answer_map = {**{k: v for k, v in contact_facts.items() if v}, **answer_map}
    permitted, blocking = decide_mode(job, authorization=authorization, execution_mode=execution_mode)
    prepared = PreparedApplication(
        job=job,
        resume_pdf=resume_pdf,
        resume_audit=resume_audit,
        cover_letter=cover_letter,
        answers=answer_map,
        apply_url=job.apply_url,
        platform=job.source,
        auto_submit_permitted=permitted,
        blocking=blocking,
    )
    prepared.write_package()
    return prepared


def _evidence(page: Any, prepared: PreparedApplication, tag: str) -> str | None:
    """Screenshot where the run stopped; a blocked form must be diagnosable."""

    from .paths import job_dir

    try:
        path = job_dir(prepared.job.id.replace(":", "_")) / f"{tag}.png"
        page.screenshot(path=str(path), full_page=False)
        return str(path)
    except Exception as exc:  # noqa: BLE001 - evidence is best-effort
        log.debug("evidence screenshot failed: %s", exc)
        return None


def submit_with_browser(
    prepared: PreparedApplication,
    *,
    profile_dir: Path | None = None,
    headless: bool = True,
    timeout_ms: int = 45_000,
    access: ChromeAccess | None = None,
) -> SubmissionResult:
    """Fill and submit a candidate-facing form using Playwright.

    Only used when ``prepared.auto_submit_permitted`` is true. ``access`` selects
    the browser — normally the operator's own Chrome session, so an already
    signed-in account does not hit a login wall. Detects CAPTCHA / MFA / login
    walls and stops instead of attempting to bypass them.
    """

    if not prepared.auto_submit_permitted:
        return SubmissionResult("requires_manual_submission", reason="; ".join(prepared.blocking))
    try:
        from playwright.sync_api import sync_playwright  # type: ignore[import-not-found]
    except ImportError:
        return SubmissionResult("requires_manual_submission", reason="playwright not installed")

    from .paths import PRIVATE_DIR

    profile = Path(profile_dir) if profile_dir else None
    state_file = (profile or PRIVATE_DIR / "auth") / f"{prepared.platform}_storage_state.json"
    persistent = profile is not None and profile.exists()
    with sync_playwright() as pw:
        if access is not None and access.mode != "bundled":
            # The operator's own browser: their session, their keychain, their
            # fingerprint. We only add a page.
            context, owns = open_context(pw, access, headless=headless)
        elif persistent:
            # A signed-in persistent profile is the only way an unattended run
            # survives an auth wall; it is still the operator's own account.
            context = pw.chromium.launch_persistent_context(
                user_data_dir=str(profile),
                headless=headless,
                viewport={"width": 1400, "height": 1000},
                locale="en-IN",
                accept_downloads=False,
            )
            owns = True
        else:
            browser = pw.chromium.launch(headless=headless)
            context = browser.new_context(
                storage_state=str(state_file) if state_file.exists() else None,
                user_agent=None,
                accept_downloads=False,
            )
        page = context.new_page()
        try:
            from . import boards

            response = page.goto(prepared.apply_url, timeout=timeout_ms, wait_until="domcontentloaded")
            page.wait_for_timeout(2000)
            dismiss_cookie_banner(page)
            head_text = ""
            with suppress(Exception):
                head_text = page.inner_text("body")[:600]
            if boards.is_dead_job(page.url, head_text, status=response.status if response else 0):
                # A dead link would fail every future drain too; record it once.
                return SubmissionResult(
                    "job_expired",
                    reason="job page no longer serves an application form",
                    evidence=page.url,
                )
            # Stop *before* submitting when a human gate is up: clicking submit
            # past an unsolved challenge would itself be an attempt to bypass it.
            if _login_wall(page):
                shot = _evidence(page, prepared, "blocked")
                return SubmissionResult(
                    "requires_candidate_input",
                    reason="sign-in wall: the form needs a logged-in account — not bypassed",
                    evidence=shot or page.url,
                )
            if _challenge_visible(page):
                shot = _evidence(page, prepared, "blocked")
                return SubmissionResult(
                    "requires_candidate_input",
                    reason="human verification is on screen — stopped before submit, never solved",
                    evidence=shot or page.url,
                )
            if prepared.resume_pdf is None:
                return SubmissionResult("requires_candidate_input", reason="no validated resume to attach")
            filled = fill_known_fields(page, prepared) + fill_labelled_selects(page, prepared)
            if not filled and open_application_form(page):
                dismiss_cookie_banner(page)
                filled = fill_known_fields(page, prepared) + fill_labelled_selects(page, prepared)
            # Custom widgets (Greenhouse role=combobox questions) are invisible to
            # the native-select pass; without them every submit is rejected for a
            # "required" dropdown that was never answerable generically.
            with suppress(Exception):
                filled += boards.answer_widgets(page, prepared)
            if not filled:
                shot = _evidence(page, prepared, "unrecognised")
                return SubmissionResult(
                    "requires_manual_submission",
                    reason="no recognised application fields",
                    evidence=shot or page.url,
                )
            attached = _attach_resume(page, prepared.resume_pdf)
            if not attached:
                # Greenhouse's dropzone ignores set_input_files on the hidden input;
                # click the real control and answer the OS file chooser instead.
                with suppress(Exception):
                    attached = boards.upload_via_filechooser(page, prepared.resume_pdf)
            if not attached:
                log.warning("resume could not be attached on %s", prepared.apply_url)
            page.wait_for_timeout(1200)
            dismiss_cookie_banner(page)  # some dialogs appear after the first interaction
            if not _click_submit(page):
                return SubmissionResult(
                    "requires_manual_submission",
                    reason="filled the form but found no submit control",
                    evidence=page.url,
                )
            confirmation = _confirm_submission(page, timeout_ms=timeout_ms)
            shot = _evidence(page, prepared, "result")
            if not confirmation and _needs_human(page):
                return SubmissionResult(
                    "requires_candidate_input",
                    reason="the site asked for human verification after submit — stopped, not solved",
                    evidence=shot or page.url,
                    screenshot=shot,
                )
            if confirmation:
                # evidence stays the landing URL; the screenshot is extra proof.
                return SubmissionResult(
                    "applied", confirmation_ref=confirmation, evidence=page.url, screenshot=shot
                )
            return SubmissionResult(
                "submission_unverified",
                reason="no confirmation text detected",
                evidence=shot or page.url,
                screenshot=shot,
            )
        finally:
            with suppress(Exception):
                page.close()
            if access is not None and access.mode != "bundled":
                close_context(context, owns)
            else:
                with suppress(Exception):
                    context.close()


#: A challenge the candidate must actually solve. Matched against *rendered*
#: text: an ATS page almost always ships reCAPTCHA/hCaptcha javascript, so
#: matching raw HTML reports a wall on every Greenhouse form and blocks the run.
_HUMAN_MARKERS = (
    "verify you are a human",
    "verify you are human",
    "i'm not a robot",
    "select all squares",
    "enter the code",
    "two-factor",
    "sign in to continue",
    "sign in to linkedin",
    "log in to continue",
)
_CHALLENGE_SELECTOR = (
    'iframe[src*="captcha"], iframe[src*="challenge"], .g-recaptcha, .h-captcha, [data-sitekey]'
)


#: Cookie-consent dialogs cover the form and swallow the submit click on most
#: ATS pages. Declining is tried first: it keeps the candidate's cookies, and a
#: banner is a consent choice, not a bot check, so dismissing it is not a
#: circumvention.
_CONSENT_SELECTORS = (
    "button:has-text('Decline all')",
    "button:has-text('Reject all')",
    "button:has-text('Only necessary')",
    "button:has-text('Decline Optional')",
    "button:has-text('Manage preferences')",
    "button:has-text('Decline')",
    "button:has-text('Accept all')",
    "button:has-text('Accept All')",
    "button:has-text('I agree')",
    "[aria-label*='decline' i]",
    "[aria-label*='close' i][role='button']",
)


def dismiss_cookie_banner(page: Any) -> str | None:
    """Dismiss a cookie-consent dialog. Returns the control used, or None."""

    for selector in _CONSENT_SELECTORS:
        with suppress(Exception):
            locator = page.locator(selector).first
            if locator.count() and locator.is_visible():
                label = (locator.inner_text(timeout=1500) or selector).strip()[:40]
                locator.click(timeout=3000)
                page.wait_for_timeout(600)
                return label
    return None


#: A challenge only gates a run when a *person* is being asked to act: a real
#: box, on screen, in the viewport, actually hit-testable. Every Greenhouse page
#: lays out a 302x90 hCaptcha widget below the fold whether or not it is being
#: asked for, and bounding-box size alone reported a wall on every form.
_IN_VIEWPORT_CHALLENGE_JS = """
(sel) => Array.from(document.querySelectorAll(sel)).slice(0, 8).some((el) => {
  const r = el.getBoundingClientRect();
  if (r.width < 120 || r.height < 60) return false;
  if (r.bottom <= 0 || r.top >= window.innerHeight) return false;
  const cs = getComputedStyle(el);
  if (cs.visibility === 'hidden' || cs.display === 'none' || parseFloat(cs.opacity) < 0.05) return false;
  const hit = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2);
  return !!hit && (el.contains(hit) || hit.contains(el));
})
"""


def _challenge_visible(page: Any) -> bool:
    """True when a CAPTCHA box is on screen and would stop a human mid-form."""

    with suppress(Exception):
        return bool(page.evaluate(_IN_VIEWPORT_CHALLENGE_JS, _CHALLENGE_SELECTOR))
    return False


def _login_wall(page: Any) -> bool:
    """A page that cannot be filled at all: a sign-in wall."""

    with suppress(Exception):
        if page.locator("input[type='password']:visible").count():
            return True
    url = (getattr(page, "url", "") or "").lower()
    return "authwall" in url or "/login" in url or "/checkpoint" in url or "/uas/login" in url


def _needs_human(page: Any) -> bool:
    """True when a human gate is actually on screen."""

    if _login_wall(page) or _challenge_visible(page):
        return True
    from .assist import rendered_text

    text = rendered_text(page).lower()
    return bool(text) and any(marker in text for marker in _HUMAN_MARKERS)


#: Boards that render the posting first and reveal the real form on a click
#: (Point72, and most careers-site wrappers around Greenhouse).
_APPLY_CTA_SELECTORS = (
    "button:has-text('Apply now')",
    "a:has-text('Apply now')",
    "button:has-text('Apply for this job')",
    "a:has-text('Apply for this job')",
    ".application-link",
    "button:has-text('Apply')",
    "a:has-text('Apply')",
    "a:has-text('Submit application')",
)


def open_application_form(page: Any) -> bool:
    """Reveal a form that sits behind an Apply control. True if fields appeared."""

    for selector in _APPLY_CTA_SELECTORS:
        with suppress(Exception):
            locator = page.locator(selector).first
            if not locator.count() or not locator.is_visible():
                continue
            locator.click(timeout=4000)
            with suppress(Exception):
                page.wait_for_selector("input:visible, textarea:visible, select:visible", timeout=6000)
            page.wait_for_timeout(800)
            if page.locator("input:visible, textarea:visible").count():
                return True
    return False


#: Canonical answer key -> the labels ATS forms actually use. Matched on a
#: normalised name/id/autocomplete/aria-label, so `FirstName`, `first_name`,
#: `first-name` and `First name` all hit the same key.
FIELD_ALIASES: dict[str, tuple[str, ...]] = {
    "first_name": ("first name", "given name", "fname", "first"),
    "last_name": ("last name", "family name", "surname", "lname", "last"),
    "full_name": ("full name", "name", "your name", "candidate name"),
    "email": ("email", "email address", "e mail", "work email", "email id"),
    "phone": ("phone", "phone number", "mobile", "mobile number", "telephone", "contact number"),
    "current_location": ("current location", "location", "current city", "city"),
    "linkedin": ("linkedin", "linkedin profile", "linkedin url"),
    "github": ("github", "github url", "github profile"),
    "portfolio": ("portfolio", "website", "website url", "personal website", "url"),
    "notice_period_days": ("notice period", "notice period days", "notice period in days", "notice"),
    "current_ctc_lpa": ("current ctc", "current salary", "current compensation", "current ctc lpa"),
    "expected_ctc_lpa": (
        "expected ctc",
        "expected salary",
        "desired salary",
        "expected compensation",
        "expected ctc lpa",
        "ctc expectation",
    ),
    "willing_to_relocate": ("relocate", "willing to relocate", "relocation", "open to relocation"),
    "total_experience_years": ("total experience", "years of experience", "experience", "total experience years"),
    "preferred_work_arrangement": ("work arrangement", "preferred work arrangement", "work mode"),
    "school": ("school", "university", "college", "institution", "name of school"),
    "degree": ("degree", "degree obtained", "qualification"),
    "discipline": ("discipline", "field of study", "major", "stream", "specialization"),
    "graduation_year": ("graduation year", "year of graduation", "expected graduation", "passing year"),
    "is_current_student": ("are you currently a student", "currently a student"),
}


def _normalise(value: str) -> str:
    """`FirstName`, `first_name`, `First name` -> `firstname`."""

    return re.sub(r"[^a-z0-9]", "", (value or "").lower())


def _variants(alias: str) -> tuple[str, ...]:
    parts = [p for p in re.split(r"[^A-Za-z0-9]+", alias) if p]
    if not parts:
        return ()
    camel = parts[0] + "".join(p.title() for p in parts[1:])
    return tuple(dict.fromkeys(["_".join(parts), camel, "-".join(parts), "".join(parts), alias]))


def _locator_for(page: Any, attr: str, variant: str) -> Any:
    # ` i` makes the attribute match case-insensitive (Chromium supports it).
    return page.locator(f'[{attr}="{variant}" i]')


def fill_known_fields(page: Any, prepared: PreparedApplication) -> int:
    """Fill recognised application fields from verified answers only.

    Matching is normalised, so the capitalisation an ATS chooses (`FirstName` on
    Greenhouse, `first_name` on Lever) does not decide whether we can apply. An
    unfilled *required* field is reported by the caller, never guessed around.
    """

    values: dict[str, str] = {}
    full_name = str(prepared.answers.get("full_name", ""))
    parts = full_name.split(" ", 1)
    if parts and parts[0]:
        values.setdefault("first_name", parts[0])
    if len(parts) > 1 and parts[1]:
        values.setdefault("last_name", parts[1])
    for key, value in prepared.answers.items():
        if key in FIELD_ALIASES and value:
            values[key] = str(value)
    if prepared.answers.get("portfolio"):
        values["portfolio"] = str(prepared.answers["portfolio"])

    filled = 0
    for key, aliases in FIELD_ALIASES.items():
        value = values.get(key)
        if not value:
            continue
        for alias in aliases:
            done = False
            for variant in _variants(alias):
                for attr in ("name", "id", "autocomplete", "aria-label", "data-test", "placeholder"):
                    try:
                        locator = _locator_for(page, attr, variant).first
                        if not locator.count() or not locator.is_visible():
                            continue
                        tag = (locator.evaluate("el => el.tagName") or "").lower()
                        if tag == "select":
                            _select_value(locator, value)
                        else:
                            locator.fill(value, timeout=3000)
                        filled += 1
                        done = True
                        break
                    except Exception as exc:  # noqa: BLE001 - try the next selector
                        log.debug("field %s=%s not fillable: %s", attr, variant, exc)
                        continue
                if done:
                    break
            if done:
                break
    return filled


#: Reads every visible single-select with the text a human would read as its
#: question, plus its options, in one pass.
_SELECT_SCAN_JS = """
() => Array.from(document.querySelectorAll('select')).filter((s) => {
  const r = s.getBoundingClientRect();
  return r.width > 0 && r.height > 0 && !s.multiple && !s.disabled;
}).map((s) => {
  let label = s.getAttribute('aria-label') || '';
  if (!label && s.labels && s.labels.length) {
    label = Array.from(s.labels).map((l) => l.textContent || '').join(' ');
  }
  if (!label) { const wrap = s.closest('label'); if (wrap) label = wrap.textContent || ''; }
  if (!label) { const ff = s.closest('.form-field, .application-form-field, [class*="field"]'); if (ff) label = ff.textContent || ''; }
  return {
    label: (label || '').replace(/\s+/g, ' ').trim().slice(0, 200),
    options: Array.from(s.options).map((o) => ({ label: (o.textContent || '').trim(), value: o.value })),
  };
})
"""

_YES = {"yes", "y", "true", "yeah"}
_NO = {"no", "n", "false"}


def _option_number(text: str) -> float | None:
    match = re.search(r"\d+(?:\.\d+)?", text or "")
    return float(match.group(0)) if match else None


def choose_option(options: list[dict[str, str]], value: str) -> str | None:
    """Pick the option that states the profile's answer. Never invents one."""

    usable = [o for o in options if (o.get("label") or o.get("value"))]
    if not usable:
        return None
    target = _normalise(value)
    for option in usable:
        if _normalise(option.get("label") or "") == target or _normalise(option.get("value") or "") == target:
            return option.get("value") or option.get("label")
    if target in _YES or target in _NO:
        wanted = _YES if target in _YES else _NO
        for option in usable:
            if _normalise(option.get("label") or "") in wanted:
                return option.get("value") or option.get("label")
    answer = _option_number(value)
    if answer is not None:
        # "15 days or less" answers 15; a range option is only taken when it
        # contains the number, and a number is never rounded upward.
        containing = [o for o in usable if _option_number(o.get("label") or "") is not None
                      and str(int(answer)) in _normalise(o.get("label") or "")]
        if containing:
            return containing[0].get("value") or containing[0].get("label")
        numeric: list[tuple[float, dict[str, str]]] = []
        for o in usable:
            n = _option_number(o.get("label") or "")
            if n is not None:
                numeric.append((n, o))
        below = [pair for pair in numeric if pair[0] <= answer]
        if below:
            return max(below, key=lambda pair: pair[0])[1].get("value") or max(
                below, key=lambda pair: pair[0]
            )[1].get("label")
    return None


def fill_labelled_selects(page: Any, prepared: PreparedApplication) -> int:
    """Answer dropdown questions (notice period, relocation, experience, degree).

    These questions are labelled by adjacent text rather than by a field name,
    so they are matched on the question a human would read. Anything unanswerable
    is left on "Select…" and reported by the caller, never guessed.
    """

    with suppress(Exception):
        selects = page.evaluate(_SELECT_SCAN_JS) or []
    if not selects:
        return 0
    values = {k: str(v) for k, v in prepared.answers.items() if v and k in FIELD_ALIASES}
    answered = 0
    try:
        locators = page.locator("select")
        count = locators.count()
    except Exception as exc:  # noqa: BLE001
        log.debug("select scan failed: %s", exc)
        return 0
    scanned = 0
    for index in range(count):
        locator = locators.nth(index)
        with suppress(Exception):
            if not locator.is_visible():
                continue
            if scanned >= len(selects):
                break
            meta = selects[scanned]
            scanned += 1
            label = _normalise(meta.get("label") or "")
            if not label:
                continue
            for key, aliases in FIELD_ALIASES.items():
                value = values.get(key)
                if not value:
                    continue
                if not any(_normalise(alias) in label for alias in aliases):
                    continue
                choice = choose_option(meta.get("options") or [], value)
                if choice is None:
                    continue
                try:
                    locator.select_option(value=choice, timeout=2500)
                    answered += 1
                except Exception:  # noqa: BLE001 - value may be label-only
                    with suppress(Exception):
                        locator.select_option(label=choice, timeout=2500)
                        answered += 1
                break
    return answered


def _select_value(locator: Any, value: str) -> None:
    """Pick a dropdown option whose label or value matches, without guessing."""

    for attempt in (
        lambda: locator.select_option(label=value, timeout=2500),
        lambda: locator.select_option(value=value, timeout=2500),
    ):
        try:
            attempt()
            return
        except Exception as exc:  # noqa: BLE001 - no matching option, leave it alone
            log.debug("select %r unmatched: %s", value, exc)


_RESUME_LABEL = re.compile(r"resume|cv|curriculum|c.v.", re.I)


def _attach_resume(page: Any, pdf: Path) -> bool:
    """Attach the resume where the ATS will actually see it."""

    with suppress(Exception):
        inputs = page.locator('input[type="file"]')
        for index in range(min(inputs.count(), 4)):
            candidate = inputs.nth(index)
            label = " ".join(
                filter(
                    None,
                    [
                        candidate.get_attribute("name") or "",
                        candidate.get_attribute("id") or "",
                        candidate.get_attribute("aria-label") or "",
                    ],
                )
            )
            if not label or _RESUME_LABEL.search(label):
                candidate.set_input_files(str(pdf), timeout=5000)
                return True
    # Custom dropzone (Greenhouse, Lever): click the control that opens the
    # system file chooser and hand it the file.
    for selector in (
        "button:has-text('Attach')",
        "a:has-text('Attach')",
        "text=/choose file/i",
        "[data-test-id='resume-chooser']",
        "text=/upload resume/i",
    ):
        with suppress(Exception):
            with page.expect_file_chooser(timeout=4000) as chooser:
                page.locator(selector).first.click(timeout=3000)
            chooser.value.set_files(str(pdf))
            return True
    with suppress(Exception):
        first = page.locator('input[type="file"]').first
        if first.count():
            first.set_input_files(str(pdf), timeout=5000)
            return True
    log.warning("no resume upload control accepted the file")
    return False


SUBMIT_SELECTORS = (
    'button[type="submit"]',
    'input[type="submit"]',
    "button:has-text('Submit application')",
    "button:has-text('Submit')",
    "button:has-text('Apply')",
    "[data-testid*=submit i]",
)


def _click_submit(page: Any) -> bool:
    """Click an application submit control. Only called when automation is authorised."""

    for selector in SUBMIT_SELECTORS:
        try:
            locator = page.locator(selector).first
            if locator.count() and locator.is_visible():
                locator.click(timeout=5000)
                return True
        except Exception as exc:  # noqa: BLE001 - try the next selector
            log.debug("submit selector %s failed: %s", selector, exc)
    return False


#: A form that answers "Resume/CV is required." has NOT been submitted. Matching
#: only a success word counted five rejected forms as applications.
_ERROR_SCAN_JS = """
() => Array.from(document.querySelectorAll('p,span,div,small,li,label'))
  .filter((e) => e.offsetParent !== null)
  .map((e) => (e.textContent || '').trim())
  .filter((t) => t && t.length < 160 &&
    /required|please (provide|enter|fix|select|choose)|invalid|can'?t be blank|cannot be blank/i.test(t))
  .slice(0, 8)
"""


def looks_confirmed(page: Any) -> bool:
    """True only when the page confirms receipt *and* reports no field errors."""

    from .assist import CONFIRMATION_MARKERS, rendered_text

    with suppress(Exception):
        if page.evaluate(_ERROR_SCAN_JS):
            return False
    text = rendered_text(page).lower()
    return bool(text) and any(marker in text for marker in CONFIRMATION_MARKERS)


def _confirm_submission(page: Any, *, timeout_ms: int) -> str | None:
    try:
        page.wait_for_timeout(min(timeout_ms, 8000))
    except Exception:  # noqa: BLE001
        return None
    if looks_confirmed(page):
        return page.url
    return None


def cover_letter_for(job: JobPosting, kb: Any, *, max_chars: int = 1200) -> str:
    """Deterministic, evidence-grounded cover letter (no fabrication)."""

    from .matching import classify_role_family

    family = classify_role_family(job.title, job.description_text)
    top = [a for a in kb.usable_achievements() if family in a.target_roles][:2] or kb.usable_achievements()[:2]
    lines = [
        f"Dear Hiring Team at {job.company},",
        "",
        f"I am applying for the {job.title} role. {kb.summary.split('.')[0]}.",
        "",
    ]
    for ach in top:
        lines.append(f"- {ach.best_bullet(family)}")
    lines += [
        "",
        f"I would welcome the chance to discuss how this experience maps to the {job.title} requirements.",
        "",
        "Best regards,",
        kb.contact.full_name,
        kb.contact.email,
        kb.contact.phone,
    ]
    text = "\n".join(lines)
    assert not find_confidential(text), find_confidential(text)
    return text[:max_chars]


def record_result(
    db: Database,
    app_id: str,
    result: SubmissionResult,
    *,
    match: MatchResult | None = None,
    audit: ResumeAudit | None = None,
) -> None:
    fields: dict[str, Any] = {}
    if match:
        fields["ats_before"] = audit.ats_before if audit else None
        fields["ats_after"] = audit.ats_after if audit else None
    if result.status == "applied":
        from .models import utcnow

        evidence = result.evidence
        if result.screenshot:
            evidence = f"{evidence or ''} | screenshot: {result.screenshot}"
        fields.update(
            {
                "application_date": utcnow(),
                "confirmation_ref": result.confirmation_ref,
                "confirmation_evidence": evidence,
            }
        )
    elif result.reason:
        fields["failure_reason"] = result.reason
    db.transition_application(app_id, result.status, detail=result.reason, **fields)
