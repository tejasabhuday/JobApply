#!/usr/bin/env python
"""Render the most recent run report (Markdown/JSON/CSV, optional XLSX)."""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from job_apply.bootstrap import setup_logging  # noqa: E402

setup_logging()

import argparse
import json
from pathlib import Path

from job_apply.paths import REPORT_DIR
from job_apply.report import RunReport, to_markdown, write_report

def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--json-file", default=None)
    ap.add_argument("--xlsx", action="store_true")
    a = ap.parse_args()
    if a.json_file:
        payload = json.loads(Path(a.json_file).read_text(encoding="utf-8"))
        report = RunReport(
            run_id=payload["run_id"],
            mode=payload["mode"],
            started_at=payload["started_at"],
            finished_at=payload.get("finished_at"),
            counters=payload.get("counters", {}),
            applications=payload.get("applications", []),
            warnings=payload.get("warnings", []),
            errors=payload.get("errors", []),
            notes=payload.get("notes", []),
        )
        print("\n".join(str(p) for p in write_report(report, xlsx=a.xlsx).values()))
        return 0
    reports = sorted(REPORT_DIR.glob("report-*.json"))
    if not reports:
        print("no reports yet")
        return 1
    print(to_markdown(RunReport(**{**json.loads(reports[-1].read_text()), "run_id": reports[-1].stem})))
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
