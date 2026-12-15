"""Configuration loading.

YAML files in ``config/`` are validated into pydantic models. Environment
variables (``.env`` / shell) provide secrets only; nothing secret is ever read
from YAML.
"""

from __future__ import annotations

import os
import re
from functools import lru_cache
from pathlib import Path

import yaml
from pydantic import BaseModel, ConfigDict, Field

from .models import PlatformCapability, Preferences
from .paths import CONFIG_DIR


class ScoringWeights(BaseModel):
    model_config = ConfigDict(extra="forbid")
    technical_skills: float = 0.30
    relevant_experience: float = 0.25
    role_alignment: float = 0.20
    semantic_similarity: float = 0.10
    seniority_compatibility: float = 0.10
    location_compatibility: float = 0.05

    def normalized(self) -> dict[str, float]:
        raw = self.model_dump()
        total = sum(raw.values()) or 1.0
        return {k: v / total for k, v in raw.items()}


class ATSWeights(BaseModel):
    model_config = ConfigDict(extra="forbid")
    required_keywords: float = 0.30
    relevant_experience: float = 0.25
    semantic_relevance: float = 0.15
    preferred_keywords: float = 0.10
    project_relevance: float = 0.10
    parsing_formatting: float = 0.10


class Thresholds(BaseModel):
    model_config = ConfigDict(extra="forbid")
    exceptional: float = 90.0
    excellent: float = 85.0
    strong: float = 75.0
    review: float = 65.0
    minimum_apply: float = 75.0
    target_ats: float = 90.0


class DiscoveryConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")
    board_seeds: list[str] = Field(default_factory=list)
    search_queries: list[str] = Field(default_factory=list)
    hn_hiring_enabled: bool = True
    generic_careers_enabled: bool = True
    max_jobs_per_board: int = 200
    max_concurrent_requests: int = 6


class ScoringConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")
    match: ScoringWeights = ScoringWeights()
    ats: ATSWeights = ATSWeights()
    thresholds: Thresholds = Thresholds()
    skill_synonyms: dict[str, list[str]] = Field(default_factory=dict)
    role_family_keywords: dict[str, list[str]] = Field(default_factory=dict)


class ApprovedSource(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str
    type: str  # resume_pdf | work_report | markdown | directory | github_repo | git_repo
    path: str | None = None
    repo: str | None = None
    classification: str = "professional"
    confidentiality: str = "internal"
    auto_approve_disclosure: bool = False
    notes: str = ""


class ApprovedSources(BaseModel):
    model_config = ConfigDict(extra="forbid")
    sources: list[ApprovedSource] = Field(default_factory=list)
    deny_globs: list[str] = Field(default_factory=list)


class PlatformConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")
    platforms: list[PlatformCapability] = Field(default_factory=list)


class SubmissionAuthorization(BaseModel):
    """Explicit, per-platform candidate authorisation for automated submission."""

    model_config = ConfigDict(extra="forbid")
    granted_by: str | None = None
    granted_at: str | None = None
    platforms: dict[str, bool] = Field(default_factory=dict)
    #: Platforms whose terms forbid automation need this recorded by name, not
    #: implied by a ``true`` in ``platforms``.
    risk_acknowledged: bool = False
    risk_statement: str | None = None
    allow_cover_letter: bool = True
    allow_screening_answers: bool = True

    def permits(self, platform: str) -> bool:
        return bool(self.granted_by and self.platforms.get(platform, False))


def _load_yaml(path: Path) -> dict:
    if not path.exists():
        return {}
    with path.open("r", encoding="utf-8") as fh:
        data = yaml.safe_load(fh) or {}
    if not isinstance(data, dict):
        raise ValueError(f"{path}: expected a mapping")
    return data


def _env(name: str, default: str | None = None) -> str | None:
    val = os.environ.get(name)
    if val is None or val.strip() == "":
        return default
    return val.strip()


def _as_int(raw: str | None) -> int | None:
    if raw is None:
        return None
    if not re.fullmatch(r"-?\d+", raw):
        return None
    return int(raw)


def _as_float(raw: str | None) -> float | None:
    if raw is None:
        return None
    try:
        return float(raw)
    except ValueError:
        return None


class Settings(BaseModel):
    model_config = ConfigDict(extra="forbid")
    preferences: Preferences = Preferences()
    scoring: ScoringConfig = ScoringConfig()
    discovery: DiscoveryConfig = DiscoveryConfig()
    sources: ApprovedSources = ApprovedSources()
    platforms: PlatformConfig = PlatformConfig()
    search_provider: str = "none"
    search_api_key: str | None = None
    github_token: str | None = None
    root: Path = CONFIG_DIR.parent

    @property
    def minimum_score(self) -> float:
        return float(self.preferences.minimum_job_match_score)


@lru_cache(maxsize=4)
def load_settings(config_dir: Path | None = None) -> Settings:
    cdir = Path(config_dir or CONFIG_DIR)
    prefs = _load_yaml(cdir / "preferences.yaml")
    scoring = _load_yaml(cdir / "scoring.yaml")
    discovery = _load_yaml(cdir / "discovery.yaml")
    sources = _load_yaml(cdir / "approved_sources.yaml")
    platforms = _load_yaml(cdir / "platforms.yaml")

    prefs_model = Preferences(**prefs)
    env_overrides: dict[str, object] = {
        "applications_per_run": _as_int(_env("JOB_APPLY_COUNT")),
        "minimum_job_match_score": _as_float(_env("JOB_APPLY_MIN_SCORE")),
        "execution_mode": _env("JOB_APPLY_MODE"),
    }
    for key, val in env_overrides.items():
        if val is not None:
            setattr(prefs_model, key, val)

    # explicit authorization for autonomous submission lives in private/auth/
    auth_path = Path(cdir).parent / "private" / "auth" / "submission_authorization.yaml"
    if auth_path.exists():
        submission = SubmissionAuthorization(**_load_yaml(auth_path))
    else:
        submission = SubmissionAuthorization()

    settings = Settings(
        preferences=prefs_model,
        scoring=ScoringConfig(**scoring),
        discovery=DiscoveryConfig(**discovery),
        sources=ApprovedSources(**sources),
        platforms=PlatformConfig(**platforms),
        search_provider=_env("JOB_APPLY_SEARCH_PROVIDER", "none") or "none",
        search_api_key=_env("JOB_APPLY_SEARCH_API_KEY"),
        github_token=_env("GITHUB_TOKEN") or _env("GH_TOKEN"),
        root=Path(cdir).parent,
    )
    object.__setattr__(settings, "_submission", submission)
    return settings


def submission_authorization(config_dir: Path | None = None) -> SubmissionAuthorization:
    settings = load_settings(config_dir)
    return getattr(settings, "_submission", SubmissionAuthorization())


def reset_cache() -> None:
    load_settings.cache_clear()
