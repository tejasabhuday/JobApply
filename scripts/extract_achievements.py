#!/usr/bin/env python
"""Propose achievements from an authorised text source (queued for approval)."""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from job_apply.bootstrap import setup_logging  # noqa: E402

setup_logging()

import argparse
from pathlib import Path

from job_apply.db import Database
from job_apply.profile import ensure_profile
from job_apply.safety import neutralise_untrusted_text
from job_apply.sync import propose_achievements_from_text

def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--file", required=True, help="authorised markdown/text file")
    ap.add_argument("--project", required=True, help="existing project id")
    ap.add_argument("--evidence", required=True, help="existing evidence id")
    a = ap.parse_args()
    kb = ensure_profile()
    if kb.project(a.project) is None:
        print(f"unknown project {a.project}")
        return 2
    if a.evidence not in kb.evidence:
        print(f"unknown evidence {a.evidence}")
        return 2
    text = Path(a.file).read_text(encoding="utf-8")
    created, duplicates = propose_achievements_from_text(
        kb, Database(), text=neutralise_untrusted_text(text), project_id=a.project, evidence_id=a.evidence
    )
    print(f"queued={len(created)} duplicates={len(duplicates)}")
    for line in [*created, *duplicates]:
        print(" -", line)
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
