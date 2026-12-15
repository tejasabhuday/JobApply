#!/usr/bin/env python
"""Discover India-based engineering jobs from public feeds; print a ranked table."""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from job_apply.bootstrap import setup_logging  # noqa: E402

setup_logging()

import argparse
import json

from job_apply.config import load_settings
from job_apply.db import Database
from job_apply.discovery import discover, verify_jobs

def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--verify", action="store_true")
    ap.add_argument("--location", default=None)
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--limit", type=int, default=40)
    a = ap.parse_args()
    s = settings()
    if a.location:
        s.preferences.locations = [a.location]
    result = discover(s, db=Database())
    if a.verify:
        stats = verify_jobs(result.jobs, db=Database())
        print(f"verify: {stats}", flush=True)
    rows = [
        {
            "company": j.company,
            "title": j.title,
            "location": j.location,
            "source": j.source,
            "posted": j.posted_at.isoformat() if j.posted_at else "unknown",
            "url": j.apply_url,
        }
        for j in result.jobs[: a.limit]
    ]
    if a.json:
        print(json.dumps({"stats": result.stats, "boards": result.boards, "jobs": rows}, indent=2))
    else:
        print(json.dumps(result.stats))
        for r in rows:
            print(f"{r['company'][:26]:<26} | {r['title'][:52]:<52} | {r['location'][:32]:<32} | {r['posted']:<12} | {r['source']}")
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
