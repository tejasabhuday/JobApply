"""Shared fixtures. Every test runs against a temporary skill root."""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from job_apply import config as config_mod, paths as paths_mod
from job_apply.db import Database
from job_apply.profile import KnowledgeBase, seed_profile
from job_apply.seed import ACHIEVEMENTS, CANDIDATE, EVIDENCE, PROJECTS, SCREENING_ANSWERS

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture()
def profile_dir(tmp_path: Path) -> Path:
    d = tmp_path / "profile"
    seed_profile(d)
    return d


@pytest.fixture()
def kb(profile_dir: Path) -> KnowledgeBase:
    return KnowledgeBase(profile_dir)


@pytest.fixture()
def db(tmp_path: Path) -> Database:
    return Database(tmp_path / "test.sqlite3")


@pytest.fixture()
def settings(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    config_dir = tmp_path / "config"
    shutil.copytree(ROOT / "config", config_dir)
    config_mod.reset_cache()
    s = config_mod.load_settings(config_dir)
    s.preferences.applications_per_run = 2
    yield s
    config_mod.reset_cache()


@pytest.fixture()
def seed_data():
    return {
        "candidate": CANDIDATE,
        "projects": PROJECTS,
        "achievements": ACHIEVEMENTS,
        "evidence": EVIDENCE,
        "screening": SCREENING_ANSWERS,
    }


@pytest.fixture()
def repo_root() -> Path:
    return ROOT


@pytest.fixture()
def writable_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(paths_mod, "OUTPUT_DIR", tmp_path / "output")
    monkeypatch.setattr(paths_mod, "APPLICATION_DIR", tmp_path / "output" / "applications")
    monkeypatch.setattr(paths_mod, "RESUME_DIR", tmp_path / "output" / "resumes")
    monkeypatch.setattr(paths_mod, "REPORT_DIR", tmp_path / "output" / "reports")
    return tmp_path
