"""LaTeX safety + resume engine tests (rendering, compilation, validation, ATS)."""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from job_apply.models import JobPosting, ResumeDoc, SkillEntry
from job_apply.resume import compile as compile_mod
from job_apply.resume.ats import ATSContext, score_doc, suggest_keyword_additions
from job_apply.resume.builder import build_resume_doc, date_range
from job_apply.resume.latex import doc_plain_text, render_tex
from job_apply.resume.validate import validate_pdf
from job_apply.safety import DisclosureError, TexInjectionError, latex_escape, latex_url
from job_apply.select_achievements import select


def _job(title: str = "AI Engineer", text: str = "Python, LLM, LiveKit, DSPy") -> JobPosting:
    return JobPosting(
        id="greenhouse:acme:1",
        source="greenhouse",
        source_url="https://boards.greenhouse.io/acme/jobs/1",
        apply_url="https://boards.greenhouse.io/acme/jobs/1",
        company="Acme",
        title=title,
        location="Bengaluru, India",
        description_text=text,
    )


@pytest.mark.parametrize(
    "raw",
    [
        "100% growth_bonus #1 $5 & {braces} ~tilde ^caret",
        "\\input{/etc/passwd}",
        "\\write18{rm -rf /}",
        "\\href{javascript:alert(1)}{click}",
        "text with \\end{document} injection",
        "unicode — dash ‘quotes’ “double”",
    ],
)
def test_latex_escaping_is_total(raw: str) -> None:
    escaped = latex_escape(raw)
    assert "\\input" not in escaped
    assert "\\write18" not in escaped
    assert "\\end{document}" not in escaped
    # every backslash in output must start a known escape sequence
    for match in __import__("re").finditer(r"\\[A-Za-z]+", escaped):
        token = match.group(0)
        assert token in {"\\textbackslash", "\\&", "\\%", "\\$", "\\#", "\\_", "\\{", "\\}", "\\textasciitilde", "\\textasciicircum", "\\href"}


def test_latex_url_rejects_non_http() -> None:
    with pytest.raises(ValueError):
        latex_url("javascript:alert(1)")
    assert latex_url("https://example.com/a#b") .endswith("#b")


def test_escape_rejects_non_string() -> None:
    with pytest.raises(TexInjectionError):
        latex_escape(123)  # type: ignore[arg-type]


def test_render_contains_no_confidential_terms(kb) -> None:
    job = _job()
    selection, achievements = select(job, kb)
    doc = build_resume_doc(job, kb, selection)
    tex = render_tex(doc, font_dir=compile_mod.FONT_DIR)
    lowered = tex.lower()
    for term in ("itaap", "cbot", "philips.com", "irhs"):
        assert term not in lowered
    assert achievements


def test_disclosure_gate_blocks_leaks(kb) -> None:
    doc = ResumeDoc(name="Tejas", contact_items=[], projects=[])
    doc.skills = [SkillEntry(label="X", values="built the ITAAP gateway")]
    with pytest.raises(DisclosureError):
        render_tex(doc)


def test_selection_is_job_specific(kb) -> None:
    ai_job = _job("AI Engineer", "LLM agents, DSPy, prompt optimisation, voice AI, LiveKit")
    back_job = _job("Backend Engineer", "Java, Spring Boot, REST APIs, microservices, Kafka, Kubernetes")
    ai_sel, ai_ach = select(ai_job, kb)
    back_sel, back_ach = select(back_job, kb)
    assert {a.id for a in ai_ach} != {a.id for a in back_ach}
    ai_text = " ".join(sum(ai_sel.experience_bullets.values(), []))
    back_text = " ".join(sum(back_sel.experience_bullets.values(), []))
    assert ai_text != back_text
    assert ai_sel.explanation and back_sel.explanation


def test_selection_only_uses_approved_achievements(kb) -> None:
    job = _job()
    selection, achievements = select(job, kb)
    for ach in achievements:
        assert ach.approval_state == "approved"
        assert ach.disclosure in {"public", "generalised"}


def test_employer_attribution_preserved(kb) -> None:
    job = _job()
    selection, _ = select(job, kb)
    doc = build_resume_doc(job, kb, selection)
    employers = [e.employer for e in doc.experience]
    assert employers[:1] == ["Philips"]
    assert all(e in {"Philips", "Knit", "GAOTek Inc."} for e in employers)


def test_personal_projects_appear_in_projects_section(kb) -> None:
    job = _job("Full Stack Engineer", "React Next.js authentication database cloud deployment")
    selection, _ = select(job, kb)
    doc = build_resume_doc(job, kb, selection)
    assert doc.projects
    assert all("Philips" not in p.name for p in doc.projects)


def test_date_range_format() -> None:
    assert date_range("2026-06", None, True) == "June 2026 - Present"
    assert date_range("2025-05", "2026-06") == "May 2025 - June 2026"


def test_resume_fits_one_page_and_validates(kb, tmp_path) -> None:
    if compiled := shutil.which("tectonic"):
        assert compiled
    else:
        pytest.skip("tectonic not installed")
    pytest.importorskip("pymupdf")
    job = _job()
    selection, _ = select(job, kb)
    doc = build_resume_doc(job, kb, selection)
    tex = render_tex(doc, font_dir=compile_mod.FONT_DIR)
    result = compile_mod.compile_tex(tex, tmp_path, "Tejas_Abhuday_Pandey_AI_Engineer_Resume")
    assert result.pdf_path.exists()
    assert result.page_bytes > 5000
    validation = validate_pdf(result.pdf_path, expected=doc)
    assert validation.page_count == 1
    assert validation.passed, validation.failures
    text = __import__("job_apply.resume.validate", fromlist=["extract_text"]).extract_text(result.pdf_path)
    assert "Tejas Abhuday Pandey" in text
    assert "tejasabhuday@gmail.com" in text
    assert "EDUCATION" in text and "EXPERIENCE" in text
    assert "Philips" in text


def test_ats_improves_with_evidenced_keywords(kb) -> None:
    job = _job(
        "AI Engineer",
        "Required: Python, LLM, LiveKit, DSPy, GEPA, prompt optimisation, agent orchestration. "
        "Must have 1+ years experience. Preferred: Kubernetes, SonarQube.",
    )
    ctx = ATSContext(job=job, kb=kb, scoring=__import__("job_apply.config", fromlist=["load_settings"]).load_settings().scoring)
    baseline = ResumeDoc(name=kb.contact.full_name, contact_items=[], skills=[])
    baseline_score = score_doc(baseline, ctx)
    selection, _ = select(job, kb)
    tailored = build_resume_doc(job, kb, selection)
    tailored_score = score_doc(tailored, ctx)
    assert tailored_score.total > baseline_score.total
    assert tailored_score.total >= 65
    additions = suggest_keyword_additions(baseline_score, kb)
    assert additions


def test_ats_never_fabricates(kb) -> None:
    """Keywords the knowledge base does not evidence must not be suggested."""

    job = _job("Blockchain Engineer", "Required: Solidity, Rust, zero-knowledge proofs")
    ctx = ATSContext(job=job, kb=kb, scoring=__import__("job_apply.config", fromlist=["load_settings"]).load_settings().scoring)
    score = score_doc(ResumeDoc(name="T", contact_items=[]), ctx)
    additions = suggest_keyword_additions(score, kb)
    for term in additions:
        assert term.lower() in " ".join(s.name.lower() for s in kb.skills) or term.lower() in __import__(
            "job_apply.resume.ats", fromlist=["_achievement_text"]
        )._achievement_text(kb)


def test_plain_text_projection(kb) -> None:
    job = _job()
    selection, _ = select(job, kb)
    doc = build_resume_doc(job, kb, selection)
    text = doc_plain_text(doc)
    assert "Tejas Abhuday Pandey" in text
    assert "Languages" in text


def test_validation_fails_on_two_pages(kb, tmp_path) -> None:
    pytest.importorskip("pymupdf")
    import pymupdf

    pdf = tmp_path / "two_page.pdf"
    doc = pymupdf.open()
    doc.new_page()
    doc.new_page()
    doc.set_metadata({})
    doc.save(pdf)
    result = validate_pdf(pdf)
    assert not result.passed
    assert any("page count" in f for f in result.failures)


def test_repo_templates_not_generic(tmp_path) -> None:
    """The shipped template must keep the original CV's design markers."""

    template = (Path(__file__).resolve().parent.parent / "assets" / "templates" / "master_resume.tex.j2").read_text()
    for marker in ("letterpaper", "26.8", "cvheading", "0.4pt", "left=36pt", "Carlito"):
        assert marker in template
