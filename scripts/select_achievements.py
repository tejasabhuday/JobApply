#!/usr/bin/env python
"""Show which achievements/projects would be selected for a given job id."""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from job_apply.bootstrap import setup_logging  # noqa: E402

setup_logging()

import argparse
import json

from job_apply.db import Database
from job_apply.matching import match_job
from job_apply.config import load_settings
from job_apply.profile import ensure_profile
from job_apply.select_achievements import select

def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--job-id", required=True)
    a = ap.parse_args()
    db = Database()
    job = next((j for j in db.active_jobs(limit=1000) if j.id == a.job_id), None)
    if job is None:
        print("job not in database")
        return 2
    kb = ensure_profile()
    match = match_job(job, kb, load_settings().scoring)
    selection, achievements = select(job, kb, match=match)
    print(json.dumps({"match": match.model_dump(), "selection": selection.model_dump()}, indent=2))
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
