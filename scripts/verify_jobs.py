#!/usr/bin/env python
"""Re-check tracked jobs and mark closed positions."""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from job_apply.bootstrap import setup_logging  # noqa: E402

setup_logging()

import json

from job_apply.db import Database
from job_apply.discovery import verify_jobs

def main() -> int:
    db = Database()
    jobs = db.active_jobs(limit=200)
    print(json.dumps(verify_jobs(jobs, db=db), indent=2))
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
