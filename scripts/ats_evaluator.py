#!/usr/bin/env python
"""Estimate ATS compatibility of an existing PDF against a job description."""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from job_apply.bootstrap import setup_logging  # noqa: E402

setup_logging()

import argparse
import json

from job_apply.db import Database
from job_apply.matching import match_job
from job_apply.models import JobPosting
from job_apply.profile import ensure_profile
from job_apply.resume.ats import ATSContext, score_doc
from job_apply.resume.validate import extract_text
from job_apply.select_achievements import select
from job_apply.resume.builder import build_resume_doc

def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--job-id", required=True)
    ap.add_argument("--pdf", required=True)
    a = ap.parse_args()
    db = Database()
    job = next((j for j in db.active_jobs(limit=1000) if j.id == a.job_id), None)
    if job is None:
        job = JobPosting(
            id="adhoc",
            source="generic",
            source_url="https://example.com/job",
            apply_url="https://example.com/job",
            company="Adhoc",
            title="Target role",
            location="India",
        )
    kb = ensure_profile()
    match = match_job(job, kb, settings().scoring)
    selection, _ = select(job, kb, match=match)
    doc = build_resume_doc(job, kb, selection)
    score = score_doc(doc, ATSContext(job=job, kb=kb, scoring=settings().scoring), pdf_text=extract_text(__import__("pathlib").Path(a.pdf)))
    print(json.dumps(score.model_dump(), indent=2))
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
