"""Per-board handlers for forms the generic driver cannot finish.

Greenhouse's apply panel renders its select questions as ``role="combobox"``
widgets, not native ``<select>`` elements (``fill_labelled_selects`` sees zero
selects), and its uploader ignores ``set_input_files`` on the hidden input —
only the OS file chooser satisfies it. This module answers those widgets with
the same verified profile values through the same matching rules: a question a
verified answer can answer is answered, everything else is left alone.
"""

from __future__ import annotations

import logging
from contextlib import suppress
from pathlib import Path
from typing import Any

from .apply import FIELD_ALIASES, choose_option

__all__ = [
    "answer_comboboxes",
    "answer_widgets",
    "combobox_choice",
    "is_dead_job",
    "is_greenhouse",
    "match_answer_for_label",
    "upload_via_filechooser",
]

log = logging.getLogger(__name__)

_GREENHOUSE_HOSTS = ("greenhouse.io",)

#: Death notices that boards show where a job was taken down. Checked only on
#: the first 600 visible characters — a job description may legitimately use
#: such a phrase deep in its body ("sponsorship is not available").
_DEAD_PHRASES = (
    "no longer available",
    "no longer accepting applications",
    "job has expired",
    "posting has expired",
    "has expired",
)


def is_dead_job(url: str, text: str, *, status: int = 0) -> bool:
    """True when the URL no longer serves an application form.

    Greenhouse redirects dead jobs to the board with ``?error=true``, Lever and
    Ashby print an availability notice, and some boards answer 4xx outright.
    Draining a queue of dead links one browser session at a time wastes the
    run budget; callers record ``job_expired`` and move on.
    """

    if "error=true" in (url or ""):
        return True
    if status >= 400:
        return True
    head = (text or "")[:600]
    low = head.lower()
    if any(phrase in low for phrase in _DEAD_PHRASES):
        return True
    # A bare 400/404 body has nothing else on it; a real page never does.
    return ("bad request" in low or "not found" in low) and len(head.strip()) < 200


def is_greenhouse(url: str) -> bool:
    host = (url.split("/")[2] if url.count("/") >= 2 else url).lower()
    return any(host == h or host.endswith("." + h) for h in _GREENHOUSE_HOSTS)


def match_answer_for_label(label: str, values: dict[str, str]) -> tuple[str, str] | None:
    """Return (key, value) for the first verified answer that answers this question.

    Matching is substring on normalised aliases, exactly like the native-select
    pass. A question no stored answer answers returns None — it is left on
    "Select…" and surfaces later as an unfilled required field, never guessed.
    """

    norm = _normalise(label)
    if not norm:
        return None
    for key, aliases in FIELD_ALIASES.items():
        value = values.get(key)
        if not value:
            continue
        if any(_normalise(alias) in norm for alias in aliases):
            return key, value
    return None


def _normalise(value: str) -> str:
    import re

    return re.sub(r"[^a-z0-9]+", " ", (value or "").lower()).strip()


def combobox_choice(options: list[str], value: str) -> str | None:
    """Pick the option a combobox should take for this verified answer.

    Delegates to ``choose_option`` so the semantics are identical to native
    selects: exact text first, yes/no equivalence, numeric containment, and a
    number is never rounded upward. Returns None when no option states the
    answer.
    """

    options = [o for o in (options or []) if (o or "").strip()]
    picked = choose_option([{"label": o, "value": o} for o in options], value)
    return picked if picked in options else None


#: Visible combobox widgets with the question text a human would read.
_COMBOBOX_SCAN_JS = """
() => Array.from(document.querySelectorAll('[role="combobox"]')).filter((el) => {
  const r = el.getBoundingClientRect();
  return r.width > 0 && r.height > 0 && !el.disabled && !el.getAttribute('aria-expanded')?.includes('bogus');
}).map((el) => {
  let label = el.getAttribute('aria-label') || '';
  if (!label && el.getAttribute('aria-labelledby')) {
    const ref = document.getElementById(el.getAttribute('aria-labelledby'));
    if (ref) label = ref.textContent || '';
  }
  if (!label || label.trim() === '') {
    const wrap = el.closest('[class*="question"], [class*="field"], fieldset, label') || el.parentElement;
    if (wrap) label = wrap.textContent || '';
  }
  return { label: (label || '').replace(/\\s+/g, ' ').trim().slice(0, 200) };
})
"""

_OPTIONS_SELECTORS = '[role="listbox"] [role="option"], [role="option"], .ui-select-menu-container li'


def _wait_options(page: Any, *, timeout_ms: int = 2500) -> list[str]:
    """Read the visible option labels of an opened combobox/listbox."""

    with suppress(Exception):
        page.wait_for_selector(_OPTIONS_SELECTORS, timeout=timeout_ms)
    opts: list[str] = []
    with suppress(Exception):
        loc = page.locator(_OPTIONS_SELECTORS)
        for i in range(min(loc.count(), 80)):
            item = loc.nth(i)
            with suppress(Exception):
                if not item.is_visible():
                    continue
                text = (item.inner_text() or "").strip()
                if text and text not in opts:
                    opts.append(text)
    return opts


def answer_comboboxes(page: Any, values: dict[str, str]) -> int:
    """Answer role=combobox questions with verified values. Returns count answered."""

    metas: list[dict[str, Any]] = []
    with suppress(Exception):
        metas = page.evaluate(_COMBOBOX_SCAN_JS) or []
    if not metas:
        return 0
    try:
        combos = page.locator('[role="combobox"]')
        total = combos.count()
    except Exception as exc:  # noqa: BLE001
        log.debug("combobox locator failed: %s", exc)
        return 0
    answered = 0
    for index, meta in enumerate(metas[:total]):
        match = match_answer_for_label(meta.get("label") or "", values)
        if not match:
            continue
        _, value = match
        try:
            combos.nth(index).click(timeout=3000)
        except Exception as exc:  # noqa: BLE001 - widget may not open
            log.debug("combobox %d would not open: %s", index, exc)
            continue
        options = _wait_options(page)
        choice = combobox_choice(options, value)
        if choice is None:
            with suppress(Exception):
                page.keyboard.press("Escape")
            continue
        clicked = False
        with suppress(Exception):
            page.get_by_role("option", name=choice, exact=True).first.click(timeout=2500)
            clicked = True
        if not clicked:
            with suppress(Exception):
                loc = page.locator(_OPTIONS_SELECTORS)
                for i in range(loc.count()):
                    item = loc.nth(i)
                    with suppress(Exception):
                        if (item.inner_text() or "").strip() == choice:
                            item.click(timeout=2000)
                            clicked = True
                            break
        if clicked:
            answered += 1
        else:
            with suppress(Exception):
                page.keyboard.press("Escape")
    return answered


#: Controls that open the OS file chooser on boards whose hidden input is inert.
_UPLOAD_SELECTORS = (
    "button:has-text('Upload resume')",
    "button:has-text('Upload Resume')",
    "text=/drag (and drop|&? ?drop)|browse files|choose file|upload resume/i",
    "[data-test-id*='file' i]",
    "[data-test-id*='upload' i]",
    "label[for]:has-text('resume')",
    "text=/attach (your )?resume/i",
)


def upload_via_filechooser(page: Any, pdf: Path) -> bool:
    """Attach the resume by driving the real file chooser, widget-first."""

    for selector in _UPLOAD_SELECTORS:
        with suppress(Exception):
            target = page.locator(selector).first
            if not target.count() or not target.is_visible():
                continue
            with page.expect_file_chooser(timeout=3500) as chooser:
                target.click(timeout=2500)
            chooser.value.set_files(str(pdf))
            return True
    # Last resort: a native input, even a hidden one, with force.
    with suppress(Exception):
        first = page.locator('input[type="file"]').first
        if first.count():
            first.set_input_files(str(pdf), timeout=4000, force=True)
            return True
    return False


def answer_widgets(page: Any, prepared: Any) -> int:
    """Board-specific question pass. No-op for boards without a handler."""

    url = getattr(prepared, "apply_url", "") or ""
    if not is_greenhouse(url):
        return 0
    values = {k: str(v) for k, v in (prepared.answers or {}).items() if v and k in FIELD_ALIASES}
    answered = answer_comboboxes(page, values)
    if answered:
        log.info("board handler: answered %d greenhouse combobox question(s)", answered)
    return answered
