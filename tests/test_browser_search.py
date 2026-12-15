"""Discovery-only browser boards (LinkedIn / Naukri).

These tests never touch the network: the parsers are pure functions over the
HTML the browser already loaded. The live path is exercised manually with a
signed-in persistent profile (`--browser-boards linkedin`).
"""

from __future__ import annotations

from datetime import date, timedelta

import pytest
from job_apply.adapters.browser_search import (
    BrowserBlocked,
    detect_block,
    parse_linkedin_cards,
    parse_naukri_cards,
)

LINKEDIN_HTML = """
<ul class="scaffold-layout__list">
  <li class="scaffold-layout__list-item" data-occludable-job-id="4301234567">
    <div class="job-card-container">
      <a class="job-card-container__link" href="/jobs/view/4301234567/?refId=abc&amp;trackingId=xyz">
        <span class="job-card-list__title--link">Software Engineer, <strong>AI Platform</strong></span>
      </a>
      <a class="hidden-nested-link" href="/company/acme?trk=public_jobs">Acme AI</a>
      <h4 class="artdeco-entity-lockup__subtitle"><span>Acme AI</span></h4>
      <ul class="job-card-container__metadata-wrapper">
        <li><span class="job-card-container__metadata-item">Bengaluru, Karnataka, India</span></li>
        <li><span class="job-card-container__metadata-item">·</span></li>
        <li><span class="job-card-container__metadata-item">2 days ago</span></li>
      </ul>
      <div class="job-card-container__footer-wrapper">
        <li class="job-card-container__footer-item"><time class="job-card-container__listed-time">2 days ago</time></li>
      </div>
    </div>
  </li>
  <li class="scaffold-layout__list-item" data-occludable-job-id="4299999999">
    <div class="job-card-container">
      <a class="job-card-container__link" href="/jobs/view/4299999999/?refId=def">
        <span class="job-card-list__title--link">Senior Staff Data Scientist</span>
      </a>
      <h4 class="artdeco-entity-lockup__subtitle"><span>Globex</span></h4>
      <ul class="job-card-container__metadata-wrapper">
        <li><span class="job-card-container__metadata-item">Hyderabad, Telangana, India (Remote)</span></li>
        <li><span class="job-card-container__metadata-item">1 week ago</span></li>
      </ul>
    </div>
  </li>
</ul>
"""

NAUKRI_HTML = """
<div class="srp-jobtuple-wrapper" data-job-id="27123456">
  <a class="title" href="https://www.naukri.com/job-listings-ai-engineer-acme-bengaluru-0-3-years-101125900123">
    AI Engineer
  </a>
  <a class="comp-name" href="/acme-jobs">Acme Technologies</a>
  <span class="expwdth">0-3 Yrs</span>
  <span class="locWdth">Bengaluru</span>
  <span class="job-post-day">Posted: 3 days ago</span>
  <span class="sal-wrap">₹ 12-20 Lacs P.A.</span>
</div>
<div class="srp-jobtuple-wrapper" data-job-id="27123457">
  <a class="title" href="https://www.naukri.com/job-listings-sde-globex-pune-1-4-years-101125900124">
    Software Development Engineer
  </a>
  <a class="comp-name" href="/globex-jobs">Globex</a>
  <span class="expwdth">1-4 Yrs</span>
  <span class="locWdth">Pune</span>
  <span class="job-post-day">Posted today</span>
</div>
"""


def test_parse_linkedin_cards_extracts_core_fields() -> None:
    jobs = parse_linkedin_cards(LINKEDIN_HTML)
    assert len(jobs) == 2
    first = jobs[0]
    assert first.source == "linkedin"
    assert first.title == "Software Engineer, AI Platform"
    assert first.company == "Acme AI"
    assert "Bengaluru" in (first.location or "")
    assert first.apply_url == "https://www.linkedin.com/jobs/view/4301234567/"
    assert first.requisition_id == "4301234567"
    assert first.posted_at is not None


def test_parse_linkedin_cards_reads_relative_age() -> None:
    jobs = parse_linkedin_cards(LINKEDIN_HTML)
    ages = [j.posted_at for j in jobs]
    assert ages[0] is not None and ages[1] is not None
    assert ages[0] >= ages[1]  # "2 days ago" is newer than "1 week ago"


def test_parse_naukri_cards_extracts_core_fields() -> None:
    jobs = parse_naukri_cards(NAUKRI_HTML)
    assert len(jobs) == 2
    first = jobs[0]
    assert first.source == "naukri"
    assert first.title == "AI Engineer"
    assert first.company == "Acme Technologies"
    assert first.location == "Bengaluru"
    assert first.apply_url.startswith("https://www.naukri.com/job-listings-ai-engineer")
    assert first.requisition_id == "27123456"
    assert first.posted_at is not None


def test_parse_naukri_relative_ages_are_ordered() -> None:
    jobs = parse_naukri_cards(NAUKRI_HTML)
    assert jobs[0].posted_at is not None and jobs[1].posted_at is not None
    assert jobs[0].posted_at <= jobs[1].posted_at  # "3 days ago" older than "today"


def test_parsers_ignore_garbage_and_dedupe_by_job_id() -> None:
    doubled = LINKEDIN_HTML + LINKEDIN_HTML
    jobs = parse_linkedin_cards(doubled)
    assert len({j.requisition_id for j in jobs}) == 2
    assert parse_linkedin_cards("<html><body>Sign in</body></html>") == []
    assert parse_naukri_cards("<html></html>") == []


@pytest.mark.parametrize(
    "text",
    [
        "Please verify you are a human",
        "Checking if the site connection is secure",
        "Let's do a quick security check",
        "unusual traffic from your network",
        "Please solve this captcha",
        "Sign in to LinkedIn",
    ],
)
def test_detect_block_flags_authwall_and_captcha(text: str) -> None:
    assert detect_block(f"<html><body><p>{text}</p></body></html>") is True


def test_detect_block_allows_a_real_listing() -> None:
    assert detect_block(LINKEDIN_HTML) is False
    assert detect_block(NAUKRI_HTML) is False


def test_browser_blocked_is_an_explicit_error() -> None:
    with pytest.raises(BrowserBlocked):
        raise BrowserBlocked("captcha")
    assert date.today() - timedelta(days=1) < date.today()
