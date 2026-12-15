# Implementation research

Recorded decisions, sources, and what was **not** adopted. Everything here was
checked while building the skill; the capability matrix in
`references/capabilities.md` reflects the conclusions.

## 1. Agent Skills specification / Pi skills

- Source: https://agentskills.io/specification and Pi `docs/skills.md`.
- Adopted: single `SKILL.md` with YAML frontmatter (`name`, `description`,
  `license`, `compatibility`, `metadata`), bundled `scripts/`, `references/`,
  `assets/`, progressive disclosure (description stays in the system prompt,
  body loads on demand).
- The skill lives at `/Users/tejas/projects/job-apply` and is surfaced to Pi via
  `~/.pi/agent/skills/job-apply` (symlink). Invocation: `/skill:job-apply …`.
- Decision: the deterministic work (discovery, scoring, LaTeX, ATS, DB, safety)
  is Python; the LLM/host agent only does semantics (JD understanding, research
  synthesis) and never emits raw LaTeX.

## 2. Public job feeds (discovery)

| Platform | Endpoint | Notes |
|---|---|---|
| Greenhouse | `https://boards-api.greenhouse.io/v1/boards/{token}/jobs?content=true` | public, unauthenticated; 429s under load → exponential backoff implemented |
| Lever | `https://api.lever.co/v0/postings/{token}?mode=json` | public; `categories.location`, `createdAt` epoch ms |
| Ashby | `GET https://api.ashbyhq.com/posting-api/job-board/{token}` | public; **GET**, not POST; `location` + `secondaryLocations` |
| SmartRecruiters | `https://api.smartrecruiters.com/v1/companies/{token}/postings` | public; paginated |
| Workday | `https://{tenant}.wd{n}.myworkdayjobs.com/wday/cxs/{tenant}/{site}/jobs` | undocumented CXS JSON; treated as best-effort, always manual submission |
| Generic careers page | JSON-LD `JobPosting` blocks | fallback for company pages; robots.txt honoured |

- Greenhouse submission is employer-side only (Basic Auth job board key). There
  is no candidate-facing submission API → browser form + policy gate.
- Decision: discovery adapters never submit; `Adapter.automated_submission_permitted`
  is `False` for every adapter and asserted in tests.

## 3. Platform automation policies

| Platform | Policy position | Implemented behaviour |
|---|---|---|
| LinkedIn | User Agreement prohibits third-party scraping/automation | manual only; never fetched |
| Indeed | Terms prohibit automated access; API is employer-only | manual only |
| Naukri | Terms prohibit automation; Naukri itself has an "AI apply" feature | manual only |
| Greenhouse/Lever/Ashby/SmartRecruiters | Board data public; candidate-facing forms have their own terms | discovery allowed, submission requires explicit per-platform authorisation file |
| Workday | Requires account, ToS ambiguous | manual only |
| Generic company pages | robots.txt + per-site terms | discovery only, manual submission |

- Decision: `config/platforms.yaml` stores `automated_submission_permitted`,
  `manual_submission_required`, `policy_verified_on`, and an `official_docs` URL
  per platform. `job_apply/apply.py::decide_mode` refuses automation when the
  platform is not explicitly authorised **and** policy-approved.

## 4. Résumé generation

- Source: original `CV - Tejas Abhuday Pandey (2)(3).pdf` (1 page, US Letter
  612×792pt, 36pt side margins, Calibri/Carlito, name ~26.8pt bold centred,
  contact row ~10.1pt with `|` separators, section headings over a 0.4pt rule,
  bullets indented ~35pt).
- Adopted: hand-written LaTeX template reproducing those measurements
  (`assets/templates/master_resume.tex.j2`), Jinja2 for data insertion,
  Tectonic for compilation (self-contained XeTeX engine, no shell escape).
- Rejected PyLaTeX: it reflows layout, making faithful reproduction harder.
- Rejected LLM-authored LaTeX: non-deterministic, injection-prone, hard to
  validate. The template is the only source of layout.
- Font: Carlito (metric-compatible Calibri clone) fetched from
  `fonts.gstatic.com` by `scripts/setup.py`; bundled per compile so builds are
  self-contained and offline after the first Tectonic run.
- Escaping: `job_apply.safety.latex_escape` maps `\ & % $ # _ { } ~ ^` and
  normalises unicode dashes/quotes; `assert_safe_tex_fragment` rejects
  `\input`, `\write18`, `\openout`, `\catcode`, `\directlua`, `\usepackage`,
  `\def`, `\special`, … as defence in depth.
- Verification: every résumé is compiled, parsed with PyMuPDF, and checked for
  page count, contact fields, dates, headings, glyph replacement characters,
  and confidentiality leaks before it can be attached to an application.

## 5. ATS evaluation

- Public ATS parsing behaviour (Greenhouse/Lever/Ashby help docs, community
  write-ups) is heuristic; no vendor exposes a scoring API. Therefore the score
  is an **internal estimate** with published weights and matched/missing terms.
- Adopted: deterministic component model (required keywords 30, relevant
  experience 25, semantic 15, preferred keywords 10, project relevance 10,
  parsing/formatting 10) computed on the extracted PDF text, with per-component
  explanation and a "not an employer ATS score" label in every report.
- Rejected: hidden keyword stuffing, white text, repeated keywords — they break
  the honesty rules and are detected by confidentiality/validation checks.

## 6. Browser automation and auth

- Playwright `browser.new_context(storage_state=…)` to reuse the user's existing
  session; `launch_persistent_context` documented as the alternative. Auth state
  files are written under `private/auth/` (git-ignored, 0700) and treated like
  passwords.
- Decision: no fingerprint spoofing, no stealth plugins, no proxy rotation, no
  CAPTCHA solving. `_needs_human()` detects captcha/MFA/login markers and stops
  with `requires_candidate_input`.
- Confirmation detection is textual + URL-based; absent evidence the status is
  `submission_unverified`, never `applied`.

## 7. Email monitoring

- Gmail API `users.messages.list` + `get` with scope
  `https://www.googleapis.com/auth/gmail.readonly` (least privilege), OAuth
  desktop flow, token in `private/auth/gmail_token.json`.
- Decision: read-only, recruitment-classification only, drafts prepared as text;
  the skill never sends mail.

## 8. Open-source projects reviewed

| Project | What was useful | What was not adopted |
|---|---|---|
| damienwin/resume-builder | résumé data model ideas, section ordering | its generic template (does not preserve the original CV layout) |
| ashrith01/applytex | LaTeX résumé + per-application tailoring flow | hard-coded personal data, no validation/confidentiality layer |
| Phoenix-tear/Jobhunt | scraping breadth (LinkedIn/Naukri style sources) | sources that violate platform terms |
| ledq/resumery | PDF text extraction + keyword scoring | opaque scoring weights, no evidence grounding |
| artbyjazi/simply-apply | end-to-end form-filling UX | auto-submission defaults unsafe for these platforms |

No third-party code was copied; licences and maintenance status were checked and
the implementations here are independent, with tests.

## 9. Why personal API keys do not unlock LinkedIn / Naukri / Indeed

- LinkedIn retired its public job-seeker/apply API in 2015; "Apply Connect" is an
  ATS-vendor ↔ LinkedIn integration, employer side. A member OAuth token grants
  profile/social scopes, not an apply endpoint, and the User Agreement separately
  bans bots/automated means.
- Naukri exposes no public apply API and sells its own auto-apply agent (NEO);
  third-party automation is not authorised by its terms.
- Indeed's APIs are for job distribution (publisher/sync) and official vendor
  integrations for Indeed Apply.
- Therefore the only honest capability is assisted prefill with a human click,
  which is what `job_apply/assist.py` implements (opt-in, visible, never
  submitting, risk acknowledgement required).

## 10. Known limitations (deliberate)

- No scripted search API key → discovery relies on public ATS feeds + HN +
  agent-driven web search; `--job-urls` exists for that path.
- Workday CXS is undocumented and can change; failures degrade to warnings.
- ATS target of 90 is not reachable when the JD asks for genuinely unevidenced
  technologies; the run reports the gap instead of fabricating coverage.
- Submission automation is intentionally off by default and only supports
  simple candidate-facing forms; complex multi-step portals stay manual.
