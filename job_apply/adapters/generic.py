"""Generic careers-page adapter: JSON-LD ``JobPosting`` extraction.

Many companies do not use a supported ATS API. Their career pages still publish
schema.org ``JobPosting`` structured data, which is a stable, public, machine
readable contract. We only fetch pages that ``robots.txt`` allows.
"""

from __future__ import annotations

import json
import logging
import re
from typing import Any

from ..http import HttpClient, check_robots
from ..models import JobPosting
from .base import Adapter, is_india_location, parse_date

log = logging.getLogger(__name__)
_LINK_RE = re.compile(r'href=["\']([^"\']*/(?:job|career|position|opening)[^"\']*)["\']', re.I)


def extract_json_ld(html: str) -> list[dict[str, Any]]:
    blocks = re.findall(
        r'<script[^>]+type=["\']application/ld\+json["\'][^>]*>(.*?)</script>', html, flags=re.S | re.I
    )
    out: list[dict[str, Any]] = []
    for block in blocks:
        block = block.strip()
        try:
            data = json.loads(block)
        except json.JSONDecodeError:
            continue
        items = data if isinstance(data, list) else [data]
        for item in items:
            if isinstance(item, dict) and item.get("@graph"):
                items.extend(item["@graph"])
            if not isinstance(item, dict):
                continue
            if item.get("@type") in ("JobPosting", ["JobPosting"]) or (
                isinstance(item.get("@type"), list) and "JobPosting" in item["@type"]
            ):
                out.append(item)
    return out


class GenericCareersAdapter(Adapter):
    platform = "generic"

    def list_jobs(self, client: HttpClient, token: str, *, max_jobs: int = 50) -> list[JobPosting]:
        """``token`` is a full careers URL (https://...)."""

        if not token.startswith("https://"):
            return []
        if not check_robots(client, token):
            log.info("robots.txt disallows %s — skipping", token)
            return []
        page = client.get_text(token)
        company = re.sub(r"^https?://(www\.)?", "", token).split("/")[0].split(".")[0].title()
        out: list[JobPosting] = []
        for item in extract_json_ld(page)[:max_jobs]:
            loc = item.get("jobLocation") or []
            if isinstance(loc, dict):
                loc = [loc]
            places = []
            for entry in loc:
                address = (entry or {}).get("address") or {}
                places.append(
                    ", ".join(
                        str(address.get(k))
                        for k in ("addressLocality", "addressRegion", "addressCountry")
                        if address.get(k)
                    )
                )
            location = " | ".join(p for p in places if p) or "Not specified"
            if not is_india_location(location, item.get("title", "")):
                continue
            url = item.get("url") or token
            job = self.build(
                platform=self.platform,
                board_token=token,
                external_id=str(item.get("identifier", {}).get("value") or abs(hash(url)) % 10**10),
                company=item.get("hiringOrganization", {}).get("name") or company,
                title=item.get("title", ""),
                location=location,
                description_html=item.get("description", ""),
                description_text=None,
                source_url=url,
                apply_url=url,
                posted_at=parse_date(item.get("datePosted")),
                requisition_id=str(item.get("identifier", {}).get("value") or "") or None,
                employment_type=(
                    ", ".join(item.get("employmentType", []))
                    if isinstance(item.get("employmentType"), list)
                    else item.get("employmentType")
                ),
                compensation=None,
            )
            if job:
                out.append(job)
        return out
