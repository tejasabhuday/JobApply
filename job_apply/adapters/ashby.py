"""Ashby public Job Postings API.

Docs: https://developers.ashbyhq.com/docs/public-job-posting-api
Public, unauthenticated, no pagination. Authenticated endpoints
(``jobPosting.list``) and employer-side submission are out of scope.
"""

from __future__ import annotations

from ..http import HttpClient
from ..models import JobPosting
from .base import Adapter, is_india_location, parse_date

API = "https://api.ashbyhq.com/posting-api/job-board/{token}?includeCompensation=true"


class AshbyAdapter(Adapter):
    platform = "ashby"

    def list_jobs(self, client: HttpClient, token: str, *, max_jobs: int = 200) -> list[JobPosting]:
        data = client.get_json(API.format(token=token))
        out: list[JobPosting] = []
        for raw in (data.get("jobs") or [])[:max_jobs]:
            secondary = ", ".join(
                loc.get("location", "") for loc in (raw.get("secondaryLocations") or []) if loc.get("location")
            )
            location = raw.get("location") or secondary
            if not is_india_location(location, secondary):
                continue
            comp = raw.get("compensation") or {}
            summary = comp.get("compensationTierSummary") or comp.get("scrapeableCompensationSalarySummary")
            job = self.build(
                platform=self.platform,
                board_token=token,
                external_id=str(raw.get("id")),
                company=(raw.get("organizationName") or token.replace("-", " ").title()),
                title=raw.get("title", ""),
                location=location,
                description_html=raw.get("descriptionHtml", ""),
                description_text=raw.get("descriptionPlain"),
                source_url=raw.get("jobUrl", ""),
                apply_url=raw.get("applyUrl") or raw.get("jobUrl", ""),
                posted_at=parse_date(raw.get("publishedAt")) or parse_date(raw.get("updatedAt")),
                requisition_id=None,
                employment_type=raw.get("employmentType"),
                compensation=summary,
            )
            if job:
                out.append(job)
        return out
