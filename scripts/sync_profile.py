#!/usr/bin/env python
"""Incremental sync over the allow-listed career sources."""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from job_apply.bootstrap import setup_logging  # noqa: E402

setup_logging()

import argparse

from job_apply.db import Database
from job_apply.profile import ensure_profile
from job_apply.sync import sync_all, sync_summary

def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()
    kb = ensure_profile()
    result = sync_all(settings(), kb, Database(), dry_run=a.dry_run)
    print(sync_summary(result))
    for line in [*result.changed, *result.skipped, *result.notes, *result.errors]:
        print(" -", line)
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
