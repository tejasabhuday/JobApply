#!/usr/bin/env python
"""Compile a .tex file with Tectonic inside an isolated build directory."""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from job_apply.bootstrap import setup_logging  # noqa: E402

setup_logging()

import argparse
from pathlib import Path

from job_apply.resume.compile import compile_tex

def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--tex", required=True)
    ap.add_argument("--out", default="output/resumes")
    ap.add_argument("--stem", default="resume")
    a = ap.parse_args()
    tex = Path(a.tex).read_text(encoding="utf-8")
    result = compile_tex(tex, Path(a.out), a.stem)
    print(result.pdf_path, result.pdf_sha256)
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
