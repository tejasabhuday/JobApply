"""Authorised web-search provider for dynamic company/job discovery.

The agent runtime (Pi) already has web search, and the skill instructions tell
it to use that for the queries it runs on the operator's behalf. This module is
the *scripted* path for unattended runs: it supports the common official search
APIs, keyed from the environment. No key → provider ``none`` → the pipeline
falls back to public job feeds + HN discovery, and says so in the report.
"""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass
from typing import Any

from ..http import HttpClient
from ..safety import sanitize_url

log = logging.getLogger(__name__)


@dataclass
class SearchHit:
    title: str
    url: str
    snippet: str = ""


class SearchProvider:
    name = "none"

    def search(self, client: HttpClient, query: str, *, limit: int = 10) -> list[SearchHit]:
        raise NotImplementedError


class NullProvider(SearchProvider):
    name = "none"

    def search(self, client: HttpClient, query: str, *, limit: int = 10) -> list[SearchHit]:
        return []


class SerperProvider(SearchProvider):
    name = "serper"
    URL = "https://google.serper.dev/search"

    def __init__(self, api_key: str) -> None:
        self.api_key = api_key

    def search(self, client: HttpClient, query: str, *, limit: int = 10) -> list[SearchHit]:
        data = client.post_json(
            self.URL,
            {"q": query, "num": min(limit, 20), "gl": "in", "hl": "en"},
            headers={"X-API-KEY": self.api_key, "Content-Type": "application/json"},
        )
        hits = []
        for item in data.get("organic", [])[:limit]:
            url = sanitize_url(item.get("link", ""))
            if url:
                hits.append(SearchHit(item.get("title", ""), url, item.get("snippet", "")))
        return hits


class TavilyProvider(SearchProvider):
    name = "tavily"
    URL = "https://api.tavily.com/search"

    def __init__(self, api_key: str) -> None:
        self.api_key = api_key

    def search(self, client: HttpClient, query: str, *, limit: int = 10) -> list[SearchHit]:
        data = client.post_json(
            self.URL,
            {"api_key": self.api_key, "query": query, "max_results": min(limit, 20), "search_depth": "basic"},
        )
        hits = []
        for item in data.get("results", [])[:limit]:
            url = sanitize_url(item.get("url", ""))
            if url:
                hits.append(SearchHit(item.get("title", ""), url, item.get("content", "")[:400]))
        return hits


class BraveProvider(SearchProvider):
    name = "brave"
    URL = "https://api.search.brave.com/res/v1/web/search"

    def __init__(self, api_key: str) -> None:
        self.api_key = api_key

    def search(self, client: HttpClient, query: str, *, limit: int = 10) -> list[SearchHit]:
        data = client.get_json(
            self.URL,
            params={"q": query, "count": min(limit, 20), "country": "in"},
            headers={"X-Subscription-Token": self.api_key, "Accept": "application/json"},
        )
        hits = []
        for item in (data.get("web") or {}).get("results", [])[:limit]:
            url = sanitize_url(item.get("url", ""))
            if url:
                hits.append(SearchHit(item.get("title", ""), url, item.get("description", "")))
        return hits


class GoogleCseProvider(SearchProvider):
    name = "google_cse"
    URL = "https://www.googleapis.com/customsearch/v1"

    def __init__(self, api_key: str, cx: str | None) -> None:
        self.api_key = api_key
        self.cx = cx or os.environ.get("JOB_APPLY_GOOGLE_CSE_CX", "")

    def search(self, client: HttpClient, query: str, *, limit: int = 10) -> list[SearchHit]:
        if not self.cx:
            return []
        data = client.get_json(
            self.URL,
            params={"key": self.api_key, "cx": self.cx, "q": query, "num": min(limit, 10), "gl": "in"},
        )
        hits = []
        for item in data.get("items", [])[:limit]:
            url = sanitize_url(item.get("link", ""))
            if url:
                hits.append(SearchHit(item.get("title", ""), url, item.get("snippet", "")))
        return hits


def build_provider(name: str | None, api_key: str | None) -> SearchProvider:
    provider = (name or "none").lower()
    if provider == "none" or not api_key:
        return NullProvider()
    if provider == "serper":
        return SerperProvider(api_key)
    if provider == "tavily":
        return TavilyProvider(api_key)
    if provider == "brave":
        return BraveProvider(api_key)
    if provider in {"google", "google_cse"}:
        return GoogleCseProvider(api_key, os.environ.get("JOB_APPLY_GOOGLE_CSE_CX"))
    log.warning("unknown search provider %r — falling back to none", name)
    return NullProvider()


def harvest_ats_urls(hits: list[SearchHit]) -> list[str]:
    from ..adapters.base import board_from_url

    urls = []
    for hit in hits:
        if board_from_url(hit.url):
            urls.append(hit.url)
    return urls


def search_queries(preferences: dict[str, Any], *, extra_terms: list[str] | None = None) -> list[str]:
    """Generate the documented query set, expanded with discovered technologies."""

    titles = preferences.get("role_titles") or ["AI Engineer", "Software Development Engineer", "Software Engineer"]
    locations = preferences.get("locations") or ["Bengaluru", "India"]
    city = locations[0] if locations else "India"
    queries = [f'"{title}" India hiring 2026' for title in titles[:3]] + [
        "AI Engineer India early career site:job-boards.greenhouse.io",
        "AI Engineer India site:jobs.lever.co",
        "Software Engineer Bengaluru site:jobs.ashbyhq.com",
        "Software Development Engineer I India 0-3 years",
        "Java Spring Boot Software Engineer India",
        f"Backend Engineer Python microservices {city}",
        "Voice AI Engineer LiveKit India hiring",
        "Applied AI Engineer DSPy Python India",
        "LLM Engineer India startup careers",
        "Real-time systems software engineer India",
        "Software Engineer Kubernetes AI infrastructure India",
    ]
    for term in extra_terms or []:
        queries.append(f"{term} engineer India careers")
    return queries
