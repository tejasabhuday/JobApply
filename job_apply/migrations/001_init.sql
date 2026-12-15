-- job-apply persistent store (SQLite, WAL, FTS5 keyword index)
PRAGMA journal_mode=WAL;
PRAGMA foreign_keys=ON;

CREATE TABLE IF NOT EXISTS schema_migrations (
  version TEXT PRIMARY KEY,
  applied_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS candidate_profiles (
  id TEXT PRIMARY KEY,
  full_name TEXT NOT NULL,
  email TEXT NOT NULL,
  phone TEXT,
  location TEXT,
  linkedin TEXT,
  github TEXT,
  portfolio TEXT,
  preferences_json TEXT NOT NULL,
  profile_json TEXT NOT NULL,
  version TEXT NOT NULL,
  updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS evidence_sources (
  id TEXT PRIMARY KEY,
  source_type TEXT NOT NULL,
  location TEXT NOT NULL,
  quote TEXT,
  confidentiality TEXT NOT NULL,
  sha256 TEXT,
  captured_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS projects (
  id TEXT PRIMARY KEY,
  name TEXT NOT NULL,
  employer TEXT,
  employer_classification TEXT NOT NULL,
  disclosure TEXT NOT NULL,
  status TEXT NOT NULL,
  tech_json TEXT NOT NULL,
  payload_json TEXT NOT NULL,
  updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS achievements (
  id TEXT PRIMARY KEY,
  project_id TEXT,
  title TEXT NOT NULL,
  employer_classification TEXT NOT NULL,
  status TEXT NOT NULL,
  disclosure TEXT NOT NULL,
  factual_verified INTEGER NOT NULL,
  approval_state TEXT NOT NULL,
  confidence REAL NOT NULL,
  payload_json TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  FOREIGN KEY (project_id) REFERENCES projects(id)
);

CREATE TABLE IF NOT EXISTS achievement_approvals (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  achievement_id TEXT NOT NULL,
  action TEXT NOT NULL,
  previous_state TEXT,
  new_state TEXT NOT NULL,
  disclosure TEXT,
  reviewer TEXT,
  reason TEXT,
  created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS skills (
  name TEXT NOT NULL,
  category TEXT NOT NULL,
  proficiency TEXT NOT NULL,
  years REAL,
  evidence_ids_json TEXT NOT NULL,
  last_used TEXT,
  PRIMARY KEY (name, category)
);

CREATE TABLE IF NOT EXISTS screening_answers (
  key TEXT PRIMARY KEY,
  question TEXT NOT NULL,
  answer TEXT NOT NULL,
  category TEXT NOT NULL,
  verified INTEGER NOT NULL,
  source TEXT NOT NULL,
  updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS companies (
  id TEXT PRIMARY KEY,
  name TEXT NOT NULL,
  normalized_name TEXT NOT NULL,
  careers_url TEXT,
  ats_platform TEXT,
  first_seen TEXT NOT NULL,
  last_seen TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS jobs (
  id TEXT PRIMARY KEY,
  fingerprint TEXT NOT NULL,
  source TEXT NOT NULL,
  company TEXT NOT NULL,
  title TEXT NOT NULL,
  location TEXT NOT NULL,
  source_url TEXT NOT NULL,
  apply_url TEXT NOT NULL,
  requisition_id TEXT,
  description_text TEXT,
  posted_at TEXT,
  posted_at_unknown INTEGER NOT NULL DEFAULT 0,
  verified_at TEXT,
  active INTEGER,
  payload_json TEXT NOT NULL,
  discovered_at TEXT NOT NULL,
  UNIQUE (source, source_url)
);
CREATE INDEX IF NOT EXISTS jobs_fingerprint_idx ON jobs(fingerprint);

CREATE TABLE IF NOT EXISTS job_requirements (
  job_id TEXT PRIMARY KEY,
  required_json TEXT NOT NULL,
  preferred_json TEXT NOT NULL,
  experience_required TEXT,
  mandatory_concerns_json TEXT NOT NULL,
  FOREIGN KEY (job_id) REFERENCES jobs(id)
);

CREATE TABLE IF NOT EXISTS job_match_scores (
  job_id TEXT PRIMARY KEY,
  score REAL NOT NULL,
  verdict TEXT NOT NULL,
  role_family TEXT,
  payload_json TEXT NOT NULL,
  computed_at TEXT NOT NULL,
  FOREIGN KEY (job_id) REFERENCES jobs(id)
);

CREATE TABLE IF NOT EXISTS resume_versions (
  id TEXT PRIMARY KEY,
  job_id TEXT,
  role_family TEXT,
  company TEXT,
  target_role TEXT,
  pdf_path TEXT,
  tex_path TEXT,
  pdf_sha256 TEXT,
  ats_before REAL,
  ats_after REAL,
  achievement_ids_json TEXT NOT NULL,
  audit_json TEXT NOT NULL,
  created_at TEXT NOT NULL,
  FOREIGN KEY (job_id) REFERENCES jobs(id)
);

CREATE TABLE IF NOT EXISTS applications (
  id TEXT PRIMARY KEY,
  job_id TEXT NOT NULL,
  company TEXT NOT NULL,
  title TEXT NOT NULL,
  location TEXT NOT NULL,
  source TEXT NOT NULL,
  apply_url TEXT NOT NULL,
  requisition_id TEXT,
  discovery_date TEXT,
  application_date TEXT,
  match_score REAL,
  ats_before REAL,
  ats_after REAL,
  resume_version_id TEXT,
  status TEXT NOT NULL,
  confirmation_ref TEXT,
  confirmation_evidence TEXT,
  failure_reason TEXT,
  screening_json TEXT NOT NULL DEFAULT '{}',
  follow_up_date TEXT,
  recruiter_response TEXT,
  interview_status TEXT,
  final_outcome TEXT,
  mode TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  UNIQUE (job_id)
);

CREATE TABLE IF NOT EXISTS application_events (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  application_id TEXT NOT NULL,
  event TEXT NOT NULL,
  detail TEXT,
  created_at TEXT NOT NULL,
  FOREIGN KEY (application_id) REFERENCES applications(id)
);

CREATE TABLE IF NOT EXISTS platform_capabilities (
  platform TEXT PRIMARY KEY,
  payload_json TEXT NOT NULL,
  updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS pending_actions (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  application_id TEXT,
  job_id TEXT,
  kind TEXT NOT NULL,
  question TEXT,
  payload_json TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'open',
  created_at TEXT NOT NULL,
  resolved_at TEXT
);

CREATE TABLE IF NOT EXISTS email_events (
  id TEXT PRIMARY KEY,
  thread_id TEXT,
  subject TEXT,
  sender TEXT,
  received_at TEXT,
  classification TEXT,
  application_id TEXT,
  evidence TEXT,
  processed_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS execution_runs (
  id TEXT PRIMARY KEY,
  started_at TEXT NOT NULL,
  finished_at TEXT,
  mode TEXT NOT NULL,
  args_json TEXT NOT NULL,
  state TEXT NOT NULL,
  stage TEXT,
  counters_json TEXT NOT NULL DEFAULT '{}',
  error TEXT
);

CREATE TABLE IF NOT EXISTS sync_state (
  source_id TEXT PRIMARY KEY,
  path TEXT,
  sha256 TEXT,
  mtime REAL,
  git_head TEXT,
  last_sync TEXT,
  payload_json TEXT
);

CREATE VIRTUAL TABLE IF NOT EXISTS job_search USING fts5(
  job_id UNINDEXED, title, company, description, tokenize='porter unicode61'
);
