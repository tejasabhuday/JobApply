"""Deterministic LaTeX rendering from a validated ``ResumeDoc``.

The LLM never writes LaTeX. It writes structured content; this module escapes it
and renders a fixed template.
"""

from __future__ import annotations

import re
from pathlib import Path

from jinja2 import Environment, FileSystemLoader, StrictUndefined, select_autoescape

from ..models import ResumeDoc
from ..paths import TEMPLATE_DIR
from ..safety import DisclosureError, assert_externally_safe, latex_escape, latex_url

TEMPLATE_NAME = "master_resume.tex.j2"


class TemplateError(RuntimeError):
    pass


def _env(template_dir: Path | None = None) -> Environment:
    # The rendered document is LaTeX, not HTML: escaping is done explicitly by
    # ``latex_escape`` before values reach the template, so HTML autoescaping
    # would corrupt commands. ``select_autoescape`` is used explicitly instead
    # of a bare False to make that decision reviewable.
    return Environment(
        loader=FileSystemLoader(str(template_dir or TEMPLATE_DIR)),
        undefined=StrictUndefined,
        autoescape=select_autoescape(enabled_extensions=("html", "htm", "xml"), default=False),
        trim_blocks=True,
        lstrip_blocks=True,
        keep_trailing_newline=True,
    )


def font_setup(font_dir: Path | None = None) -> str:
    """Return the ``\\setmainfont`` line, preferring Carlito (Calibri metrics)."""

    if font_dir and (font_dir / "Carlito-Regular.ttf").exists():
        return (
            r"\setmainfont{Carlito}[Path=./fonts/, Extension=.ttf, "
            r"UprightFont=Carlito-Regular, BoldFont=Carlito-Bold, "
            r"ItalicFont=Carlito-Italic, BoldItalicFont=Carlito-BoldItalic, Scale=1.0]"
        )
    # Fallback: Arial exists on macOS/Windows; Liberation Sans on Linux.
    return r"\IfFontExistsTF{Arial}{\setmainfont{Arial}}{\setmainfont{Liberation Sans}}"


def _contact_line(doc: ResumeDoc) -> str:
    parts: list[str] = []
    for item in doc.contact_items:
        text = latex_escape(item.text)
        if item.url:
            text = rf"\href{{{latex_url(item.url)}}}{{{text}}}"
        parts.append(text)
    return r"{\fontsize{10.1}{12}\selectfont\textit{|}}".join(f" {p} " for p in parts).strip()


def render_tex(doc: ResumeDoc, *, font_dir: Path | None = None, template_dir: Path | None = None) -> str:
    """Render the .tex source. Raises DisclosureError on confidential content."""

    # Confidentiality gate applies to the *rendered data*, not the template.
    blob = " ".join(
        [
            doc.name,
            *[i.text for i in doc.contact_items],
            *[e.institution + " " + e.degree_line + " " + " ".join(e.bullets) for e in doc.education],
            *[x.employer + " " + " ".join(r.title for r in x.roles) + " " + " ".join(x.bullets) for x in doc.experience],
            *[p.name + " " + p.description for p in doc.projects],
            *[s.values for s in doc.skills],
        ]
    )
    assert_externally_safe(blob)

    sections = []
    for kind in ("education", "experience", "projects", "skills"):
        entries = getattr(doc, kind)
        if not entries:
            continue
        title = doc.section_titles.get(kind, kind.upper())
        sections.append(
            {
                "kind": kind,
                "title": latex_escape(title),
                "entries": [_escape_entry(kind, e) for e in entries],
            }
        )

    env = _env(template_dir)
    try:
        template = env.get_template(TEMPLATE_NAME)
    except Exception as exc:  # pragma: no cover - missing install
        raise TemplateError(f"template {TEMPLATE_NAME} unavailable: {exc}") from exc
    tex = template.render(
        name=latex_escape(doc.name),
        contact_line=_contact_line(doc),
        sections=sections,
        font_setup=font_setup(font_dir),
    )
    if re.search(r"\{\{\s*(name|contact_line|font_setup|section|e\.|p\.|s\.|r\.)", tex):
        raise TemplateError("unrendered template variable survived rendering")
    return tex


def _escape_entry(kind: str, entry: object) -> dict[str, object]:
    from ..models import EducationEntry, ExperienceEntry, ProjectEntry, SkillEntry

    if isinstance(entry, EducationEntry):
        return {
            "institution": latex_escape(entry.institution),
            "location": latex_escape(entry.location),
            "degree_line": latex_escape(entry.degree_line),
            "date_line": latex_escape(entry.date_line),
            "bullets": [latex_escape(b) for b in entry.bullets],
        }
    if isinstance(entry, ExperienceEntry):
        return {
            "employer": latex_escape(entry.employer),
            "location": latex_escape(entry.location),
            "roles": [
                {"title": latex_escape(r.title), "dates": latex_escape(r.dates), "indent": r.indent}
                for r in entry.roles
            ],
            "bullets": [latex_escape(b) for b in entry.bullets],
        }
    if isinstance(entry, ProjectEntry):
        return {"name": latex_escape(entry.name), "description": latex_escape(entry.description)}
    if isinstance(entry, SkillEntry):
        # NB: key names must not collide with dict methods (``values`` is a
        # bound method in Jinja attribute lookup and silently rendered as
        # "<built-in method values of dict object>" before this fix).
        return {"label": latex_escape(entry.label), "text": latex_escape(entry.values)}
    raise TemplateError(f"unsupported entry type for {kind}: {type(entry).__name__}")


def doc_plain_text(doc: ResumeDoc) -> str:
    """Plain-text projection used by the ATS evaluator (deterministic)."""

    lines = [doc.name, " ".join(i.text for i in doc.contact_items)]
    titles = doc.section_titles
    if doc.education:
        lines.append(titles.get("education", "EDUCATION"))
        for e in doc.education:
            lines += [e.institution, e.location, e.degree_line, e.date_line, *e.bullets]
    if doc.experience:
        lines.append(titles.get("experience", "EXPERIENCE"))
        for x in doc.experience:
            lines += [x.employer, x.location]
            for r in x.roles:
                lines += [r.title, r.dates]
            lines += x.bullets
    if doc.projects:
        lines.append(titles.get("projects", "PROJECTS"))
        for p in doc.projects:
            lines.append(f"{p.name}: {p.description}")
    if doc.skills:
        lines.append(titles.get("skills", "SKILLS"))
        for s in doc.skills:
            lines.append(f"{s.label}: {s.values}")
    return "\n".join(line for line in lines if line)


__all__ = ["TEMPLATE_NAME", "TemplateError", "DisclosureError", "doc_plain_text", "font_setup", "render_tex"]
