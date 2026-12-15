"""Pipeline orchestrator: PROFILE SYNC → DISCOVER → VERIFY → MATCH → TAILOR → APPLY → REPORT.

Limits, checkpoints and resumption are explicit; every stage persists its result
so an interrupted run can be resumed without re-submitting anything.
"""

from __future__ import annotations

from pathlib import Path

import contextlib
import logging
import signal
import time
import uuid
from collections import Counter
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from .apply import cover_letter_for, prepare, record_result, submit_with_browser
from .assist import assist_policy
from .config import load_settings, submission_authorization
from .db import Database
from .discovery import discover, verify_jobs
from .matching import extract_requirements, family_matches, match_job
from .models import JobPosting, MatchResult, ResumeAudit, utcnow
from .paths import ensure_dirs
from .profile import ensure_profile
from .report import RunReport, write_report
from .resume import ats as ats_mod
from .resume import compile as compile_mod
from .resume import latex as latex_mod
from .resume import validate as validate_mod
from .resume.builder import build_resume_doc
from .select_achievements import select
from .sync import sync_all

log = logging.getLogger(__name__)


class Cancelled(RuntimeError):
    pass


@dataclass
class RunOptions:
    count: int = 25
    role: str | None = None
    location: str | None = None
    remote_only: bool = False
    company: str | None = None
    platform: str | None = None
    discover_only: bool = False
    dry_run: bool = False
    review: bool = False
    mode: str | None = None
    tailor_resume: str | None = None
    resume_run: bool = False
    max_seconds: int | None = None
    skip_sync: bool = False
    skip_email: bool = True
    assist: bool = False
    assist_wait_seconds: int | None = None
    reuse_cache: bool = False
    job_urls: list[str] = field(default_factory=list)
    boards: list[str] = field(default_factory=list)
    browser_boards: list[str] = field(default_factory=list)
    chrome_mode: str = "off"  # off | auto | copy | cdp
    show_browser: bool = False  # default is background; this opts into a visible window
    drain_pending: bool = False  # submit the applications already queued


@dataclass
class RunState:
    run_id: str = field(default_factory=lambda: uuid.uuid4().hex[:12])
    cancelled: bool = False
    started: str = field(default_factory=lambda: utcnow())
    last_checkpoint: float = field(default_factory=time.monotonic)
    counters: dict[str, Any] = field(default_factory=dict)
    report: RunReport | None = None


class Orchestrator:
    def __init__(self, options: RunOptions | None = None, *, db: Database | None = None) -> None:
        ensure_dirs()
        self.options = options or RunOptions()
        self.settings = load_settings()
        self.authorization = submission_authorization()
        self.assist_policy = assist_policy()
        self.db = db or Database()
        self.kb = ensure_profile()
        self.mode = self.options.mode or ("review" if self.options.review else self.settings.preferences.execution_mode)
        self.state = RunState()
        self._started_monotonic = time.monotonic()
        self._previous_sigint = None

    # ------------------------------------------------------------------
    def run(self) -> RunReport:
        opts = self.options
        report = RunReport(run_id=self.state.run_id, mode=self.mode, started_at=self.state.started)
        self.state.report = report
        self.db.start_run(self.state.run_id, self.mode, opts.__dict__)
        self._install_signal_handler()
        try:
            if opts.drain_pending:
                self._stage("drain", report)
                self._drain_pending(report)
                return report
            if opts.tailor_resume:
                self._stage("tailor", report)
                self._tailor_for_url(opts.tailor_resume, report)
                return report
            if not opts.skip_sync and self.settings.preferences.execution_mode != "discovery":
                self._stage("profile-sync", report)
                self._profile_sync(report)
            self._stage("discover", report)
            jobs = self._discover(report)
            if opts.discover_only:
                self._finish(report, "completed")
                return report
            self._stage("match", report)
            matched = self._match(jobs, report)
            self._stage("prepare", report)
            self._prepare_and_apply(matched, report)
            if not opts.skip_email:
                self._stage("email", report)
                self._monitor_email(report)
            self._finish(report, "completed")
        except Cancelled:
            report.warnings.append("run cancelled by operator; progress saved")
            self.db.update_run(self.state.run_id, report.stage, report.counters, state="cancelled")
            self._finish(report, "cancelled")
        except Exception as exc:  # noqa: BLE001 - the run must always report
            log.exception("run failed")
            report.errors.append(f"{exc.__class__.__name__}: {exc}")
            self.db.finish_run(self.state.run_id, "failed", str(exc))
            self._finish(report, "failed", persist_run=False)
            raise
        finally:
            self._restore_signal_handler()
        return report

    # ------------------------------------------------------------------
    def _install_signal_handler(self) -> None:
        def handler(signum: int, frame: object) -> None:
            self.state.cancelled = True
            raise Cancelled(f"signal {signum}")

        with contextlib.suppress(ValueError):  # ValueError: not in the main thread
            self._previous_sigint = signal.getsignal(signal.SIGINT)
            signal.signal(signal.SIGINT, handler)

    def _restore_signal_handler(self) -> None:
        if self._previous_sigint is not None:
            with contextlib.suppress(ValueError):
                signal.signal(signal.SIGINT, self._previous_sigint)

    def _stage(self, stage: str, report: RunReport) -> None:
        if self.state.cancelled:
            raise Cancelled(stage)
        report.stage = stage
        elapsed = time.monotonic() - self.state.last_checkpoint
        if elapsed > self.settings.preferences.checkpoint_interval_seconds:
            self.db.update_run(self.state.run_id, stage, report.counters)
            self.state.last_checkpoint = time.monotonic()
        limit = self.options.max_seconds or self.settings.preferences.max_runtime_seconds
        started = datetime.fromisoformat(report.started_at)
        if (datetime.now(UTC) - started).total_seconds() > limit:
            raise Cancelled(f"runtime limit {limit}s reached")

    # ------------------------------------------------------------------
    def _profile_sync(self, report: RunReport) -> None:
        result = sync_all(self.settings, self.kb, self.db, dry_run=self.options.dry_run)
        report.counters["sync_checked"] = len(result.checked)
        report.counters["sync_changed"] = len(result.changed)
        report.warnings.extend(result.errors)
        report.notes.extend(result.notes)
        report.new_achievements.extend(result.new_achievements)

    def _discover(self, report: RunReport) -> list[JobPosting]:
        from .adapters import ADAPTERS

        if self.options.reuse_cache:
            jobs = self.db.active_jobs(limit=max(200, self.options.count * 20))
            report.counters["jobs_discovered"] = len(jobs)
            report.counters["jobs_verified"] = len(jobs)
            report.counters["jobs_in_window"] = len(jobs)
            report.notes.append(f"discovery skipped (--reuse-cache): {len(jobs)} cached jobs")
            return jobs

        extra_boards: dict[str, list[str]] = {}
        for entry in self.options.boards:
            platform, _, token = entry.partition(":")
            if platform and token:
                extra_boards.setdefault(platform, []).append(token)
        if self.options.company:
            extra_boards.setdefault("generic", []).append(f"https://{self.options.company.lower()}.com/careers")
        if self.options.platform and self.options.company:
            extra_boards.setdefault(self.options.platform, []).append(self.options.company.lower())
        result = discover(
            self.settings,
            db=self.db,
            extra_boards=extra_boards,
            extra_urls=self.options.job_urls,
            dry_run=self.options.dry_run,
        )
        jobs = list(result.jobs)
        if self.options.browser_boards:
            found, blocked = self._browser_discover(report)
            jobs.extend(found)
            for note in blocked:
                report.warnings.append(note)
        if self.options.location:
            loc = self.options.location.lower().replace("delhi-ncr", "delhi")
            jobs = [j for j in jobs if loc in j.location.lower()]
        if self.options.remote_only:
            jobs = [j for j in jobs if j.work_arrangement == "remote" or "remote" in j.location.lower()]
        if self.options.company:
            company = self.options.company.lower()
            jobs = [j for j in jobs if company in j.company.lower()]
        if self.options.platform:
            jobs = [j for j in jobs if j.source == self.options.platform]

        for j in jobs:
            # Defensive: adapters normally persist, but a job must exist before
            # any match/application row references it (FK integrity).
            self.db.upsert_job(j)
        verify_stats = verify_jobs(jobs, db=self.db)
        jobs = [j for j in jobs if j.active is not False]
        closed = verify_stats.get("closed", 0)
        if closed:
            report.counters["positions_closed"] = closed

        report.counters.update(
            {
                "jobs_discovered": len(result.jobs),
                "jobs_verified": verify_stats.get("active", 0) + verify_stats.get("unverifiable", 0),
                "duplicates_skipped": result.stats.get("duplicates", 0),
                "boards_ok": result.stats.get("boards_ok", 0),
                "search_provider": result.search_provider,
                "jobs_in_window": len(jobs),
            }
        )
        report.warnings.extend(result.warnings[:12])
        if result.search_provider == "none":
            report.notes.append(
                "No scripted search provider configured (JOB_APPLY_SEARCH_PROVIDER). Discovery used public ATS feeds + "
                "HN hiring threads. The invoking agent should also run its own web search for the query set in "
                "job_apply.adapters.search.search_queries()."
            )
        report.notes.append(f"boards scanned: {sorted({k for k in ADAPTERS})}")
        return jobs

    def _browser_discover(self, report: RunReport) -> tuple[list[JobPosting], list[str]]:
        """Read LinkedIn/Naukri search pages in a real browser (discovery only)."""

        from .adapters import browser_search
        from .chrome import chrome_access

        access = None
        if self.options.chrome_mode != "off":
            try:
                access = chrome_access(mode=self.options.chrome_mode)
                report.notes.append(f"browser: {access.describe()}")
            except (FileNotFoundError, RuntimeError) as exc:
                report.warnings.append(f"chrome unavailable ({exc}); falling back to bundled Chromium")
        profile = None
        try:
            from .assist import assist_policy

            profile = str(assist_policy().browser_profile_dir) if assist_policy().browser_profile_dir else None
        except Exception as exc:  # noqa: BLE001 - assist config is optional
            report.notes.append(f"browser profile unavailable: {exc}")
        keywords = list(self.settings.preferences.role_titles or ["AI Engineer"])[:3]
        cfg = browser_search.BrowserSearchConfig(
            profile_dir=profile,
            headless=True,  # discovery never opens a window
            max_per_board=max(10, self.options.count),
        )
        found: list[JobPosting] = []
        blocked: list[str] = []
        for platform in self.options.browser_boards:
            try:
                jobs = browser_search.search(platform, keywords, cfg, access=access)
            except browser_search.BrowserBlocked as exc:
                blocked.append(str(exc))
                report.counters[f"{platform}_blocked"] = 1
                continue
            report.counters[f"{platform}_found"] = len(jobs)
            found.extend(jobs)
        return found, blocked

    def _match(self, jobs: list[JobPosting], report: RunReport) -> list[tuple[JobPosting, MatchResult]]:
        prefs = self.settings.preferences
        matched: list[tuple[JobPosting, MatchResult]] = []
        requested: Counter[str] = Counter()
        gaps: Counter[str] = Counter()
        evaluated = 0
        below_threshold = 0
        ineligible = 0
        for job in jobs:
            if self.db.application_exists(job.id):
                report.counters["already_in_tracker"] = report.counters.get("already_in_tracker", 0) + 1
                continue
            result = match_job(job, self.kb, self.settings.scoring, prefs=prefs)
            evaluated += 1
            self.db.save_match(result)
            req = extract_requirements(job, self.kb)
            requested.update(req.required)
            gaps.update(result.missing_requirements)
            if not family_matches(result.role_family, self.options.role):
                continue
            hard_stop = (
                result.components.get("location_compatibility", 1.0) == 0
                or result.components.get("role_alignment", 1.0) == 0
            )
            if hard_stop:
                ineligible += 1
            elif result.score < prefs.minimum_job_match_score:
                below_threshold += 1
            if result.score >= prefs.minimum_job_match_score and not hard_stop:
                matched.append((job, result))
        matched.sort(key=lambda t: -t[1].score)
        report.counters["jobs_evaluated"] = evaluated
        report.counters["strong_matches"] = len(matched)
        report.counters["ineligible"] = ineligible
        report.counters["below_threshold"] = below_threshold
        report.top_requested_skills = requested.most_common(15)
        report.skill_gaps = gaps.most_common(15)
        return matched

    # ------------------------------------------------------------------
    def _prepare_and_apply(self, matched: list[tuple[JobPosting, MatchResult]], report: RunReport) -> None:
        prefs = self.settings.preferences
        target = 0 if self.options.discover_only else min(self.options.count, prefs.applications_per_run)
        attempts = 0
        for job, match in matched:
            if target and report.counters.get("prepared", 0) >= target:
                break
            attempts += 1
            if attempts > prefs.max_application_attempts:
                report.warnings.append("max application attempts reached")
                break
            if self.state.cancelled:
                raise Cancelled("prepare loop")
            if self.db.application_exists(job.id):
                report.counters["duplicates_skipped"] = report.counters.get("duplicates_skipped", 0) + 1
                continue
            try:
                self._prepare_one(job, match, report)
            except Cancelled:
                raise
            except Exception as exc:  # noqa: BLE001 - one job must not stop the run
                log.exception("prepare failed for %s", job.id)
                report.errors.append(f"{job.company} / {job.title}: {exc.__class__.__name__}: {exc}")
                report.counters["failed"] = report.counters.get("failed", 0) + 1

    def _drain_pending(self, report: RunReport) -> None:
        """Submit applications the tracker already holds.

        A queued row keeps its validated resume and apply URL; when the fill
        path improves (new field aliases, banner handling), those applications
        can be attempted without rediscovering or rebuilding anything.
        """

        queued = {
            "requires_manual_submission",
            "requires_candidate_input",
            "ready_to_apply",
            "submission_unverified",
        }
        jobs = {j.id: j for j in self.db.active_jobs(limit=1000)}
        rows = [r for r in self.db.applications() if r["status"] in queued]
        report.counters["queue_drained"] = len(rows)
        for row in rows:
            job = jobs.get(row["job_id"])
            if job is None:
                report.warnings.append(f"{row['company']} / {row['title']}: queued job is no longer cached")
                continue
            pdf, resume_id = self._resume_for(row)
            if pdf is None:
                report.warnings.append(f"{job.company} / {job.title}: no resume on disk, skipped")
                continue
            prepared = prepare(
                job,
                resume_pdf=pdf,
                resume_audit=None,
                answers=[a for a in self.kb.screening if a.verified],
                cover_letter=cover_letter_for(job, self.kb),
                authorization=self.authorization,
                execution_mode=self.mode,
                contact=self.kb.contact,
            )
            app_id = row["id"]
            if not prepared.auto_submit_permitted:
                self.db.transition_application(app_id, "requires_manual_submission", detail="; ".join(prepared.blocking[:3]))
                report.counters["requires_manual_submission"] = report.counters.get("requires_manual_submission", 0) + 1
                self._record_report_row(report, job, None, None, "requires_manual_submission", resume_id)
                continue
            self.db.transition_application(app_id, "applying", detail="queued submission retry")
            result = self._submit(prepared, report)
            record_result(self.db, app_id, result, audit=None)
            report.counters[result.status] = report.counters.get(result.status, 0) + 1
            self._record_report_row(report, job, None, None, result.status, resume_id, result.confirmation_ref)
            if self._budget_exceeded(report):
                report.warnings.append("runtime/call budget reached; remaining queue left for the next run")
                break

    def _resume_for(self, row: dict[str, Any]) -> tuple[Path | None, str | None]:
        if not row.get("resume_version_id"):
            return None, None
        with self.db.conn() as conn:
            found = conn.execute(
                "SELECT pdf_path FROM resume_versions WHERE id=?", (row["resume_version_id"],)
            ).fetchone()
        if found is None:
            return None, None
        path = Path(found["pdf_path"])
        return (path if path.exists() else None), row["resume_version_id"]

    def _submit(self, prepared: Any, report: RunReport) -> Any:
        access = None
        if self.options.chrome_mode != "off":
            try:
                from .chrome import chrome_access

                access = chrome_access(mode=self.options.chrome_mode)
            except (FileNotFoundError, RuntimeError) as exc:
                report.warnings.append(f"submission without Chrome session: {exc}")
        return submit_with_browser(prepared, headless=not self.options.show_browser, access=access)

    def _budget_exceeded(self, report: RunReport) -> bool:
        elapsed = time.monotonic() - self._started_monotonic
        return elapsed > self.settings.preferences.max_runtime_seconds

    def _prepare_one(self, job: JobPosting, match: MatchResult, report: RunReport) -> None:
        self.db.upsert_job(job)
        app_id = self.db.create_application(job, match, None, self.mode)
        selection, achievements = select(job, self.kb, match=match)
        doc = build_resume_doc(job, self.kb, selection, target_role=job.title)
        ctx = ats_mod.ATSContext(job=job, kb=self.kb, scoring=self.settings.scoring)
        ats_before = ats_mod.score_doc(doc, ctx)

        out_dir, stem = compile_mod.output_paths(job.id, job.title, job.company)
        audit = ResumeAudit(
            job_id=job.id,
            company=job.company,
            target_role=job.title,
            knowledge_base_version=self.kb.version,
            selected_achievement_ids=[a.id for a in achievements],
            ats_before=ats_before.total,
            selection_explanation=selection.explanation,
            keyword_additions=selection.keyword_additions,
        )

        best = None
        iterations = 0
        max_iter = self.settings.preferences.max_resume_optimisation_iterations
        extra_keywords: list[str] = []
        while iterations < max_iter:
            iterations += 1
            if extra_keywords:
                selection, achievements = select(job, self.kb, match=match, extra_keywords=extra_keywords)
                doc = build_resume_doc(job, self.kb, selection, target_role=job.title)
            tex = latex_mod.render_tex(doc, font_dir=compile_mod.FONT_DIR)
            compiled = compile_mod.compile_tex(tex, out_dir, stem)
            validation = validate_mod.validate_pdf(compiled.pdf_path, expected=doc)
            pdf_text = validate_mod.extract_text(compiled.pdf_path)
            score = ats_mod.score_doc(doc, ctx, pdf_text=pdf_text, validation_ok=validation.passed)
            candidate = (score, compiled, validation, doc, selection, achievements)
            if best is None or score.total > best[0].total:
                best = candidate
            if not validation.passed:
                report.warnings.append(
                    f"{job.company}: resume validation failed ({'; '.join(validation.failures[:3])})"
                )
                break
            if score.total >= self.settings.preferences.target_estimated_ats_score:
                break
            additions = ats_mod.suggest_keyword_additions(score, self.kb)
            new = [k for k in additions if k not in extra_keywords]
            if not new:
                break
            extra_keywords.extend(new)
            audit.keyword_additions = sorted(set(audit.keyword_additions + new))

        if best is None:
            self.db.transition_application(app_id, "failed", detail="resume generation failed")
            report.counters["failed"] = report.counters.get("failed", 0) + 1
            return

        score, compiled, validation, doc, selection, achievements = best
        audit.ats_after = score.total
        target = self.settings.preferences.target_estimated_ats_score
        if audit.ats_before is not None and abs(score.total - audit.ats_before) < 0.05 and iterations > 1:
            report.notes.append(
                f"{job.company} / {job.title}: selection was already optimal for the evidenced keyword set; "
                "no further evidence-backed change was available (no fabrication)."
            )
        if score.total < target:
            gaps = "; ".join(score.missing_required[:6]) or "none"
            report.notes.append(
                f"{job.company} / {job.title}: estimated ATS {score.total} below the {target} target — "
                f"remaining gap is not evidenced in the knowledge base ({gaps}); nothing was fabricated."
            )
        audit.iterations = iterations
        audit.validation = validation
        audit.pages = getattr(validation, "page_count", None)
        audit.pdf_sha256 = compiled.pdf_sha256
        audit.pdf_path = str(compiled.pdf_path)
        audit.tex_path = str(compiled.tex_path)
        audit.selected_achievement_ids = [a.id for a in achievements]
        report.counters["resumes_generated"] = report.counters.get("resumes_generated", 0) + 1
        report.approved_achievements_used = sorted({*report.approved_achievements_used, *(a.id for a in achievements)})

        resume_id = f"{job.id}:{compiled.pdf_sha256[:10]}"
        self.db.save_resume_version(resume_id, audit, match.role_family)
        self.db.transition_application(
            app_id,
            "resume_generated",
            resume_version_id=resume_id,
            ats_before=audit.ats_before,
            ats_after=audit.ats_after,
        )

        if not validation.passed:
            self.db.transition_application(app_id, "requires_candidate_input", detail="; ".join(validation.failures[:3]))
            report.counters["requires_candidate_input"] = report.counters.get("requires_candidate_input", 0) + 1
            self._record_report_row(report, job, match, audit, "requires_candidate_input", resume_id)
            return

        prepared = prepare(
            job,
            resume_pdf=compiled.pdf_path,
            resume_audit=audit,
            answers=[a for a in self.kb.screening if a.verified],
            cover_letter=cover_letter_for(job, self.kb),
            authorization=self.authorization,
            execution_mode=self.mode,
            contact=self.kb.contact,
        )
        report.counters["prepared"] = report.counters.get("prepared", 0) + 1

        if self.options.dry_run:
            self.db.transition_application(app_id, "ready_to_apply", detail="dry-run")
        elif self.options.assist and self.assist_policy.allows(job.source):
            from .assist import assist as run_assist
            from .assist import record_assist_result

            self.db.transition_application(app_id, "applying", detail="assisted apply")
            outcome = run_assist(
                prepared,
                policy=self.assist_policy,
                wait_seconds=self.options.assist_wait_seconds,
                # --assist is an explicit opt-in to a visible, human-clicked submit.
                headless=False,
            )
            record_assist_result(self.db, app_id, outcome, job_id=job.id)
            report.counters[outcome.status] = report.counters.get(outcome.status, 0) + 1
            report.notes.append(f"{job.company} / {job.title}: assist → {outcome.status} ({outcome.reason})")
            self._record_report_row(report, job, match, audit, outcome.status, resume_id)
            return
        elif prepared.auto_submit_permitted:
            self.db.transition_application(app_id, "applying", detail="browser submission")
            from .assist import assist_policy
            from .chrome import chrome_access

            access = None
            if self.options.chrome_mode != "off":
                try:
                    access = chrome_access(mode=self.options.chrome_mode)
                except (FileNotFoundError, RuntimeError) as exc:
                    report.warnings.append(f"submission without Chrome session: {exc}")
            from .assist import profile_dir_for

            policy = assist_policy()
            profile = profile_dir_for(job.source, policy) if policy.browser_profile_dir else None
            result = submit_with_browser(
                prepared, profile_dir=profile, headless=not self.options.show_browser, access=access
            )
            record_result(self.db, app_id, result, match=match, audit=audit)
            report.counters[result.status] = report.counters.get(result.status, 0) + 1
            if result.status == "requires_candidate_input":
                self.db.add_pending_action("manual_field", job.id, app_id, result.reason, {"url": job.apply_url})
            self._record_report_row(report, job, match, audit, result.status, resume_id, result.confirmation_ref)
            return
        else:
            self.db.transition_application(app_id, "requires_manual_submission", detail="; ".join(prepared.blocking[:4]))
            report.counters["requires_manual_submission"] = report.counters.get("requires_manual_submission", 0) + 1
            self.db.add_pending_action(
                "manual_submission",
                job.id,
                app_id,
                "Application prepared; submit manually (platform policy or missing authorisation).",
                {"url": job.apply_url, "resume": str(compiled.pdf_path), "blocking": prepared.blocking},
            )
        self._record_report_row(report, job, match, audit, "requires_manual_submission", resume_id)

    def _record_report_row(
        self,
        report: RunReport,
        job: JobPosting,
        match: MatchResult | None,
        audit: ResumeAudit | None,
        status: str,
        resume_id: str | None,
        confirmation: str | None = None,
    ) -> None:
        # A drained queue row has no in-memory match/audit; its stored values
        # (or nothing) are what the report can honestly show.
        report.applications.append(
            {
                "company": job.company,
                "title": job.title,
                "location": job.location,
                "match_score": match.score if match else None,
                "ats_before": audit.ats_before if audit else None,
                "ats_after": audit.ats_after if audit else None,
                "projects": (", ".join(match.relevant_project_ids[:3]) or "—") if match else "—",
                "status": status,
                "apply_url": job.apply_url,
                "resume_path": audit.pdf_path if audit else None,
                "confirmation_ref": confirmation,
                "resume_id": resume_id,
            }
        )

    def _tailor_for_url(self, url: str, report: RunReport) -> None:
        """Generate a tailored resume for an arbitrary job URL (manual flow)."""

        from .adapters import ADAPTERS
        from .adapters.base import board_from_url
        from .http import HttpClient

        mapped = board_from_url(url)
        job: JobPosting | None = None
        if mapped and mapped[0] in ADAPTERS:
            client = HttpClient()
            try:
                found = ADAPTERS[mapped[0]].list_jobs(client, mapped[1])
            finally:
                client.close()
            job = next((j for j in found if url in (j.source_url, j.apply_url)), found[0] if found else None)
        if job is None:
            raise RuntimeError(f"could not resolve a live posting for {url}; paste the JD into profile/ instead")
        self.db.upsert_job(job)
        match = match_job(job, self.kb, self.settings.scoring)
        self.db.save_match(match)
        report.notes.append(f"tailoring for {job.company} / {job.title} (match {match.score})")
        self._prepare_one(job, match, report)
        self.state.counters["tailored"] = job.id

    def _monitor_email(self, report: RunReport) -> None:
        try:
            from .emails import monitor

            events = monitor(self.db)
            report.counters["email_events"] = len(events)
        except Exception as exc:  # noqa: BLE001 - optional integration
            report.warnings.append(f"email monitoring skipped: {exc}")

    def _finish(self, report: RunReport, state: str, *, persist_run: bool = True) -> None:
        report.finished_at = utcnow()
        report.counters["execution_seconds"] = report.elapsed_seconds()
        if persist_run:
            self.db.finish_run(self.state.run_id, state)
        paths = write_report(report, xlsx=False)
        report.notes.append("report: " + ", ".join(str(p) for p in paths.values()))


def run_pipeline(options: RunOptions | None = None) -> RunReport:
    return Orchestrator(options).run()
