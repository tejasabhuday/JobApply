"""Browser-based job discovery for boards without a public job API.

LinkedIn and Naukri expose no candidate-facing job API. This module reads the
*same search result pages a human sees*, through a real browser, using the
operator's own signed-in persistent profile — and it does nothing else:

* discovery only (no application, no form filling, no submission);
* visible/headed browser by default, never a stealth patch, never a proxy
  rotation, never a CAPTCHA or MFA solver;
* on any authwall/CAPTCHA/challenge marker it stops with :class:`BrowserBlocked`
  and records nothing, so a blocked board is reported instead of being
  circumvented;
* one page at a time with a human-paced delay between navigations.

Application on these platforms lives in :mod:`job_apply.assist` (prefill, then
a human clicks Submit).
"""

from __future__ import annotations

import re
import time
from collections.abc import Iterable
from contextlib import suppress
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Any, Literal
from urllib.parse import quote_plus

from bs4 import BeautifulSoup

from ..chrome import ChromeAccess, chrome_access, close_context, open_context
from ..models import JobPosting

__all__ = [
    "BLOCK_MARKERS",
    "BrowserBlocked",
    "BrowserSearchConfig",
    "detect_block",
    "parse_linkedin_cards",
    "parse_naukri_cards",
    "search",
]

#: Substrings that mean "a human has to act before this page is readable".
#: Matched case-insensitively against the rendered text of the page.
BLOCK_MARKERS = (
    "verify you are a human",
    "security check",
    "unusual traffic",
    "captcha",
    "checking if the site connection is secure",
    "sign in to linkedin",
    "join linkedin to see",
    "authwall",
)

_LINKEDIN_JOB = re.compile(r"/jobs/view/(?P<id>\d{6,})")
_AGE = re.compile(r"(?P<n>\d+)\s*(?P<unit>minute|hour|day|week|month)s?\s+ago", re.I)
_TODAY = re.compile(r"\b(today|just posted|just now|few minutes ago)\b", re.I)


class BrowserBlocked(RuntimeError):
    """A board returned an authwall, CAPTCHA or interstitial challenge."""

    def __init__(self, platform: str, detail: str = "") -> None:
        super().__init__(f"{platform}: blocked ({detail}) — not attempting to circumvent")
        self.platform = platform
        self.detail = detail


@dataclass(slots=True)
class BrowserSearchConfig:
    """Browser knobs. Headed is the default on purpose: a visible window."""

    profile_dir: str | None = None
    headless: bool = True
    max_per_board: int = 25
    page_timeout_ms: int = 45_000
    settle_ms: int = 2_500
    scrolls: int = 4
    delay_seconds: float = 2.0
    locations: list[str] = field(default_factory=list)


def detect_block(html: str) -> bool:
    """True when the page is a gate rather than a job listing."""
    if not html:
        return True
    text = BeautifulSoup(html, "html.parser").get_text(" ", strip=True).lower()
    return any(marker in text for marker in BLOCK_MARKERS)


def _age_from_text(text: str, *, today: date | None = None) -> date | None:
    base = today or date.today()
    if not text:
        return None
    if _TODAY.search(text):
        return base
    match = _AGE.search(text)
    if not match:
        return None
    try:
        amount = int(match.group("n"))
    except ValueError:  # a "%" can never reach here, but never trust page text
        return None
    unit = match.group("unit").lower()
    days = {"minute": 0, "hour": 0, "day": 1, "week": 7, "month": 30}[unit] * amount
    return base - timedelta(days=days)


def _text(node: Any) -> str:
    return re.sub(r"\s+", " ", node.get_text(" ", strip=True)).strip() if node is not None else ""


def _arrangement(location: str) -> Literal["onsite", "hybrid", "remote", "unknown"]:
    low = location.lower()
    if "remote" in low:
        return "remote"
    if "hybrid" in low:
        return "hybrid"
    return "onsite" if location else "unknown"


def parse_linkedin_cards(html: str, *, today: date | None = None) -> list[JobPosting]:
    """Extract job cards from a LinkedIn jobs search result page."""
    soup = BeautifulSoup(html or "", "html.parser")
    jobs: dict[str, JobPosting] = {}
    for anchor in soup.find_all("a", href=True):
        match = _LINKEDIN_JOB.search(str(anchor.get("href") or ""))
        if not match:
            continue
        job_id = match.group("id")
        if job_id in jobs:
            continue
        container = anchor
        for _ in range(6):
            container = container.parent
            if container is None or container.name in {"body", "html"}:
                break
            classes = " ".join(container.get("class") or [])
            if "job-card" in classes or "list-item" in classes:
                break
        if container is None:
            continue
        title = _text(anchor) or _text(container.select_one(".job-card-list__title--link"))
        title = re.sub(r"\s*with verification\s*$", "", title, flags=re.I)
        company = _text(container.select_one(".artdeco-entity-lockup__subtitle"))
        if not company:
            company = _text(container.select_one(".job-card-container__primary-description"))
        meta = [t for li in container.select(".job-card-container__metadata-item") if (t := _text(li)) and t != "·"]
        location = next((m for m in meta if not _AGE.search(m) and not _TODAY.search(m)), "")
        posted_text = " ".join(meta) + " " + _text(container.select_one("time"))
        if not title:
            continue
        jobs[job_id] = JobPosting(
            id=f"linkedin:{job_id}",
            source="linkedin",
            source_url=f"https://www.linkedin.com/jobs/view/{job_id}/",
            apply_url=f"https://www.linkedin.com/jobs/view/{job_id}/",
            company=company or "Unknown",
            title=title,
            location=location or "India",
            posted_at=_age_from_text(posted_text, today=today),
            posted_at_unknown=_age_from_text(posted_text, today=today) is None,
            work_arrangement=_arrangement(location),
            requisition_id=job_id,
            raw={"board": "linkedin", "meta": meta},
        )
    return list(jobs.values())


def parse_naukri_cards(html: str, *, today: date | None = None) -> list[JobPosting]:
    """Extract job cards from a Naukri search result page."""
    soup = BeautifulSoup(html or "", "html.parser")
    jobs: dict[str, JobPosting] = {}
    containers = soup.select("div.srp-jobtuple-wrapper, article.jobTuple, div.jobTuple")
    for container in containers:
        anchor = container.select_one("a.title") or container.select_one("a[href*='job-listings']")
        if anchor is None:
            continue
        href = str(anchor.get("href") or "")
        if not href:
            continue
        url = href.split("?")[0]
        job_id = str(container.get("data-job-id") or "")
        if not job_id:
            tail = re.search(r"-(\d{8,})$", url)
            job_id = tail.group(1) if tail else url
        if job_id in jobs:
            continue
        title = _text(anchor)
        if not title:
            continue
        company = _text(container.select_one(".comp-name")) or _text(
            container.select_one(".subTitle")
        )
        # "locWdth"/"expwdth" are Naukri's own (misspelled) class names.
        location = _text(container.select_one(".locWdth")) or _text(  # cspell:disable-line
            container.select_one(".loc-wrap")
        )
        exp = _text(container.select_one(".expwdth")) or _text(
            container.select_one(".exp-wrap")
        )
        salary = _text(container.select_one(".sal-wrap")) or _text(
            container.select_one(".sal")
        )
        posted_text = _text(container.select_one(".job-post-day")) or _text(
            container.select_one(".job-post-day-cont")
        )
        jobs[job_id] = JobPosting(
            id=f"naukri:{job_id}",
            source="naukri",
            source_url=url,
            apply_url=url,
            company=company or "Unknown",
            title=title,
            location=location or "India",
            experience_required=exp or None,
            compensation=salary or None,
            posted_at=_age_from_text(posted_text, today=today),
            posted_at_unknown=_age_from_text(posted_text, today=today) is None,
            work_arrangement=_arrangement(location),
            requisition_id=job_id,
            raw={"board": "naukri", "experience": exp, "salary": salary},
        )
    return list(jobs.values())


PARSERS = {"linkedin": parse_linkedin_cards, "naukri": parse_naukri_cards}

SEARCH_URLS = {
    "linkedin": (
        "https://www.linkedin.com/jobs/search/?keywords={keywords}&location={location}"
        "&f_TPR=r604800&f_E=2%2C3&sortBy=DD"
    ),
    "naukri": "https://www.naukri.com/{kw_slug}-jobs-in-{loc_slug}?k={keywords}&l={location}&experience=0",
}


def _search_url(platform: str, keywords: str, location: str) -> str:
    if platform == "naukri":
        return SEARCH_URLS["naukri"].format(
            keywords=quote_plus(keywords),
            location=quote_plus(location or "india"),
            kw_slug=re.sub(r"[^a-z0-9]+", "-", keywords.lower()).strip("-"),
            loc_slug=re.sub(r"[^a-z0-9]+", "-", (location or "india").lower()).strip("-"),
        )
    return SEARCH_URLS["linkedin"].format(
        keywords=quote_plus(keywords), location=quote_plus(location or "India")
    )


def search(
    platform: str,
    keywords: Iterable[str],
    config: BrowserSearchConfig | None = None,
    *,
    access: ChromeAccess | None = None,
) -> list[JobPosting]:
    """Open one search result page per keyword in a real browser and parse it.

    ``access`` selects the browser: the operator's own Chrome session (so a
    signed-in LinkedIn/Naukri returns real results) or a bundled Chromium
    profile. Raises :class:`BrowserBlocked` when the board presents an authwall
    or challenge; the caller records the block and continues with other boards.
    """
    cfg = config or BrowserSearchConfig()
    parser = PARSERS.get(platform)
    if parser is None:
        raise ValueError(f"no browser parser for platform {platform!r}")
    try:
        from playwright.sync_api import sync_playwright
    except ImportError as exc:  # pragma: no cover - optional extra
        raise BrowserBlocked(platform, "playwright not installed (pip install .[browser])") from exc

    if access is None:
        access = chrome_access(mode="copy" if cfg.profile_dir is None else "bundled")

    found: dict[str, JobPosting] = {}
    locations = cfg.locations or ["India"]
    with sync_playwright() as play:
        context, owns = open_context(play, access, headless=cfg.headless)
        page = context.new_page()
        page.set_default_timeout(cfg.page_timeout_ms)
        try:
            for keyword in keywords:
                for location in locations:
                    url = _search_url(platform, keyword, location)
                    page.goto(url, wait_until="domcontentloaded")
                    page.wait_for_timeout(cfg.settle_ms)
                    for _ in range(max(0, cfg.scrolls)):
                        page.mouse.wheel(0, 2400)
                        page.wait_for_timeout(700)
                    html = page.content()
                    if detect_block(html):
                        raise BrowserBlocked(platform, f"gate on {url}")
                    for job in parser(html):
                        found.setdefault(job.id, job)
                    time.sleep(cfg.delay_seconds)
                    if len(found) >= cfg.max_per_board:
                        break
                if len(found) >= cfg.max_per_board:
                    break
        finally:
            with suppress(Exception):
                page.close()
            close_context(context, owns)
    return list(found.values())[: cfg.max_per_board]
