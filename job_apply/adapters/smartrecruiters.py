"""SmartRecruiters public postings API (read-only)."""

from __future__ import annotations

import logging

from ..http import HttpClient, html_to_text
from ..models import JobPosting
from .base import Adapter, is_india_location, parse_date

log = logging.getLogger(__name__)
API = "https://api.smartrecruiters.com/v1/companies/{token}/postings?limit=100"


class SmartRecruitersAdapter(Adapter):
    platform = "smartrecruiters"

    def list_jobs(self, client: HttpClient, token: str, *, max_jobs: int = 200) -> list[JobPosting]:
        data = client.get_json(API.format(token=token))
        out: list[JobPosting] = []
        for raw in (data.get("content") or [])[:max_jobs]:
            loc = raw.get("location") or {}
            location = ", ".join(
                part for part in [loc.get("city"), loc.get("region"), loc.get("country")] if part
            )
            if not is_india_location(location) and loc.get("country", "").lower() != "in":
                continue
            description = ""
            try:
                detail = client.get_json(f"https://api.smartrecruiters.com/v1/companies/{token}/postings/{raw['id']}")
                sections = (detail.get("jobAd") or {}).get("sections") or {}
                description = "\n".join(
                    html_to_text(sec.get("text", "")) for sec in sections.values() if isinstance(sec, dict)
                )
            except Exception as exc:  # noqa: BLE001 - description is required, job skipped if missing
                log.debug("smartrecruiters detail failed for %s: %s", raw.get("id"), exc)
                continue
            job = self.build(
                platform=self.platform,
                board_token=token,
                external_id=str(raw.get("id")),
                company=(raw.get("company") or {}).get("name") or token.title(),
                title=raw.get("name", ""),
                location=location,
                description_html=None,
                description_text=description,
                source_url=raw.get("ref", ""),
                apply_url=raw.get("ref", ""),
                posted_at=parse_date(raw.get("releasedDate")),
                requisition_id=raw.get("id"),
                employment_type=(raw.get("typeOfEmployment") or {}).get("label"),
                compensation=None,
            )
            if job:
                out.append(job)
        return out
