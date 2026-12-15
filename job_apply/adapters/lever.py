"""Lever Postings API (public, read-only).

Docs: https://github.com/lever/postings-api
Applying through Lever requires a company-issued API key: out of scope for a
candidate-side agent.
"""

from __future__ import annotations

import logging

from ..http import HttpClient
from ..models import JobPosting
from .base import Adapter, is_india_location, parse_date

log = logging.getLogger(__name__)

API_US = "https://api.lever.co/v0/postings/{token}?mode=json&limit=100"
API_EU = "https://api.eu.lever.co/v0/postings/{token}?mode=json&limit=100"


class LeverAdapter(Adapter):
    platform = "lever"

    def list_jobs(self, client: HttpClient, token: str, *, max_jobs: int = 200) -> list[JobPosting]:
        payload: list = []
        for api in (API_US, API_EU):
            try:
                data = client.get_json(api.format(token=token))
            except Exception as exc:  # noqa: BLE001 - an empty/regional 404 is not fatal
                log.debug("lever %s unavailable on %s: %s", token, api.split("?")[0], exc)
                continue
            if isinstance(data, list) and data:
                payload = data
                break
        out: list[JobPosting] = []
        for raw in payload[:max_jobs]:
            cats = raw.get("categories") or {}
            location = cats.get("location") or ""
            if not is_india_location(location, raw.get("workplaceType", "")):
                continue
            lists_html = "".join(item.get("content", "") for item in (raw.get("lists") or []))
            job = self.build(
                platform=self.platform,
                board_token=token,
                external_id=str(raw.get("id")),
                company=token.replace("-", " ").title(),
                title=raw.get("text", ""),
                location=location
                + (f" ({raw.get('workplaceType')})" if raw.get("workplaceType") else ""),
                description_html=raw.get("description", "") + lists_html,
                description_text=raw.get("descriptionPlain"),
                source_url=raw.get("hostedUrl", ""),
                apply_url=raw.get("applyUrl") or raw.get("hostedUrl", ""),
                posted_at=parse_date(raw.get("createdAt")) or parse_date(raw.get("updatedAt")),
                requisition_id=raw.get("id"),
                employment_type=cats.get("commitment"),
                compensation=None,
            )
            if job:
                out.append(job)
        return out
