#!/usr/bin/env python
"""Generate + compile a tailored resume for a job URL (review mode, no submission)."""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from job_apply.bootstrap import setup_logging  # noqa: E402

setup_logging()

import argparse

from job_apply.orchestrator import Orchestrator, RunOptions

def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--url", required=True)
    a = ap.parse_args()
    report = Orchestrator(RunOptions(tailor_resume=a.url, mode="review")).run()
    print(report.notes[-1] if report.notes else report.counters)
    for app in report.applications:
        print(app.get("status"), app.get("resume_path"))
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
