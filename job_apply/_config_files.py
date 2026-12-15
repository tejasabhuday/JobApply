"""Config files: user-editable preferences, platform policy registry, scoring."""

from __future__ import annotations

import pathlib

ROOT = pathlib.Path(__file__).resolve().parent.parent
CONFIG = ROOT / "config"
CONFIG.mkdir(exist_ok=True)

PREFERENCES = """\
# Job-search preferences. Everything here is a default you can override per run.
country: India
role_families:
  - ai_engineering
  - sde
  - software_engineering
role_titles:
  - AI Engineer
  - Software Development Engineer
  - Software Engineer
locations:
  - Bengaluru
  - Hyderabad
  - Gurugram
  - Noida
  - Delhi NCR
  - Pune
  - Mumbai
  - Chennai
  - Remote India
experience_years_min: 0
experience_years_preferred_max: 3
applications_per_run: 25
minimum_job_match_score: 75
preferred_posting_age_days: 7
maximum_posting_age_days: 30
target_estimated_ats_score: 90
max_resume_optimisation_iterations: 3
execution_mode: review          # discovery | review | autonomous
allow_remote_india: true
max_search_requests: 120
max_runtime_seconds: 5400
max_application_attempts: 40
request_timeout_seconds: 20
per_host_min_interval_seconds: 0.8
retry_limit: 5
checkpoint_interval_seconds: 60
# Facts the candidate has NOT provided stay null. The agent never guesses these.
minimum_ctc_lpa: null
current_ctc_lpa: null
expected_ctc_lpa: null
notice_period_days: null
willing_to_relocate: null
"""

DISCOVERY = """\
# Bootstrap seeds only — every run expands these from search results, HN hiring
# threads and company career pages. Format: "<platform>:<token>".
board_seeds:
  - greenhouse:groww
  - greenhouse:druva
  - greenhouse:twilio
  - greenhouse:databricks
  - greenhouse:gitlab
  - greenhouse:stripe
  - lever:cred
  - lever:meesho
  - ashby:supabase
  - ashby:zapier
  - ashby:notion
hn_hiring_enabled: true
generic_careers_enabled: true
max_jobs_per_board: 200
max_concurrent_requests: 6
"""

SCORING = """\
match:
  technical_skills: 0.30
  relevant_experience: 0.25
  role_alignment: 0.20
  semantic_similarity: 0.10
  seniority_compatibility: 0.10
  location_compatibility: 0.05
ats:
  required_keywords: 0.30
  relevant_experience: 0.25
  semantic_relevance: 0.15
  preferred_keywords: 0.10
  project_relevance: 0.10
  parsing_formatting: 0.10
thresholds:
  exceptional: 90
  excellent: 85
  strong: 75
  review: 65
  minimum_apply: 75
  target_ats: 90
# Only technically accurate equivalences. Used for matching, never to invent skills.
skill_synonyms:
  "LLM": ["large language model", "generative ai", "genai"]
  "REST APIs": ["rest api", "http api", "restful"]
  "CI/CD": ["continuous integration", "continuous delivery", "github actions"]
  "Kubernetes": ["k8s"]
  "Docker": ["containers", "containerisation", "containerization"]
  "Speech-to-text": ["stt", "asr", "speech recognition"]
  "Text-to-speech": ["tts", "speech synthesis"]
  "Microsoft Teams": ["teams"]
  "PyTorch": ["torch"]
  "Observability": ["monitoring", "tracing", "opentelemetry"]
  "Microservices": ["service oriented architecture", "soa"]
  "OAuth": ["oauth2", "oidc", "openid connect", "sso"]
  "PostgreSQL": ["postgres"]
  "JavaScript": ["js"]
  "TypeScript": ["ts"]
  "Spring Boot": ["springboot", "spring"]
  "Python": ["py"]
role_family_keywords:
  ai_engineering: ["llm", "generative ai", "machine learning", "voice ai", "agentic", "applied ai"]
  sde: ["software development engineer", "sde"]
  software_engineering: ["software engineer", "software developer", "member of technical staff"]
  backend: ["backend", "back-end", "api", "microservices"]
  fullstack: ["full stack", "fullstack", "frontend"]
  platform: ["platform", "infrastructure", "devops", "sre"]
"""

PLATFORMS = """\
# Policy registry. Verified 2026-12-08 against the official documents listed in
# references/platform_policies.md. Update `policy_verified_on` when re-checked.
platforms:
  - platform: greenhouse
    discovery_supported: true
    public_job_api: true
    auth_required: false
    browser_access_permitted: true
    application_preparation_supported: true
    automated_submission_permitted: false
    manual_submission_required: true
    official_docs: https://docs.greenhouse.io/job-board.html
    policy_verified_on: "2026-12-08"
    rate_limit: "public board API; be polite (<=1 req/s)"
    adapter_status: implemented
    notes: "List/job endpoints public. POST /jobs/{id} requires a Basic Auth job board API key (employer side)."
  - platform: lever
    discovery_supported: true
    public_job_api: true
    auth_required: false
    browser_access_permitted: true
    application_preparation_supported: true
    automated_submission_permitted: false
    manual_submission_required: true
    official_docs: https://github.com/lever/postings-api
    policy_verified_on: "2026-12-08"
    rate_limit: "100 postings per page; paginate with skip/limit"
    adapter_status: implemented
    notes: "Read-only postings API. Applying via API needs a company-issued key."
  - platform: ashby
    discovery_supported: true
    public_job_api: true
    auth_required: false
    browser_access_permitted: true
    application_preparation_supported: true
    automated_submission_permitted: false
    manual_submission_required: true
    official_docs: https://developers.ashbyhq.com/docs/public-job-posting-api
    policy_verified_on: "2026-12-08"
    rate_limit: "no pagination, one request per board"
    adapter_status: implemented
    notes: "Public posting API only; submission endpoints are authenticated employer APIs."
  - platform: smartrecruiters
    discovery_supported: true
    public_job_api: true
    auth_required: false
    browser_access_permitted: true
    application_preparation_supported: true
    automated_submission_permitted: false
    manual_submission_required: true
    official_docs: https://developers.smartrecruiters.com/
    policy_verified_on: "2026-12-08"
    rate_limit: "100 postings per page"
    adapter_status: implemented
    notes: "Postings API is public; applying is candidate-facing."
  - platform: workday
    discovery_supported: false
    public_job_api: false
    auth_required: true
    browser_access_permitted: true
    application_preparation_supported: true
    automated_submission_permitted: false
    manual_submission_required: true
    official_docs: https://www.workday.com/
    policy_verified_on: "2026-12-08"
    rate_limit: "undocumented tenant CXS endpoint; often bot-protected"
    adapter_status: manual_only
    notes: "CXS endpoint is undocumented and frequently blocked; adapter returns nothing rather than evading protection."
  - platform: workable
    discovery_supported: false
    public_job_api: false
    auth_required: false
    browser_access_permitted: true
    application_preparation_supported: true
    automated_submission_permitted: false
    manual_submission_required: true
    official_docs: https://workable.com/
    policy_verified_on: "2026-12-08"
    rate_limit: "account widget API redirects to Cloudflare challenge"
    adapter_status: unsupported
    notes: "Widget endpoint blocked from non-browser clients; discovered jobs are queued for manual submission."
  - platform: linkedin
    discovery_supported: false
    public_job_api: false
    auth_required: true
    browser_access_permitted: false
    application_preparation_supported: true
    automated_submission_permitted: false
    manual_submission_required: true
    official_docs: https://www.linkedin.com/help/linkedin/answer/a1341387
    policy_verified_on: "2026-12-08"
    rate_limit: n/a
    adapter_status: manual_only
    notes: "User Agreement prohibits unauthorised automation/bots/AI agents. Search-engine-indexed listings only; apply manually."
  - platform: indeed
    discovery_supported: false
    public_job_api: false
    auth_required: true
    browser_access_permitted: false
    application_preparation_supported: true
    automated_submission_permitted: false
    manual_submission_required: true
    official_docs: https://in.indeed.com/legal
    policy_verified_on: "2026-12-08"
    rate_limit: n/a
    adapter_status: manual_only
    notes: "Terms prohibit automating the Indeed Apply process outside official vendor integrations."
  - platform: naukri
    discovery_supported: false
    public_job_api: false
    auth_required: true
    browser_access_permitted: false
    application_preparation_supported: true
    automated_submission_permitted: false
    manual_submission_required: true
    official_docs: https://www.naukri.com/naukri360/neo-auto-apply-job-agent
    policy_verified_on: "2026-12-08"
    rate_limit: n/a
    adapter_status: manual_only
    notes: "Naukri sells its own auto-apply agent (NEO); third-party automation is not authorised. Queue for manual apply."
  - platform: generic
    discovery_supported: true
    public_job_api: false
    auth_required: false
    browser_access_permitted: true
    application_preparation_supported: true
    automated_submission_permitted: false
    manual_submission_required: true
    official_docs: https://schema.org/JobPosting
    policy_verified_on: "2026-12-08"
    rate_limit: "robots.txt enforced"
    adapter_status: implemented
    notes: "JSON-LD JobPosting extraction from official company career pages, robots.txt permitting."
"""

SOURCES = """\
# Allowlist of career sources. Nothing outside this list is ever read.
# Paths are absolute or relative to the skill root. Add your own sources here.
sources:
  - id: cv-pdf
    type: resume_pdf
    path: ~/Downloads/CV - Tejas Abhuday Pandey (2).pdf
    classification: public
    confidentiality: public
    auto_approve_disclosure: true
    notes: "Original single-page resume. Layout reference for the LaTeX template."
  - id: ppm-work-report
    type: work_report
    path: ~/PPM-2026-Work-Report.md
    classification: professional
    confidentiality: internal
    auto_approve_disclosure: false
    notes: "Philips internal performance report. Default: confidential, never disclosed verbatim."
  - id: github-public
    type: github_repo
    repo: TejasAbhuday12
    classification: personal
    confidentiality: public
    auto_approve_disclosure: false
    notes: "Public GitHub repos only. Requires GITHUB_TOKEN to enumerate."
deny_globs:
  - "**/.env"
  - "**/secrets/**"
  - "**/*.pem"
  - "**/*.key"
  - "**/node_modules/**"
  - "**/.git/objects/**"
"""

ENV_EXAMPLE = """\
# Copy to .env and fill in only what you actually use. Nothing here is required
# for discovery via public ATS feeds.
# --- optional scripted search provider (Pi's own web search is used otherwise) ---
JOB_APPLY_SEARCH_PROVIDER=none          # none | serper | tavily | brave | google_cse
JOB_APPLY_SEARCH_API_KEY=
JOB_APPLY_GOOGLE_CSE_CX=
# --- public GitHub API (career profile sync) ---
GITHUB_TOKEN=
# --- runtime overrides ---
JOB_APPLY_MODE=review                    # discovery | review | autonomous
JOB_APPLY_COUNT=25
JOB_APPLY_MIN_SCORE=75
# --- Gmail monitoring (optional, OAuth installed-app flow) ---
JOB_APPLY_GMAIL_CLIENT_SECRETS=private/auth/gmail_client_secret.json
"""


ASSIST = """# Assisted apply: prefill in a VISIBLE browser, human clicks submit.
# Enabling a platform here is a risk acknowledgement (LinkedIn/Indeed/Naukri
# terms prohibit automated means). Automated submission is governed separately.
enabled: false
risk_acknowledged_by: null
risk_acknowledged_at: null
platforms:
  linkedin: false
  naukri: false
  indeed: false
  greenhouse: false
  lever: false
  ashby: false
  generic: false
browser_profile_dir: null
browser_channel: null
keep_open_seconds: 300
"""


def write_all() -> list[str]:
    written = []
    for name, content in (
        ("preferences.yaml", PREFERENCES),
        ("discovery.yaml", DISCOVERY),
        ("scoring.yaml", SCORING),
        ("platforms.yaml", PLATFORMS),
        ("approved_sources.yaml", SOURCES),
        ("assist.yaml", ASSIST),
    ):
        path = CONFIG / name
        if path.exists():
            continue
        path.write_text(content, encoding="utf-8")
        written.append(str(path))
    env = ROOT / ".env.example"
    if not env.exists():
        env.write_text(ENV_EXAMPLE, encoding="utf-8")
        written.append(str(env))
    return written


if __name__ == "__main__":
    print("\n".join(write_all()))
