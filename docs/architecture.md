# Architecture

```
                 ┌─────────────────────────────┐
   /job-apply →  │ SKILL.md (instructions)     │
                 │ host agent: research, JD    │
                 │ understanding, synthesis    │
                 └──────────────┬──────────────┘
                                │ CLI / scripts
                 ┌──────────────▼──────────────┐
                 │ job_apply.cli (Typer)       │
                 └──────────────┬──────────────┘
        ┌───────────────────────┼──────────────────────────┐
        ▼                       ▼                          ▼
  discovery.py            matching.py                resume/*
  adapters/*              select_achievements.py     latex, builder, ats,
  http.py (retries,       safety.py                  compile, validate
   budgets, robots)                                   apply.py (Playwright)
        │                       │                          │
        └───────────────┬───────┴──────────────────────────┘
                        ▼
                  db.py (SQLite WAL + FTS5)
                  migrations/001_init.sql
                        │
                        ▼
              output/reports, output/resumes, output/applications
```

## Modules

| Module | Responsibility |
|---|---|
| `paths.py` | single source of truth for private/output/data/config dirs |
| `models.py` | Pydantic schemas (JobPosting, Achievement, ResumeDoc, MatchResult, ATSScore, …) |
| `config.py` | YAML loading, validation, env overrides, submission authorisation |
| `db.py` | schema, transactions, status lifecycle, dedupe, crash recovery, FTS5 |
| `seed.py` | bootstrap knowledge base extracted from the CV + work report |
| `profile.py` | knowledge base load/validate, approvals, versioning, sync hashing |
| `safety.py` | LaTeX escaping, confidentiality denylist, prompt-injection scan, URL/SSRF guards |
| `adapters/` | one class per platform; all discovery-only |
| `discovery.py` | board expansion, freshness window, dedupe, verification |
| `matching.py` | requirement extraction, experience model, weighted score, eligibility |
| `select_achievements.py` | explainable selection of approved achievements per JD |
| `resume/` | LaTeX rendering, ATS estimate, isolated compile, PDF validation |
| `apply.py` | policy gate, package writing, Playwright form fill, submission evidence |
| `assist.py` | assisted apply: visible browser, prefill only, human submits; login window; outcome recording |
| `emails.py` | optional read-only Gmail classification, draft follow-ups |
| `report.py` | Markdown/JSON/CSV/XLSX reports |
| `orchestrator.py` | staged pipeline, cancellation, per-job error isolation |
| `sync.py` | incremental profile source sync |
| `setup.py` | fonts, config, database, profile bootstrap |

## Data flow

1. `ensure_profile()` loads `profile/*.json`, validates cross-references
   (achievement → project/evidence), and computes a content hash.
2. `discover()` builds a board set from config, extra boards and URLs; adapters
   return `JobPosting`s; India + title relevance + freshness + fingerprint
   dedupe; `verify_jobs()` re-checks liveness.
3. `match_job()` extracts JD requirements, computes six components, applies
   hard eligibility gates, returns a `MatchResult` (saved to DB).
4. `select()` chooses achievements/projects/skills, returns a `ResumeSelection`
   with an explanation and the evidence IDs used.
5. `build_resume_doc()` → `render_tex()` → `compile_tex()` →
   `validate_pdf()` → `score_doc()`. Up to 3 evidence-backed optimisation
   passes; the best validated candidate wins.
6. `prepare()` writes the application package and applies the policy gate.
   `submit_with_browser()` only runs when authorised, detects walls, and records
   `applied` only with confirmation evidence.
7. `write_report()` emits Markdown/JSON/CSV; the DB keeps the durable record.

## Assisted apply (`assist.py`)

For platforms whose terms forbid automated submission (LinkedIn, Naukri, Indeed,
most Indian portals) the honest capability is *prefill + hand-off*:

- refuses unless `config/assist.yaml` has `enabled: true`, a named
  `risk_acknowledged_by`, and that platform switched on;
- launches a **visible** browser (headless requests are refused) with the
  candidate's persistent profile, so their existing session is reused;
- fills only provable facts from `PreparedApplication.answers` and uploads the
  validated résumé; scrolls to and outlines the submit control;
- never clicks submit, never solves CAPTCHA/MFA, never stores credentials;
- waits `keep_open_seconds`, then polls **rendered** text (not HTML, which
  contains inline scripts) for confirmation; `applied` is recorded only after a
  human click produced that text, otherwise the status is
  `requires_manual_submission` with a `manual_click_submit` pending action.

## Failure handling

- **Network** — per-host min interval, request budget, retries with backoff,
  robots.txt checks. A failing board is a warning, never a crash.
- **LaTeX** — compile failures raise `CompileError`; the job is marked failed,
  the run continues. Validation failures block upload.
- **Crash** — runs are recorded in `execution_runs`; an unfinished run is
  reported by `--status`/recovery and its applications are reconciled by status.
- **Cancellation** — SIGINT raises `Cancelled`, progress is persisted, the
  report is still written.
- **Submission** — no confirmation evidence ⇒ `submission_unverified`; blocked
  forms ⇒ `requires_candidate_input` with a pending action.

## Data model

See `job_apply/migrations/001_init.sql`. Key tables: `candidate_profiles`,
`evidence_sources`, `projects`, `achievements`, `achievement_approvals`,
`skills`, `screening_answers`, `companies`, `jobs`, `job_requirements`,
`job_match_scores`, `resume_versions`, `applications`, `application_events`,
`platform_capabilities`, `pending_actions`, `email_events`, `execution_runs`,
`sync_state`.

Status lifecycle: `discovered → matched → resume_generated → ready_to_apply →
applying → applied | submission_unverified | requires_candidate_input |
requires_manual_submission | rejected | interview_scheduled → offer | withdrawn`,
plus `failed` and `duplicate`. Transitions are validated and event-logged;
confirmation fields survive subsequent transitions.

## Security posture

- No shell interpolation when compiling; fixed argv, throwaway build dir,
  `--untrusted` Tectonic mode, sanitised environment, timeout.
- Data escaping is mandatory; template fragments are additionally checked for
  dangerous primitives.
- Confidentiality is checked at generation and again at validation.
- SSRF guard refuses private hosts, raw IPv4, `file:`, `data:`, `javascript:`.
- Prompt injection: job text is clamped, stripped of control chars/comments,
  and never executed as instructions; markers are surfaced as warnings.
- Secrets: none in the repo; a test scans for API keys/private keys.
