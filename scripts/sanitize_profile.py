#!/usr/bin/env python
"""Generalise internal identifiers in achievement text (writes a diff, no auto-approve)."""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from job_apply.bootstrap import setup_logging  # noqa: E402

setup_logging()

import json

from job_apply.profile import ensure_profile
from job_apply.sync import redact_for_external

def main() -> int:
    kb = ensure_profile()
    changed = {}
    for ach in kb.achievements:
        try:
            cleaned = redact_for_external(ach.contribution)
        except ValueError:
            continue
        if cleaned != ach.contribution:
            changed[ach.id] = {"before": ach.contribution, "after": cleaned}
    print(json.dumps(changed, indent=2))
    print(f"# {len(changed)} achievements need sanitising before external use")
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
