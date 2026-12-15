"""One-command installation / repair: config files, profile seed, fonts, DB."""

from __future__ import annotations

import json
import logging
import shutil
import sys

from ._config_files import write_all
from .db import Database
from .paths import FONT_DIR, ensure_dirs
from .profile import ensure_profile

log = logging.getLogger(__name__)

CARLITO_CSS = "https://fonts.googleapis.com/css2?family=Carlito:ital,wght@0,400;0,700;1,400;1,700&display=swap"
GOOGLE_UA = "Mozilla/5.0 (Windows NT 6.1)"  # returns TTF instead of WOFF2


def fetch_carlito(force: bool = False) -> list[str]:
    """Download Carlito (metric-compatible Calibri clone, OFL) for exact layout."""

    FONT_DIR.mkdir(parents=True, exist_ok=True)
    wanted = {
        "Carlito-Regular.ttf": "normal",
        "Carlito-Bold.ttf": "bold",
        "Carlito-Italic.ttf": "italic",
        "Carlito-BoldItalic.ttf": "bold-italic",
    }
    if not force and all((FONT_DIR / n).exists() for n in wanted):
        return []
    try:
        import httpx  # noqa: F401
    except ImportError:
        return ["httpx missing — cannot fetch fonts"]
    saved: list[str] = []
    try:
        css = httpx.get(CARLITO_CSS, headers={"User-Agent": GOOGLE_UA}, timeout=30, follow_redirects=True).text
    except Exception as exc:  # noqa: BLE001 - font fetching is best effort
        return [f"font download failed: {exc}"]
    import re

    urls: dict[str, str] = {}
    for block in css.split("@font-face"):
        if "src:" not in block:
            continue
        style = re.search(r"font-style:\s*(\w+)", block)
        weight = re.search(r"font-weight:\s*(\d+)", block)
        src = re.search(r"url\((https://[^)]+\.ttf)\)", block)
        if not (style and weight and src):
            continue
        key = {"normal": "normal", "italic": "italic"}[(style.group(1))]
        if weight.group(1) == "700":
            key = "bold" if key == "normal" else "bold-italic"
        urls[key] = src.group(1)
    for name, variant in wanted.items():
        url = urls.get(variant)
        if not url:
            continue
        target = FONT_DIR / name
        try:
            data = httpx.get(url, headers={"User-Agent": GOOGLE_UA}, timeout=60, follow_redirects=True).content
            if not data.startswith(b"\x00\x01\x00\x00"):
                continue
            target.write_bytes(data)
            saved.append(str(target))
        except Exception as exc:  # noqa: BLE001 - font download is best effort
            log.debug("font %s download failed: %s", name, exc)
            continue
    return saved


def check_environment() -> dict[str, object]:
    return {
        "python": sys.version.split()[0],
        "tectonic": shutil.which("tectonic"),
        "carlito": (FONT_DIR / "Carlito-Regular.ttf").exists(),
    }


def run_setup() -> str:
    ensure_dirs()
    written = write_all()
    saved_fonts = fetch_carlito()
    kb = ensure_profile()
    db = Database()
    db.save_profile(
        {
            "contact": kb.contact.model_dump(),
            "preferences": kb.preferences.model_dump(),
            "headline": kb.headline,
        },
        kb.version,
    )
    for proj in kb.projects:
        db.upsert_project(proj)
    for ach in kb.achievements:
        db.upsert_achievement(ach)
    for skill in kb.skills:
        db.upsert_skill(skill)
    for ans in kb.screening:
        db.upsert_screening_answer(ans)
    env = check_environment()
    return json.dumps(
        {
            "config_files_written": written,
            "fonts_downloaded": saved_fonts,
            "profile_achievements": len(kb.achievements),
            "profile_pending_approvals": [a.id for a in kb.pending_achievements()],
            "knowledge_base_version": kb.version,
            "database": str(db.path),
            "environment": env,
            "next": "job-apply --review-achievements  (approve the pending metrics)  then  job-apply --discover-only",
        },
        indent=2,
    )
