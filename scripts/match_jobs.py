#!/usr/bin/env python
"""Score tracked jobs against the knowledge base and store the results."""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from job_apply.bootstrap import setup_logging  # noqa: E402

setup_logging()

import json

from job_apply.db import Database
from job_apply.matching import match_job
from job_apply.profile import ensure_profile

def main() -> int:
    s = settings()
    db = Database()
    kb = ensure_profile()
    out = []
    for job in db.active_jobs(limit=300):
        result = match_job(job, kb, s.scoring)
        db.save_match(result)
        out.append(
            {
                "job": f"{job.company} :: {job.title}",
                "score": result.score,
                "verdict": result.verdict,
                "family": result.role_family,
                "matched": result.matched_skills[:8],
                "missing": result.missing_requirements[:8],
                "concerns": result.mandatory_concerns,
            }
        )
    out.sort(key=lambda r: -r["score"] if isinstance(r["score"], (int, float)) else 0)
    print(json.dumps(out[:60], indent=2))
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
