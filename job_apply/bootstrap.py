"""Shared script bootstrap: logging + import path for standalone execution."""

from __future__ import annotations

import logging
import sys
from pathlib import Path

SKILL_ROOT = Path(__file__).resolve().parent.parent


def ensure_importable() -> Path:
    if str(SKILL_ROOT) not in sys.path:
        sys.path.insert(0, str(SKILL_ROOT))
    return SKILL_ROOT


def setup_logging(level: int = logging.INFO) -> None:
    logging.basicConfig(
        level=level,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        handlers=[logging.StreamHandler(sys.stderr)],
    )


def settings() -> object:
    from .config import load_settings

    return load_settings()


__all__ = ["SKILL_ROOT", "ensure_importable", "settings", "setup_logging"]
