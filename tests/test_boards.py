"""Tests for per-board widget handlers (Greenhouse comboboxes, file chooser upload).

Only the pure decision logic is tested here; the Playwright driving is exercised
against live boards. Matching rules mirror fill_labelled_selects: a verified
answer may answer a question, otherwise nothing is guessed.
"""

from __future__ import annotations

from job_apply.boards import (
    combobox_choice,
    is_dead_job,
    is_greenhouse,
    match_answer_for_label,
)

VALUES = {
    "notice_period_days": "15",
    "total_experience_years": "1.5",
    "willing_to_relocate": "yes",
    "is_current_student": "no",
    "current_location": "Bengaluru",
}


def test_match_answer_for_experience_question():
    pair = match_answer_for_label("Years of Work Experience*", VALUES)
    assert pair is not None
    key, value = pair
    assert key == "total_experience_years"
    assert value == "1.5"


def test_match_answer_for_notice_question():
    pair = match_answer_for_label("Notice Period (in days)*", VALUES)
    assert pair is not None
    key, _ = pair
    assert key == "notice_period_days"


def test_match_answer_for_relocate_question():
    pair = match_answer_for_label("Are you willing to relocate?", VALUES)
    assert pair is not None
    key, value = pair
    assert key == "willing_to_relocate"
    assert value == "yes"


def test_match_answer_for_student_question():
    pair = match_answer_for_label("Are you currently a student?*", VALUES)
    assert pair is not None
    key, _ = pair
    assert key == "is_current_student"


def test_no_match_for_unanswerable_question():
    assert match_answer_for_label("Are you authorised to work in the US?", VALUES) is None
    assert match_answer_for_label("Where did you grow up?", VALUES) is None
    assert match_answer_for_label("", VALUES) is None


def test_combobox_choice_rounds_experience_down():
    options = ["0", "1", "2", "3", "4", "5+"]
    assert combobox_choice(options, "1.5") == "1"


def test_combobox_choice_yes_no():
    assert combobox_choice(["Yes", "No"], "yes") == "Yes"
    assert combobox_choice(["yes", "no"], "no") == "no"


def test_combobox_choice_notice_days():
    options = ["Select...", "15 days or less", "30 days", "60 days", "90 days"]
    assert combobox_choice(options, "15") == "15 days or less"


def test_combobox_choice_never_invents():
    assert combobox_choice(["Select...", "Remote only", "On-site only"], "Bengaluru") is None
    assert combobox_choice([], "15") is None


def test_is_greenhouse_covers_all_families():
    assert is_greenhouse("https://job-boards.greenhouse.io/capco/jobs/8146628")
    assert is_greenhouse("https://boards.greenhouse.io/point72/jobs/8864085002?x=1")
    assert is_greenhouse("https://job-boards.eu.greenhouse.io/cognite/jobs/4969944101")
    assert not is_greenhouse("https://jobs.lever.co/doxel/c007d574")
    assert not is_greenhouse("https://jobs.ashbyhq.com/uptimeai/0fedf5a5")


def test_dead_job_greenhouse_error_redirect():
    assert is_dead_job("https://job-boards.greenhouse.io/capco?error=true", "Software Engineer")


def test_dead_job_board_text_markers():
    assert is_dead_job("https://jobs.lever.co/doxel/c007", "This job is no longer available.")
    assert is_dead_job("https://jobs.ashbyhq.com/x/y", "The job you are looking for has expired.")


def test_dead_job_http_status():
    assert is_dead_job("https://boards.greenhouse.io/point72/jobs/8239406002", "Bad Request", status=400)
    assert is_dead_job("https://jobs.lever.co/x/y", "Not Found", status=404)


def test_live_job_not_flagged():
    assert not is_dead_job(
        "https://job-boards.greenhouse.io/gitlab/jobs/8940982002",
        "Backend Engineer — Apply now — See our 40 open roles",
        status=200,
    )
    # "available" alone is not death; the phrase must be about availability ending.
    assert not is_dead_job("https://example.com/jobs/1", "This role is available immediately.", status=200)
