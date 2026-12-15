#!/usr/bin/env python
"""Re-verify that every approved achievement still has evidence and no leaks."""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from job_apply.bootstrap import setup_logging  # noqa: E402

setup_logging()

import sys

from job_apply.profile import ensure_profile
from job_apply.safety import find_confidential, leaks_internal_identifiers

def main() -> int:
    kb = ensure_profile()
    problems = 0
    for ach in kb.achievements:
        if ach.approval_state != "approved":
            continue
        if not ach.evidence_ids or any(e not in kb.evidence for e in ach.evidence_ids):
            print(f"MISSING EVIDENCE {ach.id}")
            problems += 1
        text = " ".join([ach.title, ach.contribution, *ach.bullet_variants])
        if ach.disclosure != "internal_only":
            hits = find_confidential(text) + leaks_internal_identifiers(text)
            if hits:
                print(f"LEAK {ach.id}: {hits}")
                problems += 1
    print(f"checked={len(kb.achievements)} problems={problems}")
    return 1 if problems else 0

if __name__ == "__main__":
    sys.exit(main())
