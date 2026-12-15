#!/usr/bin/env python
"""Optional Gmail monitoring (read-only OAuth). Updates application statuses."""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from job_apply.bootstrap import setup_logging  # noqa: E402

setup_logging()

import argparse
import json

from job_apply.db import Database
from job_apply.emails import build_service, credentials_present, monitor

def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--setup", action="store_true", help="one-time OAuth consent")
    ap.add_argument("--max", type=int, default=25)
    a = ap.parse_args()
    if a.setup:
        build_service(interactive=True)
        print("token stored in private/auth/gmail_token.json")
        return 0
    if not credentials_present():
        print("Gmail not configured (optional). Run with --setup once.")
        return 0
    events = monitor(Database(), max_messages=a.max)
    print(json.dumps([e.__dict__ for e in events], indent=2))
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
