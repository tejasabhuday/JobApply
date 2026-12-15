"""Run reporting: Markdown + JSON + CSV (+ optional XLSX)."""

from __future__ import annotations

import csv
import json
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .models import utcnow
from .paths import REPORT_DIR


@dataclass
class RunReport:
    run_id: str
    mode: str
    started_at: str
    finished_at: str | None = None
    stage: str = "init"
    counters: dict[str, Any] = field(default_factory=dict)
    applications: list[dict[str, Any]] = field(default_factory=list)
    new_achievements: list[str] = field(default_factory=list)
    approved_achievements_used: list[str] = field(default_factory=list)
    top_requested_skills: list[tuple[str, int]] = field(default_factory=list)
    skill_gaps: list[tuple[str, int]] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    def elapsed_seconds(self) -> float:
        start = datetime.fromisoformat(self.started_at)
        end = datetime.fromisoformat(self.finished_at) if self.finished_at else datetime.now(UTC)
        return round((end - start).total_seconds(), 1)


def _table(rows: list[dict[str, Any]], columns: list[str]) -> str:
    if not rows:
        return "_(none)_\n"
    out = ["| " + " | ".join(columns) + " |", "|" + "|".join("---" for _ in columns) + "|"]
    for row in rows:
        out.append("| " + " | ".join(_cell(row.get(c)) for c in columns) + " |")
    return "\n".join(out) + "\n"


def _cell(value: Any) -> str:
    if value is None:
        return "—"
    text = str(value).replace("\n", " ").replace("|", "\\|")
    return text[:120]


COLUMNS = [
    "Company",
    "Role",
    "Location",
    "Match",
    "ATS before",
    "ATS after",
    "Projects",
    "Status",
    "Apply URL",
    "Resume",
    "Confirmation",
]


def to_markdown(report: RunReport) -> str:
    c = report.counters
    submitted = [a for a in report.applications if a.get("status") == "applied"]
    lines = [
        f"# Job application run — {report.run_id}",
        "",
        f"- Mode: **{report.mode}**",
        f"- Started: {report.started_at}",
        f"- Finished: {report.finished_at or 'in progress'}",
        f"- Total execution time: **{report.elapsed_seconds()} s**",
        f"- Estimated API cost: **{c.get('estimated_api_cost_usd', 'not applicable — no paid API calls made')}**",
        "",
        "## Pipeline",
        "",
        _table(
            [
                {"metric": k, "value": v}
                for k, v in [
                    ("Jobs discovered", c.get("jobs_discovered", 0)),
                    ("Jobs verified", c.get("jobs_verified", 0)),
                    ("Jobs evaluated", c.get("jobs_evaluated", 0)),
                    ("Strong matches", c.get("strong_matches", 0)),
                    ("Duplicates skipped", c.get("duplicates_skipped", 0)),
                    ("Ineligible jobs", c.get("ineligible", 0)),
                    ("Resumes generated", c.get("resumes_generated", 0)),
                    ("Confirmed applications submitted", len(submitted)),
                    ("Applications requiring candidate input", c.get("requires_candidate_input", 0)),
                    ("Applications requiring manual submission", c.get("requires_manual_submission", 0)),
                    ("Unverified submissions", c.get("submission_unverified", 0)),
                    ("Failed applications", c.get("failed", 0)),
                    ("New career achievements discovered", len(report.new_achievements)),
                    ("Newly approved achievements used", len(report.approved_achievements_used)),
                ]
            ],
            ["metric", "value"],
        ),
        "",
        "> Confirmed submissions are only counted when confirmation evidence was observed.",
        "> Estimated ATS scores are internal compatibility estimates, not employer ATS results.",
        "",
        "## Applications",
        "",
        _table(report.applications, COLUMNS),
        "",
        "## Frequently requested skills",
        "",
        _table([{"skill": s, "count": n} for s, n in report.top_requested_skills], ["skill", "count"]),
        "",
        "## Recurring requirement gaps",
        "",
        _table([{"requirement": s, "count": n} for s, n in report.skill_gaps], ["requirement", "count"]),
        "",
    ]
    if report.warnings:
        lines += ["## Warnings", "", *[f"- {w}" for w in report.warnings], ""]
    if report.errors:
        lines += ["## Errors", "", *[f"- {e}" for e in report.errors], ""]
    if report.notes:
        lines += ["## Notes", "", *[f"- {n}" for n in report.notes], ""]
    return "\n".join(lines)


def to_json(report: RunReport) -> str:
    payload = {
        "run_id": report.run_id,
        "mode": report.mode,
        "started_at": report.started_at,
        "finished_at": report.finished_at,
        "elapsed_seconds": report.elapsed_seconds(),
        "stage": report.stage,
        "counters": report.counters,
        "applications": report.applications,
        "new_achievements": report.new_achievements,
        "approved_achievements_used": report.approved_achievements_used,
        "top_requested_skills": report.top_requested_skills,
        "skill_gaps": report.skill_gaps,
        "warnings": report.warnings,
        "errors": report.errors,
        "notes": report.notes,
    }
    return json.dumps(payload, indent=2, sort_keys=True)


def write_report(report: RunReport, out_dir: Path | None = None, *, xlsx: bool = False) -> dict[str, Path]:
    d = Path(out_dir or REPORT_DIR)
    d.mkdir(parents=True, exist_ok=True)
    stamp = datetime.fromisoformat(report.started_at).strftime("%Y%m%dT%H%M%SZ")
    base = d / f"report-{stamp}-{report.run_id[:8]}"
    paths = {
        "markdown": base.with_suffix(".md"),
        "json": base.with_suffix(".json"),
        "csv": base.with_suffix(".csv"),
    }
    paths["markdown"].write_text(to_markdown(report), encoding="utf-8")
    paths["json"].write_text(to_json(report), encoding="utf-8")
    with paths["csv"].open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=COLUMNS, extrasaction="ignore")
        writer.writeheader()
        for app in report.applications:
            writer.writerow({k: app.get(_key_for(k)) for k in COLUMNS})
    if xlsx:
        try:
            from openpyxl import Workbook
            from openpyxl.worksheet.worksheet import Worksheet

            wb = Workbook()
            ws = wb.active
            if not isinstance(ws, Worksheet):
                raise RuntimeError("openpyxl returned no active worksheet")
            ws.title = "applications"
            ws.append(COLUMNS)
            for app in report.applications:
                ws.append([app.get(_key_for(k)) for k in COLUMNS])
            summary = wb.create_sheet("summary")
            summary.append(["metric", "value"])
            for k, v in report.counters.items():
                summary.append([k, v])
            xlsx_path = base.with_suffix(".xlsx")
            wb.save(xlsx_path)
            paths["xlsx"] = xlsx_path
        except ImportError:
            pass
    return paths


def _key_for(column: str) -> str:
    return {
        "Company": "company",
        "Role": "title",
        "Location": "location",
        "Match": "match_score",
        "ATS before": "ats_before",
        "ATS after": "ats_after",
        "Projects": "projects",
        "Status": "status",
        "Apply URL": "apply_url",
        "Resume": "resume_path",
        "Confirmation": "confirmation_ref",
    }[column]


def skill_frequency(jobs: list[Any], kb: Any = None) -> tuple[list[tuple[str, int]], list[tuple[str, int]]]:
    """Most requested skills + genuine gaps across the evaluated job set.

    ``requested`` counts vocabulary hits in each JD (adapters rarely fill
    structured skill lists). ``gaps`` only counts a requested skill as a gap when
    the candidate profile has no evidence for it.
    """

    from collections import Counter

    from .matching import find_keywords
    from .seed import TECH_KEYWORDS

    requested: Counter[str] = Counter()
    for job in jobs:
        explicit = (getattr(job, "required_skills", None) or []) + (getattr(job, "preferred_skills", None) or [])
        found = set(find_keywords(getattr(job, "description_text", "") or "", TECH_KEYWORDS)) | {s.lower() for s in explicit}
        for kw in found:
            requested[kw] += 1

    corpus = ""
    if kb is not None:
        from .matching import profile_corpus

        corpus = profile_corpus(kb)
    gaps: Counter[str] = Counter()
    for kw, count in requested.items():
        if kb is None or kw not in corpus:
            gaps[kw] = count
    return requested.most_common(15), gaps.most_common(15)


__all__ = ["COLUMNS", "RunReport", "skill_frequency", "to_json", "to_markdown", "utcnow", "write_report"]
