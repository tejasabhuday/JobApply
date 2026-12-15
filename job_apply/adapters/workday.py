"""Workday CXS adapter.

Workday exposes a per-tenant JSON endpoint that many career sites use:

    POST https://{tenant}.{wd}.myworkdayjobs.com/wday/cxs/{tenant}/{site}/jobs
    {"appliedFacets": {}, "limit": 20, "offset": 0, "searchText": ""}

It is *not* documented as a public API and some tenants front it with a bot
defence layer. When a tenant blocks us the adapter returns an empty list and the
capability registry records ``manual_only``: we never try to defeat protection.
"""

from __future__ import annotations

import logging
import re

import httpx

from ..http import HttpClient, html_to_text
from ..models import JobPosting
from .base import Adapter, is_india_location, relative_posted_date

log = logging.getLogger(__name__)
_URL_RE = re.compile(r"^https://(?P<tenant>[a-z0-9-]+)\.(?P<wd>wd\d+)\.myworkdayjobs\.com/(?P<site>[A-Za-z0-9_-]+)")


class WorkdayAdapter(Adapter):
    platform = "workday"

    def list_jobs(self, client: HttpClient, token: str, *, max_jobs: int = 200) -> list[JobPosting]:
        """``token`` is ``tenant.wdN/site`` (see config/discovery.yaml)."""

        m = re.fullmatch(r"(?P<tenant>[a-z0-9-]+)\.(?P<wd>wd\d+)/(?P<site>[A-Za-z0-9_-]+)", token)
        if not m:
            return []
        tenant, wd, site = m["tenant"], m["wd"], m["site"]
        base = f"https://{tenant}.{wd}.myworkdayjobs.com"
        url = f"{base}/wday/cxs/{tenant}/{site}/jobs"
        out: list[JobPosting] = []
        offset = 0
        page = 20
        while len(out) < max_jobs and offset < 200:
            payload = {"appliedFacets": {}, "limit": page, "offset": offset, "searchText": "India"}
            try:
                data = client.post_json(
                    url,
                    payload,
                    headers={"Accept": "application/json", "Content-Type": "application/json", "X-Calypso-CSRF": "1"},
                )
            except (httpx.HTTPStatusError, ValueError) as exc:
                log.debug("workday %s blocked or unsupported: %s", token, exc)
                return out
            postings = data.get("jobPostings") or []
            if not postings:
                break
            for raw in postings:
                location = raw.get("locationsText") or ""
                if not is_india_location(location):
                    continue
                path = raw.get("externalPath") or ""
                if not path:
                    continue
                detail_url = f"{base}/wday/cxs/{tenant}/{site}{path}"
                description = ""
                try:
                    detail = client.get_json(detail_url)
                    info = detail.get("jobPostingInfo") or {}
                    description = html_to_text(info.get("jobDescription", ""))
                    location = info.get("location") or location
                except Exception as exc:  # noqa: BLE001 - description optional; keep listing metadata
                    log.debug("workday detail failed: %s", exc)
                page_url = f"{base}/en-US/{site}{path}"
                job = self.build(
                    platform=self.platform,
                    board_token=token,
                    external_id=str(raw.get("bulletFields", [path])[0] if raw.get("bulletFields") else path),
                    company=tenant.replace("-", " ").title(),
                    title=raw.get("title", ""),
                    location=location,
                    description_html=None,
                    description_text=description,
                    source_url=page_url,
                    apply_url=page_url,
                    posted_at=relative_posted_date(raw.get("postedOn", "")),
                    requisition_id=raw.get("bulletFields", [None])[0] if raw.get("bulletFields") else None,
                    employment_type=None,
                    compensation=None,
                )
                if job:
                    out.append(job)
            offset += page
            if len(postings) < page:
                break
        return out
