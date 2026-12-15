"""Command line interface: every documented invocation maps to one entry point.

Slash-command style invocations (``/job-apply --count 25``) are handled by the
agent skill (SKILL.md); this CLI is the deterministic execution surface it calls.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Annotated

import typer

from .config import load_settings, submission_authorization
from .db import Database
from .emails import credentials_present, draft_follow_up
from .orchestrator import Orchestrator, RunOptions
from .paths import PRIVATE_DIR, ensure_dirs
from .profile import apply_decisions, ensure_profile, queue_pending
from .resume import compile as compile_mod
from .resume.builder import build_resume_doc
from .select_achievements import select
from .setup import run_setup

app = typer.Typer(add_completion=False, help="Autonomous, evidence-grounded job application agent.")


@app.command()
def main(  # noqa: PLR0913 - CLI surface mirrors the documented flags
    count: Annotated[int | None, typer.Option("--count", "-c", help="Applications to prepare")] = None,
    role: Annotated[str | None, typer.Option("--role", "-r", help="ai-engineer | sde | software-engineer | backend | fullstack | platform")] = None,
    location: Annotated[str | None, typer.Option("--location", "-l")] = None,
    remote: Annotated[bool, typer.Option("--remote")] = False,
    company: Annotated[str | None, typer.Option("--company")] = None,
    platform: Annotated[str | None, typer.Option("--platform")] = None,
    discover_only: Annotated[bool, typer.Option("--discover-only")] = False,
    dry_run: Annotated[bool, typer.Option("--dry-run")] = False,
    review: Annotated[bool, typer.Option("--review")] = False,
    autonomous: Annotated[bool, typer.Option("--autonomous", help="Submit where authorised")] = False,
    status: Annotated[bool, typer.Option("--status")] = False,
    pending: Annotated[bool, typer.Option("--pending")] = False,
    report: Annotated[bool, typer.Option("--report")] = False,
    follow_up: Annotated[bool, typer.Option("--follow-up")] = False,
    profile_sync: Annotated[bool, typer.Option("--profile-sync")] = False,
    review_achievements: Annotated[bool, typer.Option("--review-achievements")] = False,
    decisions: Annotated[str | None, typer.Option("--decisions", help="JSON file of approval decisions")] = None,
    tailor_resume: Annotated[str | None, typer.Option("--tailor-resume", help="Job URL")] = None,
    reuse_cache: Annotated[bool, typer.Option("--reuse-cache", help="Skip network discovery; reuse cached jobs")] = False,
    assist: Annotated[
        bool,
        typer.Option(
            "--assist",
            help="Prefill LinkedIn/Naukri/etc. in a visible browser, then you click submit (config/assist.yaml)",
        ),
    ] = False,
    assist_login: Annotated[
        str | None,
        typer.Option("--assist-login", help="Open a persistent login window for a platform (linkedin|naukri|indeed)"),
    ] = None,
    assist_wait: Annotated[
        int | None,
        typer.Option("--assist-wait", help="Seconds to keep the assisted browser open (default from config)"),
    ] = None,
    job_urls: Annotated[
        str | None,
        typer.Option("--job-urls", help="Comma-separated job/careers URLs or a file with one URL per line"),
    ] = None,
    boards: Annotated[str | None, typer.Option("--boards", help="Extra board seeds, e.g. greenhouse:razorpay,lever:cred")] = None,
    browser_boards: Annotated[
        str | None,
        typer.Option("--browser-boards", help="Read these boards in a real browser: linkedin,naukri"),
    ] = None,
    dashboard: Annotated[bool, typer.Option("--dashboard", help="Render the application dashboard and exit")] = False,
    chrome: Annotated[
        str,
        typer.Option("--chrome", help="Use your own Chrome: auto | copy | cdp | off"),
    ] = "off",
    serve_dashboard: Annotated[
        bool,
        typer.Option("--serve-dashboard", help="Serve the live tracker on http://127.0.0.1:8765"),
    ] = False,
    dashboard_port: Annotated[int, typer.Option("--dashboard-port")] = 8765,
    live_refresh: Annotated[
        int,
        typer.Option("--live-refresh", help="Auto-refresh the written snapshot every N seconds (0 = off)"),
    ] = 0,
    show_browser: Annotated[
        bool,
        typer.Option("--show-browser", help="Open a visible window (default: run in the background)"),
    ] = False,
    apply_pending: Annotated[
        bool,
        typer.Option("--apply-pending", help="Submit the applications already in the tracker"),
    ] = False,
    resume: Annotated[bool, typer.Option("--resume", help="Resume the last interrupted run")] = False,
    setup: Annotated[bool, typer.Option("--setup")] = False,
    setup_email: Annotated[bool, typer.Option("--setup-email")] = False,
    max_seconds: Annotated[int | None, typer.Option("--max-seconds")] = None,
    as_json: Annotated[bool, typer.Option("--json")] = False,
) -> None:
    ensure_dirs()
    if setup:
        typer.echo(run_setup())
        return
    if setup_email:
        from .emails import build_service

        build_service(interactive=True)
        typer.echo("Gmail token stored in private/auth/gmail_token.json (scope: gmail.readonly)")
        return
    db = Database()
    if status:
        typer.echo(_status_text(db))
        return
    if pending:
        rows = db.pending_actions()
        typer.echo(json.dumps(rows, indent=2) if as_json else _pending_text(rows))
        return
    if serve_dashboard:
        from .dashboard import serve

        serve(db, port=dashboard_port)
        return
    if dashboard:
        from .dashboard import build_dashboard

        html_path, json_path = build_dashboard(db, refresh_seconds=live_refresh)
        typer.echo(f"dashboard: {html_path}")
        typer.echo(f"data:      {json_path}")
        typer.echo("live view: job-apply --serve-dashboard")
        return
    if report:
        reports = sorted((PRIVATE_DIR.parent / "output" / "reports").glob("report-*.json"))
        if not reports:
            typer.echo("no reports yet")
            return
        typer.echo(reports[-1].read_text(encoding="utf-8"))
        return
    if follow_up:
        typer.echo(_follow_up_text(db))
        return
    if review_achievements:
        kb = ensure_profile()
        if decisions:
            try:
                data = json.loads(Path(decisions).expanduser().read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError) as exc:
                typer.echo(f"cannot read decisions file {decisions!r}: {exc}", err=True)
                raise typer.Exit(code=2) from exc
            changes = apply_decisions(kb, data["decisions"], db=db)
            typer.echo("\n".join(changes))
        else:
            queue = queue_pending(kb)
            (PRIVATE_DIR.parent / "output" / "achievement_queue.json").write_text(
                json.dumps(queue, indent=2), encoding="utf-8"
            )
            typer.echo(json.dumps(queue, indent=2))
        return

    if assist_login:
        from .assist import assist_login as open_login

        result = open_login(assist_login)
        typer.echo(f"{result.status}: {result.reason}")
        return

    mode = "autonomous" if autonomous else ("review" if review else None)
    opts = RunOptions(
        count=count or load_settings().preferences.applications_per_run,
        role=role,
        location=location,
        remote_only=remote,
        company=company,
        platform=platform,
        discover_only=discover_only,
        dry_run=dry_run,
        review=review,
        mode=mode,
        tailor_resume=tailor_resume,
        resume_run=resume,
        assist=assist,
        assist_wait_seconds=assist_wait,
        reuse_cache=reuse_cache,
        job_urls=_split_urls(job_urls),
        boards=[b.strip() for b in (boards or "").split(",") if b.strip()],
        browser_boards=[b.strip() for b in (browser_boards or "").split(",") if b.strip()],
        chrome_mode=chrome,
        show_browser=show_browser,
        drain_pending=apply_pending,
        max_seconds=max_seconds,
    )
    if profile_sync and not (discover_only or tailor_resume):
        # profile-sync alone: run sync and exit
        from .sync import sync_all, sync_summary

        kb = ensure_profile()
        result = sync_all(load_settings(), kb, db)
        typer.echo(sync_summary(result))
        return
    orchestrator = Orchestrator(opts, db=db)
    run_report = orchestrator.run()
    if as_json:
        typer.echo(run_report and report_to_json(run_report))
    else:
        typer.echo(_summary_text(run_report))


def _split_urls(value: str | None) -> list[str]:
    """Accept a comma list or a file of URLs (one per line)."""

    from .safety import sanitize_url

    if not value:
        return []
    candidate = Path(value).expanduser()
    raw = [value]
    if candidate.is_file():
        raw = candidate.read_text(encoding="utf-8").splitlines()
    else:
        raw = value.split(",")
    urls: list[str] = []
    for entry in raw:
        cleaned = sanitize_url(entry.strip())
        if cleaned:
            urls.append(cleaned)
    return urls


def report_to_json(run_report: object) -> str:
    from .report import to_json

    return to_json(run_report)  # type: ignore[arg-type]


def _summary_text(run_report: object) -> str:
    from .report import RunReport, to_markdown

    rep = run_report if isinstance(run_report, RunReport) else None
    if rep is None:
        return "no report"
    c = rep.counters
    submitted = sum(1 for a in rep.applications if a.get("status") == "applied")
    return (
        f"discovered={c.get('jobs_discovered', 0)} evaluated={c.get('jobs_evaluated', 0)} "
        f"matches={c.get('strong_matches', 0)} resumes={c.get('resumes_generated', 0)} "
        f"submitted={submitted} manual={c.get('requires_manual_submission', 0)} "
        f"blocked={c.get('requires_candidate_input', 0)} failed={c.get('failed', 0)} "
        f"time={rep.elapsed_seconds()}s\n\n"
        + to_markdown(rep)
    )


def _status_text(db: Database) -> str:
    rows = db.applications()
    if not rows:
        return "no applications tracked yet"
    counts: dict[str, int] = {}
    for row in rows:
        counts[row["status"]] = counts.get(row["status"], 0) + 1
    lines = [f"applications={len(rows)}", "by status:"]
    lines += [f"  {k}: {v}" for k, v in sorted(counts.items())]
    lines.append("")
    for row in rows[:25]:
        lines.append(f"{row['company']:<22} {row['title'][:40]:<42} {row['status']}")
    return "\n".join(lines)


def _pending_text(rows: list[dict[str, object]]) -> str:
    if not rows:
        return "nothing pending"
    out = []
    for row in rows:
        out.append(f"[{row['kind']}] {row.get('job_id')} — {row.get('question') or ''} ({row.get('created_at')})")
    return "\n".join(out)


def _follow_up_text(db: Database) -> str:
    from datetime import UTC, datetime

    lines = []
    for row in db.applications(statuses=["applied", "submission_unverified"]):
        applied = row.get("application_date") or row.get("updated_at")
        try:
            days = (datetime.now(UTC) - datetime.fromisoformat(str(applied))).days
        except (TypeError, ValueError):
            continue
        lines.append(draft_follow_up(row, days_since=days))
        lines.append("\n" + "-" * 60 + "\n")
    return "\n".join(lines) if lines else "no applications awaiting follow-up"


@app.command("doctor")
def doctor() -> None:
    """Environment self-check used by the skill before a run."""

    problems: list[str] = []
    notes: list[str] = []
    from .assist import assist_policy

    policy = assist_policy()
    notes.append(
        "assist mode: "
        + (
            "enabled for " + ", ".join(p for p, on in policy.platforms.items() if on)
            if policy.enabled and any(policy.platforms.values())
            else "off (config/assist.yaml)"
        )
    )
    if compile_mod.tectonic_binary() is None:
        problems.append("tectonic not found (brew install tectonic)")
    try:
        import pymupdf  # noqa: F401
    except ImportError:
        problems.append("pymupdf missing (pip install 'job-apply[pdf]')")
    if not (compile_mod.FONT_DIR / "Carlito-Regular.ttf").exists():
        notes.append("Carlito fonts absent — run `python scripts/setup.py` for exact Calibri metrics")
    if not credentials_present():
        notes.append("Gmail monitoring not configured (optional)")
    auth = submission_authorization()
    notes.append(
        "autonomous submission authorised for: "
        + (", ".join(k for k, v in auth.platforms.items() if v) or "none")
    )
    typer.echo(json.dumps({"problems": problems, "notes": notes}, indent=2))
    if problems:
        raise typer.Exit(code=1)


@app.command("resume-variants")
def resume_variants(
    out: Annotated[Path, typer.Option("--out")] = Path("output/resumes/variants"),
    compile_pdf: Annotated[bool, typer.Option("--compile")] = True,
) -> None:
    """Generate the baseline + role-specific resume variants."""

    from .models import JobPosting

    kb = ensure_profile()
    settings = load_settings()
    out.mkdir(parents=True, exist_ok=True)
    variants = {
        "AI_Engineer": ("AI Engineer", "ai_engineering"),
        "SDE": ("Software Development Engineer", "sde"),
        "Software_Engineer": ("Software Engineer", "software_engineering"),
        "Backend_Platform_Engineer": ("Backend Platform Engineer", "backend"),
    }
    made: list[str] = []
    for name, (title, family) in variants.items():
        pseudo = JobPosting(
            id=f"variant:{name}",
            source="generic",
            source_url="https://example.com/jobs/variant",  # placeholder never used for submission
            apply_url="https://example.com/jobs/variant",
            company="Variant",
            title=title,
            location="Bengaluru, India",
            description_text=f"{title} role focused on {family.replace('_', ' ')}.",
        )
        selection, achievements = select(pseudo, kb)
        doc = build_resume_doc(pseudo, kb, selection, target_role=title)
        from .resume.latex import render_tex

        tex = render_tex(doc, font_dir=compile_mod.FONT_DIR)
        stem = f"Tejas_Abhuday_Pandey_{name}_Resume"
        if compile_pdf:
            result = compile_mod.compile_tex(tex, out, stem)
            made.append(str(result.pdf_path))
        else:
            (out / f"{stem}.tex").write_text(tex, encoding="utf-8")
            made.append(str(out / f"{stem}.tex"))
            _ = achievements
    typer.echo("\n".join(made))


SUBCOMMANDS = {"main", "doctor", "resume-variants"}


def cli() -> None:
    """Console entry point: bare flags run the pipeline, subcommands still work."""

    argv = sys.argv[1:]
    if argv and argv[0] in SUBCOMMANDS:
        app()
    else:
        # Typer group with an explicit default command keeps ``--help`` honest.
        app(args=["main", *argv])


if __name__ == "__main__":  # pragma: no cover
    cli()
