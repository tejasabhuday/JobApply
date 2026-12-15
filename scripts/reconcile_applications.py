#!/usr/bin/env python
"""Reconcile application states that were left unverified (crash-safe retries)."""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from job_apply.bootstrap import setup_logging  # noqa: E402

setup_logging()

import json

from job_apply.db import Database
from job_apply.models import utcnow

def main() -> int:
    db = Database()
    changed = []
    for row in db.applications(statuses=["applying"]):
        # A crash during submission leaves 'applying'. Never retry blindly:
        # require the candidate to confirm, then mark unverified.
        db.transition_application(
            row["id"],
            "submission_unverified",
            detail="reconciled after interruption: no confirmation evidence found; not resubmitted",
        )
        changed.append({"id": row["id"], "company": row["company"], "status": "submission_unverified"})
    print(json.dumps({"reconciled": changed, "at": utcnow()}, indent=2))
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
