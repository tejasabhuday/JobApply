"""Path resolution and safe filesystem helpers.

Everything the skill writes lives under the skill root so the whole installation is
movable. Private data (profile, auth, output) is gitignored *and* validated here:
any write outside the allowed roots raises instead of silently touching user files.
"""

from __future__ import annotations

import os
from pathlib import Path

SKILL_ROOT = Path(os.environ.get("JOB_APPLY_ROOT") or Path(__file__).resolve().parent.parent).resolve()

CONFIG_DIR = SKILL_ROOT / "config"
PROFILE_DIR = SKILL_ROOT / "profile"
PRIVATE_DIR = SKILL_ROOT / "private"
OUTPUT_DIR = SKILL_ROOT / "output"
RESUME_DIR = OUTPUT_DIR / "resumes"
APPLICATION_DIR = OUTPUT_DIR / "applications"
REPORT_DIR = OUTPUT_DIR / "reports"
LOG_DIR = SKILL_ROOT / "logs"
DATA_DIR = SKILL_ROOT / "data"
ASSET_DIR = SKILL_ROOT / "assets"
TEMPLATE_DIR = ASSET_DIR / "templates"
FONT_DIR = ASSET_DIR / "fonts"
DB_PATH = Path(os.environ.get("JOB_APPLY_DB") or (DATA_DIR / "job_apply.sqlite3"))

WRITABLE_ROOTS = (PROFILE_DIR, PRIVATE_DIR, OUTPUT_DIR, LOG_DIR, DATA_DIR, FONT_DIR, TEMPLATE_DIR)


class UnsafePathError(RuntimeError):
    """Raised when a resolved path escapes the skill's writable roots."""


def ensure_dirs() -> None:
    for d in (
        CONFIG_DIR,
        PROFILE_DIR,
        PRIVATE_DIR / "auth",
        PRIVATE_DIR / "sources",
        RESUME_DIR,
        APPLICATION_DIR,
        REPORT_DIR,
        LOG_DIR,
        DATA_DIR,
        TEMPLATE_DIR,
        FONT_DIR,
    ):
        d.mkdir(parents=True, exist_ok=True)


def safe_path(p: str | Path, *, must_exist: bool = False) -> Path:
    """Resolve ``p`` and guarantee it stays inside a writable root.

    Rejects symlink escapes and ``..`` traversal. This is the only function that
    should turn untrusted strings (CLI args, scraped URLs, DB rows) into paths.
    """

    candidate = Path(p)
    if not candidate.is_absolute():
        candidate = SKILL_ROOT / candidate
    resolved = candidate.resolve()
    if not any(resolved == root.resolve() or root.resolve() in resolved.parents for root in WRITABLE_ROOTS):
        raise UnsafePathError(f"refusing path outside writable roots: {resolved}")
    if must_exist and not resolved.exists():
        raise FileNotFoundError(resolved)
    return resolved


def job_dir(job_id: str) -> Path:
    """Per-job output directory; job ids are sanitised by the caller (hex/uuid)."""

    clean = "".join(ch for ch in str(job_id) if ch.isalnum() or ch in "-_")[:64] or "unknown"
    d = APPLICATION_DIR / clean
    d.mkdir(parents=True, exist_ok=True)
    return d


def resume_dir(job_id: str) -> Path:
    clean = "".join(ch for ch in str(job_id) if ch.isalnum() or ch in "-_")[:64] or "unknown"
    d = RESUME_DIR / clean
    d.mkdir(parents=True, exist_ok=True)
    return d
