"""Career profile + knowledge base acceptance tests."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from job_apply.models import Achievement, Evidence
from job_apply.profile import (
    KnowledgeBase,
    apply_decisions,
    jaccard,
    merge_achievement,
    queue_pending,
    seed_profile,
)
from job_apply.safety import find_confidential, leaks_internal_identifiers
from job_apply.seed import ACHIEVEMENTS, CANDIDATE
from job_apply.sync import propose_achievements_from_text, sha256_file, sync_all


def test_sources_ingested_completely(kb: KnowledgeBase) -> None:
    assert kb.contact.full_name == "Tejas Abhuday Pandey"
    assert kb.contact.github == "https://github.com/tejasabhuday"
    assert len(kb.employment) >= 4
    assert len(kb.achievements) == len(ACHIEVEMENTS)
    assert kb.education[0].institution == "Manipal Institute of Technology"
    assert kb.education[0].score == "8.60 CGPA"


def test_candidate_attribution_is_exact(kb: KnowledgeBase) -> None:
    """Never credit other engineers: the report names them explicitly."""

    all_text = json.dumps([a.model_dump() for a in kb.achievements]) + json.dumps([p.model_dump() for p in kb.projects])
    for other in ("srivathsan", "chinthakunta", "krishna prasad", "ashutosh"):
        assert other not in all_text.lower()


def test_personal_projects_are_not_philips_projects(kb: KnowledgeBase) -> None:
    personal = [p for p in kb.projects if p.employer_classification == "personal"]
    assert {p.id for p in personal} >= {"proj-pyop", "proj-hand-sign"}
    for p in personal:
        assert p.employer is None
    professional = [p for p in kb.projects if p.employer_classification == "professional"]
    assert {p.employer for p in professional} <= {"Philips", "Knit", "GAOTek Inc."}
    assert not any(p.employer == "Philips" and p.employer_classification == "personal" for p in kb.projects)


def test_unsupported_claims_are_not_usable(profile_dir: Path) -> None:
    data = json.loads((profile_dir / "achievements.json").read_text())
    data[0]["approval_state"] = "approved"
    data[0]["factual_verified"] = False
    (profile_dir / "achievements.json").write_text(json.dumps(data))
    with pytest.raises(ValueError):
        KnowledgeBase(profile_dir)


def test_internal_only_achievements_never_usable(kb: KnowledgeBase) -> None:
    for ach in kb.achievements:
        if ach.disclosure == "internal_only":
            assert not ach.usable()


def test_confidential_identifiers_are_generalised() -> None:
    """No achievement may carry an internal repo/service name."""

    for ach in ACHIEVEMENTS:
        text = " ".join([ach["title"], ach["contribution"], *ach.get("bullet_variants", [])])
        if ach["disclosure"] == "internal_only":
            continue
        assert not find_confidential(text), (ach["id"], find_confidential(text))
        assert not leaks_internal_identifiers(text), (ach["id"], leaks_internal_identifiers(text))


def test_deliberately_leaky_claim_is_detected() -> None:
    assert find_confidential("Built the itaap-common-voice-assistant platform")
    assert leaks_internal_identifiers("Deployed to itaap-common-cbot-service yesterday")


def test_work_status_is_classified(kb: KnowledgeBase) -> None:
    statuses = {a.status for a in kb.achievements}
    assert statuses <= {"deployed", "completed", "prototype", "experimental", "in_progress", "unknown"}
    in_progress = [a for a in kb.achievements if a.status == "in_progress"]
    assert in_progress, "at least one claim must honestly be marked in_progress"
    for ach in in_progress:
        assert "shipped" not in ach.contribution.lower()


def test_metric_approval_gate() -> None:
    pending = [a for a in ACHIEVEMENTS if a["approval_state"] == "pending"]
    assert pending, "metric-only claims must start pending"
    for ach in pending:
        unapproved = [m for m in ach["metrics"] if not m["approved_for_external"]]
        assert unapproved, f"{ach['id']} has pending state but no unapproved metric"


def test_seed_is_idempotent(profile_dir: Path) -> None:
    before = sha256_file(profile_dir / "achievements.json")
    assert seed_profile(profile_dir) == []
    assert sha256_file(profile_dir / "achievements.json") == before


def test_duplicate_achievement_prevention(kb: KnowledgeBase) -> None:
    original = kb.achievements[0]
    duplicate = original.model_dump()
    duplicate["id"] = "ach-copy"
    ok, msg = merge_achievement(kb, duplicate, reviewer="test")
    assert not ok
    assert "duplicate" in msg


def test_near_duplicate_detected_by_similarity(kb: KnowledgeBase) -> None:
    original = kb.achievements[0]
    near = original.model_dump()
    near["id"] = "ach-near"
    near["contribution"] = original.contribution + " "
    ok, _ = merge_achievement(kb, near, reviewer="test")
    assert not ok
    assert jaccard(original.contribution, near["contribution"]) > 0.85


def test_approval_workflow_promotes_and_persists(kb: KnowledgeBase, profile_dir: Path) -> None:
    pending = kb.pending_achievements()
    assert pending
    changes = apply_decisions(
        kb, [{"id": pending[0].id, "action": "approve", "approve_metrics": True}], reviewer="pytest"
    )
    assert changes
    reloaded = KnowledgeBase(profile_dir)
    stored = reloaded.by_id(pending[0].id)
    assert stored is not None
    assert stored.approval_state == "approved"


def test_rejection_blocks_use(kb: KnowledgeBase) -> None:
    target = kb.usable_achievements()[0]
    apply_decisions(kb, [{"id": target.id, "action": "reject"}], reviewer="pytest")
    stored = kb.by_id(target.id)
    assert stored is not None
    assert not stored.usable()


def test_queue_pending_shape(kb: KnowledgeBase) -> None:
    queue = queue_pending(kb)
    assert queue["pending"]
    assert all("evidence_ids" in item for item in queue["pending"])


def test_incremental_sync_skips_unchanged(tmp_path: Path, settings, kb, db, monkeypatch) -> None:
    source = tmp_path / "report.md"
    source.write_text("- Built an evidence-grounded claim that is long enough to be extracted.\n")
    settings.sources.sources = [
        type(settings.sources.sources[0])(id="t1", type="work_report", path=str(source), classification="professional", confidentiality="internal")
    ]
    first = sync_all(settings, kb, db)
    assert "t1" in first.changed
    second = sync_all(settings, kb, db)
    assert any("unchanged" in s for s in second.skipped)


def test_denied_glob_is_respected(tmp_path: Path, settings, kb, db) -> None:
    secret = tmp_path / "secrets" / "report.md"
    secret.parent.mkdir()
    secret.write_text("x")
    settings.sources.sources = [
        type(settings.sources.sources[0])(id="denied", type="work_report", path=str(secret), classification="professional", confidentiality="internal")
    ]
    settings.sources.deny_globs = ["**/secrets/**"]
    result = sync_all(settings, kb, db)
    assert any("denied" in s for s in result.skipped)


def test_extraction_never_auto_approves(kb: KnowledgeBase, db) -> None:
    text = "- Architected a deterministic evidence pipeline for resume bullet selection.\n"
    created, _ = propose_achievements_from_text(
        kb, db, text=text, project_id="proj-voice-agent-platform", evidence_id="ev-report-platform"
    )
    assert created
    new = [a for a in kb.achievements if a.approval_state == "pending" and a.id.startswith("ach-sync-")]
    assert new
    assert all(not a.usable() for a in new)


def test_evidence_requires_known_ids(profile_dir: Path) -> None:
    data = json.loads((profile_dir / "evidence.json").read_text())
    data.append(Evidence(id="ev-x", source_type="manual", location="x", quote="y").model_dump())
    (profile_dir / "evidence.json").write_text(json.dumps(data))
    ach_path = profile_dir / "achievements.json"
    achievements = json.loads(ach_path.read_text())
    achievements[0]["evidence_ids"] = ["ev-does-not-exist"]
    ach_path.write_text(json.dumps(achievements))
    with pytest.raises(ValueError, match="unknown evidence"):
        KnowledgeBase(profile_dir)


def test_candidate_facts_never_guessed(kb: KnowledgeBase) -> None:
    from job_apply.profile import MissingFactError

    for key in ("notice_period_days", "current_ctc_lpa", "expected_ctc_lpa", "willing_to_relocate"):
        with pytest.raises(MissingFactError):
            kb.fact(key)
    assert kb.fact("email") == CANDIDATE["contact"]["email"]


def test_achievement_model_rejects_unverified_approval() -> None:
    from pydantic import ValidationError

    with pytest.raises(ValidationError):
        Achievement(
            id="x",
            project_id="p",
            title="t",
            employer_classification="professional",
            problem="p",
            contribution="c",
            evidence_ids=["ev"],
            approval_state="approved",
            factual_verified=False,
        )
