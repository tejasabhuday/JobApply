"""Greenhouse public Job Board API.

Docs: https://docs.greenhouse.io/job-board.html
Only the *application submission* endpoint requires Basic Auth (an employer-side
job board API key), which we do not and must not use. Listing is public.
"""

from __future__ import annotations

from datetime import UTC, datetime

from ..http import HttpClient
from ..models import JobPosting
from .base import Adapter, is_india_location, parse_date

API = "https://boards-api.greenhouse.io/v1/boards/{token}/jobs?content=true"


class GreenhouseAdapter(Adapter):
    platform = "greenhouse"

    def list_jobs(self, client: HttpClient, token: str, *, max_jobs: int = 200) -> list[JobPosting]:
        data = client.get_json(API.format(token=token))
        out: list[JobPosting] = []
        for raw in data.get("jobs", [])[:max_jobs]:
            location = ", ".join(
                part
                for part in [
                    (raw.get("location") or {}).get("name"),
                    ", ".join(o.get("name", "") for o in (raw.get("offices") or [])),
                ]
                if part
            )
            if not is_india_location(location):
                continue
            job = self.build(
                platform=self.platform,
                board_token=token,
                external_id=str(raw["id"]),
                company=(raw.get("company_name") or token.replace("-", " ").title()),
                title=raw.get("title", ""),
                location=location,
                description_html=raw.get("content", ""),
                description_text=None,
                source_url=raw.get("absolute_url", ""),
                apply_url=raw.get("absolute_url", ""),
                posted_at=parse_date(raw.get("updated_at")) or parse_date(raw.get("first_published")),
                requisition_id=raw.get("requisition_id") or raw.get("internal_job_id"),
                employment_type=None,
                compensation=None,
            )
            if job:
                out.append(job)
        return out

    def verify(self, client: HttpClient, job: JobPosting) -> bool:
        token = job.raw.get("_board_token", "")
        try:
            data = client.get_json(f"https://boards-api.greenhouse.io/v1/boards/{token}/jobs/{job.id.split(':')[-1]}")
        except Exception:  # noqa: BLE001
            return False
        return bool(data.get("id")) and not data.get("closed_at")

    @staticmethod
    def board_updated_at(payload: dict) -> datetime:
        return datetime.now(UTC)
