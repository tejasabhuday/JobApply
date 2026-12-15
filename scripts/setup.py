#!/usr/bin/env python
"""Install/repair config, profile seed, fonts and database."""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from job_apply.bootstrap import setup_logging  # noqa: E402

setup_logging()

from job_apply.setup import run_setup

if __name__ == "__main__":
    print(run_setup())
