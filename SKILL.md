---
name: job-apply
description: Evidence-grounded autonomous job-application agent for Tejas Abhuday Pandey (India, AI/SDE/software engineer roles, 0-3 years). Discovers live postings, scores matches, tailors a one-page LaTeX resume modelled on the original CV, estimates ATS compatibility, prepares and (only where authorised) submits applications, and reports everything. Use for /job-apply, job search, applying to roles, resume tailoring, or application tracking.
license: MIT
compatibility: macOS/Linux, Python 3.11+, tectonic, optional Playwright Chromium
metadata:
  version: "1.0.0"
  owner: tejas
  root: /Users/tejas/projects/job-apply
---

# job-apply

Local-first recruitment agent. Every claim it writes comes from an approved achievement record; nothing is invented, no CAPTCHA/MFA is bypassed, and automated submission only happens where the platform permits it **and** a per-platform authorisation file exists.

All paths are relative to this skill directory. The Python entry point is the installed console script `job-apply` (or `python -m job_apply.cli`); the virtualenv lives in `.venv/`.

## Before you run

1. `job-apply doctor` — verifies tectonic, PyMuPDF, Playwright, database and config. Fix anything it reports.
2. `job-apply --status` — shows tracked applications.
3. Read `references/capabilities.md` before promising the user a platform integration.

## Invocation map

| User asks | Command |
|---|---|
| `/job-apply` | `job-apply` (uses config: review mode, 25 applications max) |
| `/job-apply --count 10` | `job-apply --count 10` |
| `--role ai-engineer` / `sde` / `software-engineer` / `backend` / `fullstack` / `platform` | filters by role family |
| `--location Pune` / `--remote` | location filters |
| `--company stripe` / `--platform lever` | narrows discovery |
| `--discover-only` | discovery + verification only |
| `--dry-run` | prepare everything, submit nothing |
| `--review` / `--autonomous` | override `execution_mode` for one run |
| `--reuse-cache` | skip network discovery, reuse cached jobs |
| `--job-urls a,b` or `--job-urls urls.txt` | feed externally found postings into the pipeline |
| `--boards greenhouse:razorpay,lever:cred` | extra ATS boards |
| `--status` / `--pending` / `--report` / `--follow-up` | tracking views |
| `--profile-sync` | re-read `profile/` + configured sources |
| `--review-achievements` | print the approval queue |
| `--review-achievements --decisions d.json` | apply approval decisions |
| `--tailor-resume JOB_URL` | one-off tailored resume for any live URL |
| `--assist-login linkedin` | one-time visible login into the persistent browser profile |
| `--assist` | prefill LinkedIn/Naukri/Indeed in a visible browser; **you** click submit |
| `--assist-wait 300` | seconds the assisted window stays open |
| `--setup` / `--setup-email` | fonts+config bootstrap / Gmail OAuth |
| `--json` | machine-readable run summary |

## Run flow (what the skill does)

1. **Profile sync** — reads `profile/*.json`, hashes sources, records what changed. Never scans the whole filesystem or private employer repos.
2. **Discovery** — public ATS feeds (Greenhouse, Lever, Ashby, SmartRecruiters, Workday), optional search provider, HN hiring threads, company careers pages. India-only, posting age window from config, deduplicated by content fingerprint. The agent should also run its own web search with `job_apply.adapters.search.search_queries()` and pass found URLs via `--job-urls`.
3. **Matching** — weighted hybrid score (skills 30 / experience 25 / role 20 / semantic 10 / seniority 10 / location 5). Eligibility (geography, role family, seniority) is separate from the score. Default apply threshold 75.
4. **Tailoring** — deterministic LaTeX render from the original-CV-derived template, most relevant approved achievements selected, per-role variant naming, ≤3 optimisation passes.
5. **ATS estimate** — explainable internal heuristic (required keywords 30 / experience 25 / semantic 15 / preferred 10 / projects 10 / parsing 10). It is labelled an estimate, never an employer score.
6. **Validation** — compile, page count, extracted text, contact info, dates, headings, confidentiality scan. A failing resume is never uploaded.
7. **Preparation/submission** — application package written to `output/applications/<job>/`; browser submission only for authorised platforms, otherwise queued as `requires_manual_submission` with the apply URL.
8. **Reporting** — Markdown + JSON + CSV in `output/reports/`, plus follow-up drafts and optional Gmail monitoring.

## Guardrails (non-negotiable)

- Never invent experience, metrics, employers, dates, skills, or clearance.
- Never send a résumé containing a term from `job_apply.safety.CONFIDENTIAL_TERMS`.
- Never claim a submission succeeded without confirmation evidence; unverified submissions are recorded as `submission_unverified`.
- Never bypass CAPTCHA, MFA, login walls, or platform automation policies. LinkedIn, Indeed, Naukri are manual-only.
- `--assist` never submits: it prefills a visible browser and stops at a highlighted submit button. Recording `applied` requires confirmation text observed after the human click. Assist is not an automation authorisation and does not touch `private/auth/submission_authorization.yaml`.
- Never auto-send recruiter emails; drafts go to `output/applications/<job>/follow_up.txt`.
- Missing personal facts stay `null` in `config/preferences.yaml`; ask the user only for those, disclosure approvals, or credentials.

## Where things live

- `config/` — preferences, discovery, scoring, platforms (all operator-editable).
- `profile/` — the living knowledge base (candidate, achievements, evidence, projects, screening answers). Private, git-ignored.
- `assets/templates/master_resume.tex.j2` — CV-faithful LaTeX template.
- `output/` — generated résumés, application packages, reports.
- `references/` — research notes, capability matrix, data model.
- `private/auth/` — browser storage state and the submission authorisation file. Treat as passwords.

## After a run

Report honestly: discovered / evaluated / matched counts, per-application match and estimated ATS, what is queued for manual submission, and which requirements are genuinely unevidenced. Point the user at the newest `output/reports/report-*.md`.
