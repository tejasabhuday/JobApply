# Capability matrix

**Supported** = implemented and tested here. **Restricted** = technically
possible but blocked by platform policy or safety rules. **Not implemented** =
out of scope for v1.0.0.

## Job discovery

| Platform | Status | How |
|---|---|---|
| Greenhouse | Supported | public board API, India filter, age window, dedupe |
| Lever | Supported | public postings API |
| Ashby | Supported | public posting API (GET) |
| SmartRecruiters | Supported | public postings API |
| Workday | Supported (best effort) | undocumented CXS JSON; failures are warnings |
| Company careers pages | Supported | JSON-LD `JobPosting` + robots.txt check |
| Hacker News "who is hiring" | Supported | Algolia search, India-filtered |
| LinkedIn | Restricted | manual, or *assisted prefill* (`--assist`); never submits; User Agreement bans automated means |
| Indeed | Restricted | manual, or assisted prefill; Terms reserve Indeed Apply automation to official vendors |
| Naukri | Restricted | manual, or assisted prefill; third-party auto-apply not authorised (Naukri sells its own NEO agent) |
| Instahyre / Cutshort / Wellfound / Hirist / Foundit / Glassdoor / Unstop | Not implemented as scrapers | use agent web search + `--job-urls` |

## Matching & scoring

| Capability | Status |
|---|---|
| Weighted hybrid score with configurable weights | Supported |
| Hard eligibility gates (geography, role family, seniority, non-engineering titles) | Supported |
| Internship vs full-time separation (internships never presented as professional years) | Supported |
| Requirement extraction (required vs preferred sections) | Supported |
| Deterministic semantic similarity (chunk-level TF-IDF, scaled) | Supported |
| Optional local embedding model | Not implemented (TF-IDF is the deterministic default; pluggable later) |

## Résumé

| Capability | Status |
|---|---|
| Original-CV-faithful LaTeX template | Supported |
| One-page enforcement + validation before upload | Supported |
| Role variants (AI / SDE / Software / Backend-Platform) | Supported (`resume-variants`) |
| Job-specific achievement selection with evidence IDs | Supported |
| ATS estimate with explanations | Supported |
| Multi-page résumés | Restricted (rejected by validation) |
| Fabricated or unapproved claims | Restricted (blocked at generation and validation) |

## Applications

| Capability | Status |
|---|---|
| Prepare package (résumé, cover letter, answers) per job | Supported |
| Manual queue with apply URL + pending action | Supported |
| Browser form fill + submit for authorised simple ATS forms | Supported (default off) |
| Greenhouse/Lever/Ashby submission APIs | Restricted (employer-side credentials only) |
| Workday/SmartRecruiters/multi-step portals | Restricted (manual) |
| CAPTCHA / MFA / login wall bypass | Restricted (never) |
| Auto-send recruiter email or follow-ups | Restricted (drafts only) |
| Assisted prefill on LinkedIn/Naukri/Indeed (human clicks submit) | Supported (`--assist`, opt-in + risk acknowledgement) |
| Assessments / interviews on the candidate's behalf | Restricted (never) |

## Tracking & reporting

| Capability | Status |
|---|---|
| SQLite tracker with full status lifecycle, events, resume audits | Supported |
| Duplicate prevention + crash reconciliation | Supported |
| Markdown / JSON / CSV reports; optional XLSX | Supported |
| Gmail recruitment monitoring (read-only, optional OAuth) | Supported |
| Follow-up draft generation | Supported |
| Outcome-based learning from rejections | Not implemented (needs longitudinal data + explicit review) |

## Security

| Capability | Status |
|---|---|
| LaTeX injection escaping + primitive denylist | Supported |
| Prompt-injection detection in job descriptions (untrusted input) | Supported |
| Confidentiality denylist + approval workflow per achievement | Supported |
| Secret scanning test over the repo | Supported |
| SSRF guards (private hosts, IPv4, metadata endpoints) | Supported |
| Encrypted credential storage | Partial: OS keyring supported, browser state on disk 0600 under `private/auth/` (git-ignored) |
