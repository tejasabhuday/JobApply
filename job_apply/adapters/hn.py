"""Hacker News "Who is hiring" discovery via the public Algolia API.

No key, no scraping, documented: https://hn.algolia.com/api
Used purely to *discover company names and careers URLs* that mention India; the
comments themselves are never copied into a résumé.
"""

from __future__ import annotations

import logging
import re
from typing import Any

from ..http import HttpClient
from ..safety import sanitize_url

log = logging.getLogger(__name__)
SEARCH = "https://hn.algolia.com/api/v1/search?query={q}&tags=comment&hitsPerPage=100"
INDIA = re.compile(r"\b(india|bengaluru|bangalore|hyderabad|gurgaon|gurugram|noida|pune|mumbai|chennai|delhi)\b", re.I)
ATS_URL = re.compile(
    r"https?://(?:job-?boards|boards)\.greenhouse\.io/[a-z0-9_-]+|https?://jobs\.(?:eu\.)?lever\.co/[a-z0-9_-]+|https?://jobs\.ashbyhq\.com/[a-z0-9_.-]+",
    re.I,
)


def discover_from_hn(client: HttpClient, queries: list[str], *, max_results: int = 60) -> dict[str, Any]:
    """Return ``{"urls": [...], "companies": [...]}`` harvested from HN comments."""

    urls: set[str] = set()
    companies: set[str] = set()
    for query in queries:
        try:
            data = client.get_json(SEARCH.format(q=query))
        except Exception as exc:  # noqa: BLE001 - discovery is best effort
            log.warning("HN discovery failed for %r: %s", query, exc)
            continue
        for hit in data.get("hits", [])[:max_results]:
            text = hit.get("comment_text") or ""
            if not INDIA.search(text):
                continue
            for match in ATS_URL.finditer(text):
                url = sanitize_url(match.group(0))
                if url:
                    urls.add(url)
            title = re.sub(r"<[^>]+>", " ", text)[:80].strip()
            if title:
                companies.add(title.split("|")[0].strip(" .-"))
    return {"urls": sorted(urls), "companies": sorted(companies)}
