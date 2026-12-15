#!/usr/bin/env python
"""Full pipeline: sync → discover → verify → match → tailor → prepare → report."""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from job_apply.bootstrap import setup_logging  # noqa: E402

setup_logging()

import argparse

from job_apply.orchestrator import Orchestrator, RunOptions

def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--count", type=int, default=None)
    p.add_argument("--role", default=None)
    p.add_argument("--location", default=None)
    p.add_argument("--remote", action="store_true")
    p.add_argument("--company", default=None)
    p.add_argument("--platform", default=None)
    p.add_argument("--discover-only", action="store_true")
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--review", action="store_true")
    p.add_argument("--autonomous", action="store_true")
    p.add_argument("--max-seconds", type=int, default=None)
    return p.parse_args()

def main() -> int:
    a = parse_args()
    mode = "autonomous" if a.autonomous else ("review" if a.review else None)
    opts = RunOptions(
        count=a.count or 25,
        role=a.role,
        location=a.location,
        remote_only=a.remote,
        company=a.company,
        platform=a.platform,
        discover_only=a.discover_only,
        dry_run=a.dry_run,
        review=a.review,
        mode=mode,
        max_seconds=a.max_seconds,
    )
    report = Orchestrator(opts).run()
    print(report.counters)
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
