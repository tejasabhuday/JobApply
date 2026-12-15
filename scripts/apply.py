#!/usr/bin/env python
"""Submit or queue prepared applications.

Autonomous submission requires BOTH the platform capability to allow it AND an
explicit candidate authorisation in private/auth/submission_authorization.yaml.
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from job_apply.bootstrap import setup_logging  # noqa: E402

setup_logging()

import argparse
import json

from job_apply.config import submission_authorization
from job_apply.db import Database
from job_apply.paths import job_dir

def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--application-id", default=None)
    ap.add_argument("--list", action="store_true")
    a = ap.parse_args()
    db = Database()
    if a.list or not a.application_id:
        queue = [r for r in db.applications(statuses=["requires_manual_submission", "ready_to_apply"])]
        for row in queue:
            d = job_dir(row["job_id"].replace(":", "_"))
            print(f"{row['id']} {row['company']} :: {row['title']} -> {row['apply_url']} (package: {d / 'application.json'})")
        auth = submission_authorization()
        print(json.dumps({"authorised_platforms": [k for k, v in auth.platforms.items() if v]}, indent=2))
        return 0
    row = db.get_application(a.application_id)
    if row is None:
        print("unknown application id")
        return 2
    print(json.dumps(row, indent=2, default=str))
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
