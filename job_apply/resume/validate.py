"""PDF validation: mandatory gate before any resume can be used.

Checks are structural and deterministic. A failure here means the resume is
never uploaded/attached — the pipeline downgrades the application to
``requires_candidate_input`` instead.
"""

from __future__ import annotations

import hashlib
import logging
import re
from pathlib import Path
from typing import Any, cast

from ..models import ResumeDoc, ValidationResult
from ..safety import find_confidential, leaks_internal_identifiers

log = logging.getLogger(__name__)

MAX_BYTES = 2_500_000
MIN_TEXT_CHARS = 500
REQUIRED_HEADINGS = ("EDUCATION", "EXPERIENCE", "PROJECTS")
BAD_GLYPHS = re.compile(r"[\ufffd]")


class PDFBackendMissing(RuntimeError):
    pass


def _open_pdf(path: Path):
    try:
        import pymupdf  # type: ignore
    except ImportError as exc:  # pragma: no cover - optional dependency
        raise PDFBackendMissing("pymupdf is required for PDF validation (`pip install pymupdf`)") from exc
    return pymupdf.open(path)


def extract_text(path: Path) -> str:
    doc = _open_pdf(path)
    try:
        return "\n".join(str(page.get_text()) for page in doc)
    finally:
        doc.close()


def validate_pdf(path: Path, expected: ResumeDoc | None = None, *, max_pages: int = 1) -> ValidationResult:
    checks: dict[str, bool] = {}
    failures: list[str] = []
    warnings: list[str] = []

    if not path.exists():
        return ValidationResult(passed=False, checks={"exists": False}, failures=["pdf missing"])
    data = path.read_bytes()
    checks["exists"] = True
    checks["file_size"] = 0 < len(data) <= MAX_BYTES
    if not checks["file_size"]:
        failures.append(f"pdf size {len(data)} bytes outside 0..{MAX_BYTES}")
    checks["pdf_magic"] = data[:5] == b"%PDF-"

    doc = _open_pdf(path)
    try:
        checks["page_count"] = 1 <= doc.page_count <= max_pages
        if not checks["page_count"]:
            failures.append(f"page count {doc.page_count} exceeds {max_pages}")
        text_parts: list[str] = []
        bbox_issues = 0
        overlap_issues = 0
        for page in doc:
            text_parts.append(str(page.get_text()))
            rect = page.rect
            raw_blocks = cast(list[Any], page.get_text("blocks"))
            blocks = [tuple(cast(Any, b)) for b in raw_blocks if b[6] == 0 and str(b[4]).strip()]
            for b in blocks:
                x0, y0, x1, y1 = (float(v) for v in b[:4])
                if x0 < rect.x0 - 1 or y0 < rect.y0 - 1 or x1 > rect.x1 + 1 or y1 > rect.y1 + 1:
                    bbox_issues += 1
            for i, a in enumerate(blocks):
                for b in blocks[i + 1 :]:
                    if _overlap(a, b) > 0.35:
                        overlap_issues += 1
            if not blocks:
                failures.append(f"page {page.number} has no text blocks")
        text = "\n".join(text_parts)
        checks["text_extractable"] = len(text.strip()) >= MIN_TEXT_CHARS
        if not checks["text_extractable"]:
            failures.append(f"extracted text too short ({len(text.strip())} chars)")
        checks["no_clipped_blocks"] = bbox_issues == 0
        if bbox_issues:
            failures.append(f"{bbox_issues} text blocks outside the page box")
        checks["no_overlapping_blocks"] = overlap_issues == 0
        if overlap_issues:
            warnings.append(f"{overlap_issues} overlapping text blocks")
        checks["readable_encoding"] = not BAD_GLYPHS.search(text)
        if not checks["readable_encoding"]:
            failures.append("replacement glyphs found in extracted text")
        checks["headings_present"] = all(h.lower() in text.lower() for h in REQUIRED_HEADINGS)
        if not checks["headings_present"]:
            missing = [h for h in REQUIRED_HEADINGS if h.lower() not in text.lower()]
            failures.append(f"missing standard headings: {missing}")
        if expected is not None:
            checks["contact_present"] = all(
                token in text for token in [expected.name] + [i.text for i in expected.contact_items[:1]]
            )
            if not checks["contact_present"]:
                failures.append("contact information missing from extracted text")
            checks["no_confidential_terms"] = not find_confidential(text) and not leaks_internal_identifiers(text)
            if not checks["no_confidential_terms"]:
                failures.append(
                    f"confidential content: {find_confidential(text) + leaks_internal_identifiers(text)}"
                )
            emp_names = {e.employer for e in expected.experience}
            checks["employer_attribution"] = all(name in text for name in emp_names if name)
            if not checks["employer_attribution"]:
                failures.append("employer name missing from extracted text")
            checks["dates_present"] = bool(
                re.search(r"(January|February|March|April|May|June|July|August|September|October|November|December)\s+\d{4}", text)
            )
            if not checks["dates_present"]:
                warnings.append("no month-year date strings detected")
        return ValidationResult(
            passed=not failures,
            checks=checks,
            failures=failures,
            warnings=warnings,
            page_count=doc.page_count,
            text_chars=len(text),
        )
    finally:
        doc.close()


def _overlap(a: tuple[Any, ...], b: tuple[Any, ...]) -> float:
    ax0, ay0, ax1, ay1 = (float(v) for v in a[:4])
    bx0, by0, bx1, by1 = (float(v) for v in b[:4])
    ix = max(0.0, min(ax1, bx1) - max(ax0, bx0))
    iy = max(0.0, min(ay1, by1) - max(ay0, by0))
    inter = ix * iy
    area_a = max((ax1 - ax0) * (ay1 - ay0), 1e-6)
    area_b = max((bx1 - bx0) * (by1 - by0), 1e-6)
    return inter / min(area_a, area_b)


def pdf_sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def render_preview_png(path: Path, out_png: Path, dpi: int = 96) -> Path | None:
    """Optional visual artefact for manual review."""

    try:
        doc = _open_pdf(path)
    except PDFBackendMissing:
        return None
    try:
        page = doc[0]
        pix = page.get_pixmap(dpi=dpi)
        pix.save(out_png)
        return out_png
    finally:
        doc.close()
