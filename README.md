# job-apply

A local-first, evidence-grounded **job-application agent skill** for Tejas Abhuday Pandey.
It discovers live India-based AI / SDE / software-engineering roles, scores them,
tailors a one-page LaTeX résumé that reproduces the original CV's layout, estimates
ATS compatibility, prepares applications (and submits only where explicitly
authorised), then tracks and reports the outcome.

Nothing here is a mock: discovery uses real public ATS feeds, résumés are really
compiled with Tectonic and parsed with PyMuPDF, and every claim written into a
résumé is traceable to an approved achievement record.

```bash
# 1. install (macOS/Linux)
brew install tectonic          # or: cargo install tectonic
python3 -m venv .venv && .venv/bin/python -m pip install -e '.[pdf,browser,email,xlsx]'
.venv/bin/job-apply --setup    # fonts, database, config, profile seed
.venv/bin/job-apply doctor     # environment check

# 2. use
.venv/bin/job-apply                          # review mode: discover → match → tailor → queue
.venv/bin/job-apply --discover-only          # just find jobs
.venv/bin/job-apply --status                 # tracker
.venv/bin/job-apply --report                 # latest run report
.venv/bin/job-apply --tailor-resume https://boards.greenhouse.io/acme/jobs/123
```

## What makes it safe

- **Evidence grounding** — `profile/achievements.json` holds atomic claims with
  evidence IDs, verification, confidence, disclosure state and approval state.
  Only `approved` + confidentiality-cleared achievements reach a résumé.
- **Confidentiality** — a denylist of internal Philips identifiers plus pattern
  checks for internal hosts, IPs and ticket-like IDs; every generated résumé is
  scanned before it can be attached to an application.
- **No fabrication** — missing JD keywords stay missing. The report names the
  gap instead of inventing coverage, and the ATS number is labelled an internal
  estimate.
- **No bypassing** — CAPTCHA/MFA/login walls stop the run; LinkedIn, Indeed and
  Naukri are manual-only; automated submission requires a per-platform
  authorisation file **and** platform policy approval.
- **Injection handling** — job descriptions are untrusted input: they are
  scanned for prompt-injection markers, neutralised, and never interpreted as
  instructions. LaTeX data is escaped and dangerous primitives rejected.
- **Secrets** — no credentials in the repo. Browser state and the submission
  authorisation live in `private/auth/` (git-ignored); the repo has a secret
  scanner test.

## Commands

```
--count N            applications to prepare (default 25)
--role ai-engineer|sde|software-engineer|backend|fullstack|platform
--location CITY       --remote        --company NAME     --platform NAME
--discover-only  --dry-run  --review  --autonomous  --reuse-cache
--job-urls URLS       --boards greenhouse:x,lever:y
--status  --pending  --report  --follow-up
--profile-sync  --review-achievements [--decisions d.json]
--tailor-resume URL   --setup  --setup-email  --json
--assist  --assist-wait 300  --assist-login linkedin|naukri|indeed
```

## Assisted apply (LinkedIn / Naukri / Indeed)

There is no candidate-facing apply API for these platforms and their terms ban
automated submission, so personal API keys buy nothing. Instead:

1. `.venv/bin/job-apply --setup` then edit `config/assist.yaml`: set
   `enabled: true`, `risk_acknowledged_by`, `browser_profile_dir`
   (e.g. `~/.config/job-apply/chrome-profile`) and the platforms you accept.
2. `.venv/bin/job-apply --assist-login linkedin` — a real window opens; log in
   once. The session persists in `browser_profile_dir`.
3. `.venv/bin/job-apply --assist --count 10` — the agent opens each posting in a
   visible browser, prefills name/email/phone/links and uploads the tailored
   résumé, outlines the submit button, and waits. **You** click submit.
4. Outcome is recorded as `requires_manual_submission` (`manual_click_submit`
   pending action) and, only if confirmation text appears after your click,
   `applied` with `confirmation_evidence`.

Guarantees: visible browser only (headless refused), no CAPTCHA/MFA solving, no
fingerprint spoofing, no credential storage, never clicks submit.

## Layout

```
SKILL.md                     agent-facing instructions (Pi skill)
config/                      preferences, discovery, scoring, platforms
profile/                     living knowledge base (private, git-ignored)
assets/templates/            LaTeX template (original-CV measurements)
job_apply/                   package: adapters, matching, resume, apply, db, safety
database migrations          job_apply/migrations/001_init.sql
output/                      generated resumes, application packages, reports
references/                  research notes + capability matrix
scripts/                     setup, doctor, verification helpers
tests/                       121 tests incl. real LaTeX compile + mock ATS portal
docs/                        architecture and data model
```

## Documentation

- `SKILL.md` — how the agent invokes and guards the workflow.
- `docs/architecture.md` — module map, data flow, failure modes.
- `references/implementation_research.md` — sources and rejected alternatives.
- `references/capabilities.md` — supported / restricted / not implemented.

## Tests

```bash
.venv/bin/python -m pytest                 # offline suite (121 tests)
.venv/bin/python -m pytest -m network      # live ATS feed checks (needs internet)
```

## Licence

MIT. Personal data (`profile/`, `private/`, `output/`, `data/`) is not part of
the source distribution.
