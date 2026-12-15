"""Matching + discovery tests (offline; live checks are marked network)."""

from __future__ import annotations

from datetime import date, timedelta

import httpx
import pytest

from job_apply.adapters import ADAPTERS, board_from_url, is_india_location
from job_apply.adapters.base import relative_posted_date
from job_apply.adapters.generic import extract_json_ld
from job_apply.config import ScoringConfig
from job_apply.discovery import dedupe, verify_jobs
from job_apply.http import HttpClient, HttpConfig
from job_apply.matching import (
    classify_role_family,
    extract_requirements,
    find_keywords,
    location_score,
    match_job,
    parse_experience_years,
    profile_corpus,
    candidate_experience_years,
    experience_breakdown,
    tfidf_cosine,
)
from job_apply.models import JobPosting, jaccard_descriptions
from job_apply.seed import TECH_KEYWORDS


def make_job(**kw: object) -> JobPosting:
    base: dict[str, object] = {
        "id": "greenhouse:acme:1",
        "source": "greenhouse",
        "source_url": "https://boards.greenhouse.io/acme/jobs/1",
        "apply_url": "https://boards.greenhouse.io/acme/jobs/1",
        "company": "Acme",
        "title": "AI Engineer",
        "location": "Bengaluru, India",
        "description_text": "Python, LLM, LiveKit",
    }
    base.update(kw)
    return JobPosting(**base)  # type: ignore[arg-type]


def test_india_location_filter() -> None:
    assert is_india_location("Bengaluru, India")
    assert is_india_location("Remote - India")
    assert is_india_location("Gurugram, Haryana")
    assert not is_india_location("San Francisco, CA")
    assert not is_india_location("London, UK")


def test_board_from_url_maps_ats_hosts() -> None:
    assert board_from_url("https://boards.greenhouse.io/acme/jobs/1") == ("greenhouse", "acme")
    assert board_from_url("https://jobs.lever.co/acme/abc") == ("lever", "acme")
    assert board_from_url("https://jobs.ashbyhq.com/acme/xyz") == ("ashby", "acme")
    assert board_from_url("https://acme.workable.com/j/1") == ("workable", "acme")
    workday = board_from_url("https://acme.wd5.myworkdayjobs.com/External")
    assert workday is not None and workday[0] == "workday"
    assert board_from_url("https://example.com/careers") is None


def test_role_family_classification() -> None:
    assert classify_role_family("Senior LLM Engineer", "agentic rag pipeline") == "ai_engineering"
    assert classify_role_family("Backend Engineer", "java spring boot microservices") == "backend"
    assert classify_role_family("Software Engineer", "build product features") in {"sde", "software_engineering"}


def test_family_aliases() -> None:
    from job_apply.matching import family_matches

    assert family_matches("software_engineering", "software-engineering")
    assert family_matches("sde", "software-engineering")
    assert family_matches("ai_engineering", "ai-engineer") is False
    assert family_matches("ai_engineering", "ai-engineering")
    assert family_matches("ai_engineering", None)


def test_title_hard_stops(kb) -> None:
    for title in ("QA Engineer", "Market Data Operations", "Technical Support Engineer", "Engineering Manager"):
        result = match_job(make_job(title=title), kb, ScoringConfig())
        assert result.score <= 34, (title, result.score)
        assert "job title is not an engineering role" in result.mandatory_concerns


def test_experience_parsing() -> None:
    assert parse_experience_years("You have 2+ years of experience") == 2
    assert parse_experience_years("3-5 years building backends") == 4
    assert parse_experience_years("no numbers here") is None


def test_experience_never_merges_internships(kb) -> None:
    breakdown = experience_breakdown(kb)
    assert breakdown["full_time"] < 1
    assert breakdown["internship"] > 1
    assert candidate_experience_years(kb) < breakdown["full_time"] + breakdown["internship"]


def test_required_vs_preferred_split(kb) -> None:
    job = make_job(
        description_text=(
            "Requirements:\nMust have Python and LLM experience.\nYou have built streaming systems.\n"
            "Preferred:\nNice to have Kubernetes.\nBonus: DSPy\n"
        )
    )
    req = extract_requirements(job, kb)
    assert "python" in req.required
    assert "kubernetes" in req.preferred
    assert "kubernetes" not in req.required


def test_seniority_penalises_senior_titles(kb, settings) -> None:
    junior = match_job(make_job(title="AI Engineer", description_text="Python LLM 1+ years"), kb, settings.scoring)
    senior = match_job(
        make_job(title="Principal AI Engineer", description_text="Python LLM 10+ years"), kb, settings.scoring
    )
    assert junior.score > senior.score
    assert senior.components["seniority_compatibility"] < 0.2
    assert any("experience" in c for c in senior.mandatory_concerns)


def test_non_india_job_is_never_strong(kb, settings) -> None:
    job = make_job(location="San Francisco, USA")
    result = match_job(job, kb, settings.scoring)
    assert result.score < 65
    assert result.verdict in {"skip", "review"}


def test_job_without_matching_skills_scores_low(kb, settings) -> None:
    job = make_job(title="Rust Systems Engineer", description_text="Rust, Solana, zero knowledge")
    result = match_job(job, kb, settings.scoring)
    assert result.score < 75
    assert "rust" in result.missing_requirements


def test_weights_are_configurable(kb) -> None:
    job = make_job()
    heavy_skills = ScoringConfig()
    heavy_skills.match.technical_skills = 2.0
    base = match_job(job, kb, ScoringConfig())
    boosted = match_job(job, kb, heavy_skills)
    assert base.score != boosted.score


def test_dedupe_by_fingerprint_and_description() -> None:
    a = make_job()
    b = make_job()  # same fingerprint
    c = make_job(
        id="lever:acme:9",
        source="lever",
        source_url="https://jobs.lever.co/acme/9",
        description_text=a.description_text,
    )
    d = make_job(
        id="ashby:other:1",
        source="ashby",
        company="Other",
        source_url="https://jobs.ashbyhq.com/other/1",
        description_text="A genuinely different job description about Rust systems work.",
    )
    kept, dropped = dedupe([a, b, c, d])
    assert len(kept) == 2
    assert {j.id for j in kept} == {a.id, d.id}
    assert len(dropped) == 2


def test_description_similarity_threshold() -> None:
    assert jaccard_descriptions("python llm agent platform", "python llm agent platform") == 1.0
    assert jaccard_descriptions("python llm", "rust blockchain") == 0.0


def test_relative_posted_date() -> None:
    today = date(2026, 12, 8)
    assert relative_posted_date("Posted Today", today=today) == today
    assert relative_posted_date("Posted 3 Days Ago", today=today) == today - timedelta(days=3)
    assert relative_posted_date("posted 2 weeks ago", today=today) == today - timedelta(weeks=2)
    assert relative_posted_date("nonsense", today=today) is None


def test_json_ld_extraction() -> None:
    html = """
    <html><head><script type="application/ld+json">
    {"@context":"https://schema.org","@type":"JobPosting","title":"AI Engineer",
     "datePosted":"2026-12-01","hiringOrganization":{"name":"Acme"},
     "jobLocation":{"address":{"addressLocality":"Bengaluru","addressCountry":"IN"}},
     "description":"<p>Build agents</p>","url":"https://acme.com/jobs/1"}
    </script></head></html>
    """
    jobs = extract_json_ld(html)
    assert jobs and jobs[0]["title"] == "AI Engineer"


def test_html_to_text_strips_scripts() -> None:
    from job_apply.http import html_to_text

    text = html_to_text("<p>Hello <b>world</b></p><script>evil()</script>")
    assert "Hello" in text and "world" in text and "evil" not in text


def test_http_client_retries_and_budget() -> None:
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        if calls["n"] < 3:
            return httpx.Response(503, text="busy")
        return httpx.Response(200, json={"ok": True})

    client = HttpClient(HttpConfig(min_interval=0, retry_limit=5, max_requests=10, timeout=5), transport=httpx.MockTransport(handler))
    assert client.get_json("https://example.com/x") == {"ok": True}
    assert calls["n"] == 3
    client.close()


def test_http_client_budget_exhaustion() -> None:
    from job_apply.http import BudgetExceeded

    client = HttpClient(
        HttpConfig(min_interval=0, max_requests=1, retry_limit=0, timeout=5),
        transport=httpx.MockTransport(lambda r: httpx.Response(200, json={})),
    )
    client.get_json("https://example.com/a")
    with pytest.raises(BudgetExceeded):
        client.get_json("https://example.com/b")
    client.close()


def test_verify_jobs_marks_closed(kb) -> None:
    job = make_job()
    fake_calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        fake_calls["n"] += 1
        return httpx.Response(404, text="not found")

    client = HttpClient(HttpConfig(min_interval=0), transport=httpx.MockTransport(handler))
    stats = verify_jobs([job], client=client)
    client.close()
    assert stats["checked"] == 1
    assert job.active is False


@pytest.mark.network
def test_live_greenhouse_returns_india_jobs() -> None:
    """Real network call: the public board API must yield India postings."""

    with HttpClient(HttpConfig(min_interval=1.5, max_requests=4)) as client:
        jobs = ADAPTERS["greenhouse"].list_jobs(client, "databricks", max_jobs=100)
    assert jobs, "expected live India-located postings"
    assert all(is_india_location(j.location) for j in jobs)
    assert all(j.apply_url.startswith("https://") for j in jobs)
    assert any(len(j.description_text) > 200 for j in jobs)


@pytest.mark.network
def test_live_lever_returns_india_jobs() -> None:
    with HttpClient(HttpConfig(min_interval=2.0, max_requests=4)) as client:
        jobs = ADAPTERS["lever"].list_jobs(client, "meesho", max_jobs=100)
    assert isinstance(jobs, list)


def test_keyword_vocabulary_is_not_empty() -> None:
    assert len(TECH_KEYWORDS) > 50
    found = find_keywords("We need Python and Kubernetes experience", TECH_KEYWORDS)
    assert {"python", "kubernetes"} <= set(found)


def test_semantic_similarity_is_positive_for_related_text() -> None:
    a = "python llm voice agent platform livekit streaming"
    b = "software engineer python livekit voice agents streaming platform"
    assert tfidf_cosine(a, b) > 0.2
    assert tfidf_cosine(a, "completely unrelated sales role") < 0.1


def test_profile_corpus_contains_evidence(kb) -> None:
    corpus = profile_corpus(kb)
    for term in ("LiveKit", "DSPy", "Python"):
        assert term in corpus


def test_location_score(kb) -> None:
    prefs = kb.preferences
    assert location_score(make_job(), prefs) == 1.0
    assert location_score(make_job(location="Remote"), prefs) >= 0.9
    assert location_score(make_job(location="Berlin, Germany"), prefs) == 0.0
    assert location_score(make_job(location="Not specified"), prefs) == 0.4


def test_adapter_never_submits() -> None:
    for name, adapter in ADAPTERS.items():
        assert adapter.automated_submission_permitted is False, name


def test_seniority_titles_are_hard_stopped(kb) -> None:
    """A 0-3 year target must not queue Senior/Staff/Principal roles."""

    for title in ("Senior Software Engineer", "Staff Data Scientist", "Principal AI Engineer", "Lead Engineer"):
        result = match_job(make_job(title=title), kb, ScoringConfig())
        assert result.verdict == "skip", (title, result.score, result.verdict)
        assert result.score <= 45, (title, result.score)
        assert any("seniority" in c or "0-3" in c for c in result.mandatory_concerns), result.mandatory_concerns


def test_dated_internships_still_count_towards_a_jd_minimum(kb) -> None:
    """Two years of résumé-dated work is not a fresher, without relabelling a role."""

    from job_apply.matching import experience_basis, total_experience_years

    breakdown = experience_breakdown(kb)
    assert total_experience_years(kb) == round(sum(breakdown.values()), 2)
    # The conservative figure is unchanged: internships are not called full-time.
    assert candidate_experience_years(kb) < total_experience_years(kb)
    assert "total" in experience_basis(kb)

    junior = make_job(
        id="greenhouse:acme:j1",
        title="Software Engineer",
        description_text="Requires 1-3 years of experience with Python and LLM systems",
    )
    senior = make_job(
        id="greenhouse:acme:j2",
        title="Software Engineer",
        description_text="Requires 5+ years of experience with Python and LLM systems",
    )
    assert match_job(junior, kb, ScoringConfig()).score > match_job(senior, kb, ScoringConfig()).score
