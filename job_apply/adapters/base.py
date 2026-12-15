"""Job-board adapters.

Each adapter is an independent, read-only discovery client over a *documented
public* job feed. None of them submit applications: public job-board APIs are
discovery-only, and the candidate-facing application flow (or an employer-side
authenticated API) is a different, permissioned surface. See
``references/platform_policies.md``.
"""

from __future__ import annotations

import html
import re
from datetime import UTC, date, datetime, timedelta
from typing import Any

from ..http import HttpClient, html_to_text
from ..models import JobPosting
from ..safety import neutralise_untrusted_text, sanitize_url

INDIA_TOKENS = (
    "india",
    "bengaluru",
    "bangalore",
    "hyderabad",
    "gurugram",
    "gurgaon",
    "noida",
    "new delhi",
    "delhi",
    "pune",
    "mumbai",
    "chennai",
    "kolkata",
    "ahmedabad",
    "jaipur",
    "kochi",
    "trivandrum",
    "chandigarh",
    "indore",
    "remote - india",
    "remote, india",
)


def is_india_location(*candidates: str | None) -> bool:
    blob = " ".join(c for c in candidates if c).lower()
    return any(tok in blob for tok in INDIA_TOKENS)


def parse_date(value: Any) -> date | None:
    if value in (None, "", 0):
        return None
    if isinstance(value, (int, float)):
        try:
            ts = float(value)
            if ts > 1e11:  # milliseconds
                ts /= 1000.0
            return datetime.fromtimestamp(ts, UTC).date()
        except (OverflowError, OSError, ValueError, TypeError):
            return None
    text = str(value).strip()
    if re.fullmatch(r"\d{10,13}", text):
        try:
            return parse_date(int(text))
        except ValueError:
            return None
    for fmt in ("%Y-%m-%dT%H:%M:%S%z", "%Y-%m-%dT%H:%M:%SZ", "%Y-%m-%dT%H:%M:%S.%fZ", "%Y-%m-%d", "%Y/%m/%d"):
        try:
            return datetime.strptime(text.replace("Z", "+0000"), fmt).date()
        except ValueError:
            continue
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00")).date()
    except ValueError:
        return None


def relative_posted_date(text: str, *, today: date | None = None) -> date | None:
    """Parse strings like 'Posted 3 Days Ago' or 'Posted Today'."""

    if not text:
        return None
    today = today or datetime.now(UTC).date()
    lowered = text.lower()
    if "today" in lowered or "just posted" in lowered:
        return today
    if "yesterday" in lowered:
        return today - timedelta(days=1)
    m = re.search(r"(\d+)\s*\+?\s*(day|hour|week|month)", lowered)
    if not m:
        m = re.search(r"(?:posted|updated)?\s*(\d+)\s*(d|h|w|mo)\b", lowered)
        if not m:
            return None
        unit = {"d": "day", "h": "hour", "w": "week", "mo": "month"}[m.group(2)]
        n = int(m.group(1))
    else:
        n, unit = int(m.group(1)), m.group(2)
    if unit.startswith("hour"):
        return today
    if unit.startswith("day"):
        return today - timedelta(days=n)
    if unit.startswith("week"):
        return today - timedelta(weeks=n)
    if unit.startswith("month"):
        return today - timedelta(days=30 * n)
    return None


def guess_work_arrangement(text: str, location: str = "") -> str:
    blob = f"{text[:2000]} {location}".lower()
    if re.search(r"\bremote\b|work from home|wfh|anywhere", blob):
        return "remote"
    if "hybrid" in blob:
        return "hybrid"
    if re.search(r"on[- ]?site|in[- ]office|in person", blob):
        return "onsite"
    return "unknown"


class Adapter:
    platform: str = "generic"
    automated_submission_permitted: bool = False

    def list_jobs(self, client: HttpClient, token: str, *, max_jobs: int = 200) -> list[JobPosting]:
        raise NotImplementedError

    def verify(self, client: HttpClient, job: JobPosting) -> bool:
        """Default verification: re-fetch the board and look for the id."""

        try:
            jobs = self.list_jobs(client, job.raw.get("_board_token", ""), max_jobs=500)
        except Exception:  # noqa: BLE001 - verification must be best-effort
            return False
        return any(j.id == job.id for j in jobs)

    # -- helpers --------------------------------------------------------
    @staticmethod
    def build(
        *,
        platform: str,
        board_token: str,
        external_id: str,
        company: str,
        title: str,
        location: str,
        description_html: str | None,
        description_text: str | None,
        source_url: str,
        apply_url: str,
        posted_at: date | None,
        requisition_id: str | None,
        employment_type: str | None,
        compensation: str | None,
    ) -> JobPosting | None:
        source = sanitize_url(source_url)
        apply = sanitize_url(apply_url)
        if not source or not apply:
            return None
        text = description_text or (html_to_text(description_html) if description_html else "")
        text = neutralise_untrusted_text(html.unescape(text))
        return JobPosting(
            id=f"{platform}:{board_token}:{external_id}",
            source=platform,
            source_url=source,
            apply_url=apply,
            company=company,
            title=html.unescape(title).strip(),
            location=location.strip() or "Not specified",
            description_text=text,
            employment_type=employment_type,
            compensation=compensation,
            posted_at=posted_at,
            posted_at_unknown=posted_at is None,
            work_arrangement=guess_work_arrangement(text, location),  # type: ignore[arg-type]
            requisition_id=requisition_id,
            raw={"_board_token": board_token},
        )


def board_from_url(url: str) -> tuple[str, str] | None:
    """Map a careers URL to (platform, board token) when the host is an ATS."""

    patterns = (
        ("greenhouse", re.compile(r"(?:job-?boards|boards)\.greenhouse\.io/(?:embed/job_board\?for=)?([a-z0-9_-]+)", re.I)),
        ("lever", re.compile(r"jobs\.(?:eu\.)?lever\.co/([a-z0-9_-]+)", re.I)),
        ("ashby", re.compile(r"jobs\.ashbyhq\.com/([a-z0-9_.-]+)", re.I)),
        ("workable", re.compile(r"([a-z0-9-]+)\.workable\.com", re.I)),
        ("smartrecruiters", re.compile(r"(?:careers|jobs)\.smartrecruiters\.com/([a-z0-9_-]+)", re.I)),
        ("workday", re.compile(r"([a-z0-9-]+)\.(wd\d+)\.myworkdayjobs\.com(?:/([a-z0-9_-]+))?", re.I)),
    )
    for platform, pattern in patterns:
        m = pattern.search(url)
        if m:
            return platform, m.group(1)
    return None
