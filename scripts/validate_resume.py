#!/usr/bin/env python
"""Validate a generated resume PDF (page count, text, clipping, disclosure)."""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from job_apply.bootstrap import setup_logging  # noqa: E402

setup_logging()

import argparse
import json
from pathlib import Path

from job_apply.resume.validate import validate_pdf

def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--pdf", required=True)
    a = ap.parse_args()
    result = validate_pdf(Path(a.pdf))
    print(json.dumps(result.model_dump(), indent=2))
    return 0 if result.passed else 1

if __name__ == "__main__":
    raise SystemExit(main())
