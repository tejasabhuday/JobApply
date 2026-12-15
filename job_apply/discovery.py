"""Job discovery: multi-source, dynamic, deduplicated.

Sources, in priority order:
  1. Documented public ATS feeds (Greenhouse/Lever/Ashby/SmartRecruiters) for
     boards harvested from search results and HN hiring threads.
  2. JSON-LD on official company careers pages (robots.txt permitting).
  3. Whatever the operator's configured search provider contributes.

No static "only these companies" list decides the run: the seed in
``config/discovery.yaml`` is a bootstrap, and every run expands it from search
results / HN. Jobs are only kept when the posting location resolves to India.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from collections.abc import Iterable

from .adapters import ADAPTERS, discover_from_hn, is_india_location
from .adapters.base import Adapter
from .adapters.search import SearchProvider, harvest_ats_urls, search_queries
from .config import Settings
from .db import Database
from .http import BudgetExceeded, HttpClient, HttpConfig
from .models import JobPosting, jaccard_descriptions
from .safety import scan_untrusted_text

log = logging.getLogger(__name__)

ROLE_HINT = (
    "engineer",
    "developer",
    "scientist",
    "sde",
    "software",
    "machine learning",
    "ml ",
    "ai ",
    "backend",
    "full stack",
    "fullstack",
    "platform",
    "data",
    "research",
)
SENIOR_BLOCK = ("principal", "director", "head of", "vp ", "vice president", "distinguished", "staff engineer")
EARLY_CAREER_BLOCK = ("intern", "internship", "trainee", "apprentice")
NON_ENGINEERING_BLOCK = (
    "sales",
    "account manager",
    "recruiter",
    "talent acquisition",
    "marketing manager",
    "finance",
    "legal counsel",
    "customer success manager",
    "support engineer ii",
    "product designer",
    "ux designer",
    "solutions architect",
    "specialist",
    "service desk",
    "technical support",
    "governance",
    "engineering manager",
    "manager,",
    "data entry",
)


@dataclass
class DiscoveryResult:
    jobs: list[JobPosting] = field(default_factory=list)
    boards: dict[str, list[str]] = field(default_factory=dict)
    stats: dict[str, int] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)
    search_provider: str = "none"
    queries: list[str] = field(default_factory=list)


def _is_relevant_title(title: str, preferences_titles: Iterable[str]) -> bool:
    lowered = title.lower()
    if any(block in lowered for block in SENIOR_BLOCK):
        return False
    if any(block in lowered for block in EARLY_CAREER_BLOCK):
        return False
    if any(block in lowered for block in NON_ENGINEERING_BLOCK):
        return False
    if any(hint in lowered for hint in ROLE_HINT):
        return True
    return any(t.lower().split()[0] in lowered for t in preferences_titles if t)


def _fresh(job: JobPosting, *, max_age_days: int, today: date | None = None) -> bool:
    if job.posted_at is None:
        return True  # unknown date: keep, but record posted_at_unknown
    today = today or datetime.now(UTC).date()
    return (today - job.posted_at).days <= max_age_days


def dedupe(jobs: list[JobPosting], *, description_threshold: float = 0.85) -> tuple[list[JobPosting], list[JobPosting]]:
    """Cross-source dedupe: same board id, same fingerprint, or near-identical JD."""

    kept: list[JobPosting] = []
    dropped: list[JobPosting] = []
    seen_fingerprints: dict[str, JobPosting] = {}
    for job in jobs:
        if job.id in {k.id for k in kept}:
            dropped.append(job)
            continue
        existing = seen_fingerprints.get(job.fingerprint)
        if existing is not None:
            dropped.append(job)
            continue
        similar = next(
            (
                k
                for k in kept
                if k.company.lower() == job.company.lower()
                and jaccard_descriptions(k.description_text, job.description_text) >= description_threshold
            ),
            None,
        )
        if similar is not None:
            dropped.append(job)
            continue
        seen_fingerprints[job.fingerprint] = job
        kept.append(job)
    return kept, dropped


def _boards_from_urls(urls: Iterable[str]) -> dict[str, set[str]]:
    from .adapters.base import board_from_url

    boards: dict[str, set[str]] = {}
    for url in urls:
        mapped = board_from_url(url)
        if not mapped:
            continue
        platform, token = mapped
        boards.setdefault(platform, set()).add(token)
    return boards


def discover(
    settings: Settings,
    *,
    db: Database | None = None,
    client: HttpClient | None = None,
    provider: SearchProvider | None = None,
    extra_boards: dict[str, list[str]] | None = None,
    extra_urls: list[str] | None = None,
    dry_run: bool = False,
) -> DiscoveryResult:
    prefs = settings.preferences
    http_cfg = HttpConfig(
        timeout=prefs.request_timeout_seconds,
        retry_limit=prefs.retry_limit,
        min_interval=prefs.per_host_min_interval_seconds,
        max_requests=prefs.max_search_requests,
    )
    result = DiscoveryResult()
    own_client = client is None
    client = client or HttpClient(http_cfg)
    provider = provider or _provider_from_settings(settings)
    result.search_provider = provider.name

    boards: dict[str, set[str]] = {platform: set() for platform in ADAPTERS}
    for token in settings.discovery.board_seeds:
        if ":" in token:
            platform, _, value = token.partition(":")
            boards.setdefault(platform, set()).add(value)
    for platform, tokens in (extra_boards or {}).items():
        boards.setdefault(platform, set()).update(tokens)

    try:
        queries = search_queries(prefs.model_dump())
        result.queries = queries
        harvested_urls: list[str] = list(extra_urls or [])
        if provider.name != "none":
            for query in queries[: min(len(queries), 12)]:
                try:
                    hits = provider.search(client, query, limit=10)
                except (BudgetExceeded, Exception) as exc:  # noqa: BLE001 - a failed query must not end the run
                    result.warnings.append(f"search failed for {query!r}: {exc.__class__.__name__}")
                    continue
                harvested_urls.extend(harvest_ats_urls(hits))
        if settings.discovery.hn_hiring_enabled:
            hn = discover_from_hn(client, ["Ask HN: Who is hiring? India", "Who is hiring India engineer"])
            harvested_urls.extend(hn["urls"])
        for platform, tokens in _boards_from_urls(harvested_urls).items():
            boards.setdefault(platform, set()).update(tokens)
        for url in harvested_urls:
            if settings.discovery.generic_careers_enabled and url.startswith("https://"):
                boards.setdefault("generic", set()).add(url)
    except BudgetExceeded as exc:
        result.warnings.append(str(exc))

    collected: list[JobPosting] = []
    stats = {"boards_attempted": 0, "boards_ok": 0, "raw_jobs": 0}
    for platform, tokens in boards.items():
        adapter: Adapter = ADAPTERS.get(platform)  # type: ignore[assignment]
        if adapter is None:
            result.warnings.append(f"no adapter for platform {platform!r}")
            continue
        for token in sorted(tokens):
            if platform == "generic" and not settings.discovery.generic_careers_enabled:
                continue
            stats["boards_attempted"] += 1
            try:
                found = adapter.list_jobs(client, token, max_jobs=settings.discovery.max_jobs_per_board)
            except BudgetExceeded as exc:
                result.warnings.append(str(exc))
                break
            except Exception as exc:  # noqa: BLE001 - one bad board must not kill discovery
                result.warnings.append(f"{platform}:{token} failed: {exc.__class__.__name__}")
                log.debug("board failure %s:%s", platform, token, exc_info=exc)
                continue
            stats["boards_ok"] += 1
            stats["raw_jobs"] += len(found)
            result.boards.setdefault(platform, []).extend(t for t in [token] if found)
            collected.extend(found)

    relevant = [
        j
        for j in collected
        if is_india_location(j.location) and _is_relevant_title(j.title, prefs.role_titles)
    ]
    fresh = [j for j in relevant if _fresh(j, max_age_days=prefs.maximum_posting_age_days)]
    kept, dropped = dedupe(fresh)
    stats.update(
        {
            "india_relevant": len(relevant),
            "within_age_window": len(fresh),
            "duplicates": len(dropped),
            "kept": len(kept),
        }
    )
    if own_client:
        client.close()
    result.jobs = kept
    result.stats = stats

    for job in kept:
        flags = scan_untrusted_text(job.description_text)
        if flags:
            job.raw["_untrusted_flags"] = flags
    if db is not None and not dry_run:
        existing = db.existing_fingerprints()
        for job in kept:
            if job.fingerprint in existing and existing[job.fingerprint] != job.id:
                job.raw["_duplicate_of"] = existing[job.fingerprint]
            db.upsert_job(job)
    return result


def _provider_from_settings(settings: Settings) -> SearchProvider:
    from .adapters.search import build_provider

    return build_provider(settings.search_provider, settings.search_api_key)


def verify_jobs(
    jobs: list[JobPosting], *, client: HttpClient | None = None, db: Database | None = None, max_checks: int = 60
) -> dict[str, int]:
    """Re-fetch each posting's source to confirm it is still open."""

    own = client is None
    client = client or HttpClient()
    stats = {"checked": 0, "active": 0, "closed": 0, "unverifiable": 0}
    for job in jobs[:max_checks]:
        adapter = ADAPTERS.get(job.source)
        stats["checked"] += 1
        if adapter is None or job.source == "generic":
            stats["unverifiable"] += 1
            job.verified_at = datetime.now(UTC).isoformat()
            if db:
                db.mark_job_verified(job.id, True)
            continue
        try:
            alive = adapter.verify(client, job)
        except Exception:  # noqa: BLE001 - unverifiable is not "closed"
            stats["unverifiable"] += 1
            continue
        job.active = bool(alive)
        job.verified_at = datetime.now(UTC).isoformat()
        stats["active" if alive else "closed"] += 1
        if db:
            db.mark_job_verified(job.id, alive)
    if own:
        client.close()
    return stats


def is_stale(posted_at: date | None, *, days: int) -> bool:
    if posted_at is None:
        return False
    return (datetime.now(UTC).date() - posted_at) > timedelta(days=days)
