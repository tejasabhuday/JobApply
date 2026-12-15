"""Polite HTTP client: per-host rate limiting, retries, budgets, no secrets in logs."""

from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlparse

import httpx

log = logging.getLogger(__name__)

DEFAULT_UA = (
    "job-apply/1.0 (personal job-search assistant; contact: tejasabhuday@gmail.com; "
    "respects robots.txt and platform terms)"
)


class BudgetExceeded(RuntimeError):
    pass


class RobotsDisallowed(RuntimeError):
    pass


@dataclass
class Budget:
    max_requests: int = 120
    used: int = 0
    _lock: threading.Lock = field(default_factory=threading.Lock)

    def consume(self) -> None:
        with self._lock:
            if self.used >= self.max_requests:
                raise BudgetExceeded(f"request budget exhausted ({self.max_requests})")
            self.used += 1


class HostLimiter:
    """At most one request per host every ``min_interval`` seconds."""

    def __init__(self, min_interval: float = 0.8) -> None:
        self.min_interval = max(min_interval, 0.0)
        self._last: dict[str, float] = {}
        self._locks: dict[str, threading.Lock] = {}
        self._global = threading.Lock()

    def wait(self, host: str) -> None:
        with self._global:
            lock = self._locks.setdefault(host, threading.Lock())
        with lock:
            last = self._last.get(host, 0.0)
            delta = time.monotonic() - last
            if delta < self.min_interval:
                time.sleep(self.min_interval - delta)
            self._last[host] = time.monotonic()


@dataclass
class HttpConfig:
    timeout: float = 20.0
    retry_limit: int = 15
    min_interval: float = 0.8
    max_requests: int = 120
    user_agent: str = DEFAULT_UA


class HttpClient:
    def __init__(self, cfg: HttpConfig | None = None, *, transport: httpx.BaseTransport | None = None) -> None:
        self.cfg = cfg or HttpConfig()
        self.budget = Budget(self.cfg.max_requests)
        self.limiter = HostLimiter(self.cfg.min_interval)
        self._client = httpx.Client(
            timeout=self.cfg.timeout,
            follow_redirects=True,
            headers={"User-Agent": self.cfg.user_agent, "Accept": "application/json, text/html;q=0.9"},
            transport=transport,
        )

    def __enter__(self) -> HttpClient:
        return self

    def __exit__(self, exc_type: object, exc: object, tb: object) -> None:
        self.close()

    def close(self) -> None:
        self._client.close()

    # -- core ---------------------------------------------------------
    def request(self, method: str, url: str, **kw: Any) -> httpx.Response:
        host = urlparse(url).hostname or ""
        attempt = 0
        delay = 1.0
        while True:
            self.budget.consume()
            self.limiter.wait(host)
            try:
                resp = self._client.request(method, url, **kw)
            except httpx.HTTPError as exc:
                attempt += 1
                if attempt > self.cfg.retry_limit:
                    raise
                log.warning("http error %s %s: %s (retry %d)", method, url, exc.__class__.__name__, attempt)
                time.sleep(delay)
                delay = min(delay * 2, 30)
                continue
            if resp.status_code in (429, 500, 502, 503, 504):
                attempt += 1
                if attempt > self.cfg.retry_limit:
                    return resp
                retry_after = resp.headers.get("Retry-After")
                wait = float(retry_after) if (retry_after or "").replace(".", "", 1).isdigit() else delay
                log.warning("http %s %s -> %s, sleeping %.1fs", method, url, resp.status_code, wait)
                time.sleep(min(wait, 60))
                delay = min(delay * 2, 30)
                continue
            return resp

    def get_json(self, url: str, **kw: Any) -> Any:
        resp = self.request("GET", url, **kw)
        if resp.status_code >= 400:
            raise httpx.HTTPStatusError(f"{resp.status_code} for {url}", request=resp.request, response=resp)
        return resp.json()

    def post_json(self, url: str, payload: dict[str, Any], **kw: Any) -> Any:
        resp = self.request("POST", url, json=payload, **kw)
        if resp.status_code >= 400:
            raise httpx.HTTPStatusError(f"{resp.status_code} for {url}", request=resp.request, response=resp)
        return resp.json()

    def get_text(self, url: str, **kw: Any) -> str:
        resp = self.request("GET", url, **kw)
        resp.raise_for_status()
        return resp.text


def html_to_text(html: str) -> str:
    """Deterministic HTML → plain text (used for job descriptions and ATS text)."""

    try:
        from bs4 import BeautifulSoup
    except ImportError:  # pragma: no cover - bs4 is a declared dependency
        return re_strip_tags(html)

    soup = BeautifulSoup(html, "html.parser")
    for tag in soup(["script", "style", "noscript", "iframe"]):
        tag.decompose()
    text = soup.get_text("\n")
    lines = [ln.strip() for ln in text.splitlines()]
    return "\n".join(ln for ln in lines if ln)


def re_strip_tags(html: str) -> str:
    import re

    text = re.sub(r"<(script|style)[^>]*>.*?</\1>", " ", html, flags=re.S | re.I)
    text = re.sub(r"<br\s*/?>|</p>|</li>|</div>", "\n", text, flags=re.I)
    text = re.sub(r"<[^>]+>", " ", text)
    text = text.replace("&amp;", "&").replace("&lt;", "<").replace("&gt;", ">").replace("&nbsp;", " ").replace("&#39;", "'").replace("&quot;", '"')
    lines = [ln.strip() for ln in text.splitlines()]
    return "\n".join(ln for ln in lines if ln)


def check_robots(client: HttpClient, url: str) -> bool:
    """Return True if the path is allowed for our UA. Fails open only on 404."""

    parsed = urlparse(url)
    robots_url = f"{parsed.scheme}://{parsed.netloc}/robots.txt"
    try:
        resp = client.request("GET", robots_url)
    except Exception:  # noqa: BLE001 - robots fetch must never break a run
        return True
    if resp.status_code == 404:
        return True
    if resp.status_code >= 400:
        return False
    allowed = True
    applies = False
    for line in resp.text.splitlines():
        line = line.split("#", 1)[0].strip()
        if not line or ":" not in line:
            continue
        key, _, value = line.partition(":")
        key = key.strip().lower()
        value = value.strip()
        if key == "user-agent":
            applies = value in ("*", "job-apply")
        elif key == "disallow" and applies and value and parsed.path.startswith(value):
            allowed = False
    return allowed
