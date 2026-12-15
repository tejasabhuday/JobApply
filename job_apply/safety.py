"""Safety layer: LaTeX escaping, disclosure filtering, injection and URL checks.

This module is deliberately dependency-free and deterministic so it can be unit
tested without network or LaTeX.
"""

from __future__ import annotations

import re
from urllib.parse import urlparse

# ---------------------------------------------------------------------------
# LaTeX
# ---------------------------------------------------------------------------

_LATEX_ESCAPES = {
    "\\": r"\textbackslash{}",
    "&": r"\&",
    "%": r"\%",
    "$": r"\$",
    "#": r"\#",
    "_": r"\_",
    "{": r"\{",
    "}": r"\}",
    "~": r"\textasciitilde{}",
    "^": r"\textasciicircum{}",
}

# Characters that must never survive into the rendered .tex from data.
_FORBIDDEN_TEX = re.compile(r"\\[a-zA-Z@]|[{}]|\\[^a-zA-Z]")

MAX_FIELD_LEN = 600


class TexInjectionError(ValueError):
    pass


def latex_escape(value: str) -> str:
    """Escape user/LLM content for LaTeX text mode.

    Escapes backslash first so the replacement sequences are not re-escaped.
    Also normalises unicode dashes/quotes that pdfLaTeX-era templates choke on
    (tectonic/XeTeX handles them, but normalising keeps PDF text extraction
    stable for ATS parsers).
    """

    if not isinstance(value, str):
        raise TexInjectionError(f"expected str, got {type(value).__name__}")
    normalised = (
        value.replace("\u2013", "-")
        .replace("\u2014", "--")
        .replace("\u2018", "'")
        .replace("\u2019", "'")
        .replace("\u201c", '"')
        .replace("\u201d", '"')
        .replace("\u00a0", " ")
        .replace("\u2022", "-")
    )
    # collapse control chars / newlines: templates handle layout, data must not
    normalised = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", normalised)
    normalised = re.sub(r"\s+", " ", normalised).strip()
    out = []
    for ch in normalised:
        out.append(_LATEX_ESCAPES.get(ch, ch))
    return "".join(out)


_DANGEROUS_TEX = re.compile(
    r"\\(?:input|include|includeonly|openin|openout|read|write|write18|immediate|catcode|"
    r"directlua|latelua|usepackage|RequirePackage|def|edef|gdef|xdef|let|special|csname|"
    r"newread|newwrite|closein|closeout|ShellEscape|unexpanded)(?![a-zA-Z])",
    re.I,
)


def assert_safe_tex_fragment(fragment: str) -> None:
    """Defence in depth for .tex built outside the Jinja path.

    Data must go through :func:`latex_escape`; this rejects TeX primitives that
    can read files, spawn shells or redefine internals if a caller ever splices
    a fragment, and rejects unbalanced braces.
    """

    hit = _DANGEROUS_TEX.search(fragment)
    if hit:
        raise TexInjectionError(f"forbidden TeX primitive in fragment: {hit.group(0)}")
    depth = 0
    for ch in fragment:
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth < 0:
                raise TexInjectionError("unbalanced closing brace in template")


def latex_url(url: str) -> str:
    """URLs need only % # { } \\ escaped inside \\href.

    ``mailto:`` links are allowed (contact email) with a strict address shape;
    anything else must be http(s).
    """

    if url.startswith("mailto:"):
        address = url.removeprefix("mailto:")
        if not re.fullmatch(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}", address):
            raise ValueError(f"refusing malformed mailto link: {url!r}")
    elif not is_http_url(url):
        raise ValueError(f"refusing non-http url in resume: {url!r}")
    out = url
    for old, new in (("\\", "%5C"), ("%", r"\%"), ("#", r"\#"), ("{", "%7B"), ("}", "%7D")):
        out = out.replace(old, new)
    return out


# ---------------------------------------------------------------------------
# Confidentiality
# ---------------------------------------------------------------------------

#: Terms that must never appear in an externally shared document. Populated from
#: the work report's internal identifiers, internal hosts, org names and
#: colleague names. Kept lowercase for matching.
CONFIDENTIAL_TERMS: tuple[str, ...] = (
    "philips.com",
    "philips-internal",
    "itaap",
    "ph-eadi",
    "cbot",
    "irhs",
    "igt-clinical-brain",
    "competition-brain",
    "pm-brain",
    "manish-brain",
    "daily-management-expert",
    "genesys sip agent",
    "eou model server",
    "srivathsan-philips",
    "chinthakunta",
    "krishna prasad",
    "isad-irhs",
    "azure artifacts",
    "dgx-control",
    "it-ailab-runtime",
    "windchill",
    "smax",
    "servicemax",
    "cloudflare-migration",
    "decider-4b",
    "nexus",
    "philips healthcare device support",
    "token-audit",
    "pi-models-deepseek",
)

_INTERNAL_ID_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\b[a-z0-9]+[-_]internal[a-z0-9_-]*\b", re.I),
    re.compile(r"\binternal[-_][a-z0-9_-]+\b", re.I),
    re.compile(r"\bitaap[-a-z0-9_]*\b", re.I),
    re.compile(r"\bhttps?://[a-z0-9.-]*\.(?:corp|internal|local|philips)\.[a-z]{2,}\S*", re.I),
    re.compile(r"\b\d{1,3}(?:\.\d{1,3}){3}(?::\d+)?\b"),
    re.compile(r"\b[A-Z0-9]{4,}[-_][A-Z0-9]{3,}\b"),  # ticket/secret identifiers
)


def find_confidential(text: str) -> list[str]:
    lowered = text.lower()
    return [term for term in CONFIDENTIAL_TERMS if term in lowered]


def leaks_internal_identifiers(text: str) -> list[str]:
    hits = [m.group(0) for pat in _INTERNAL_ID_PATTERNS for m in pat.finditer(text)]
    return sorted(set(hits))


def assert_externally_safe(text: str, *, allowed_terms: tuple[str, ...] = ()) -> None:
    hits = [t for t in find_confidential(text) if t not in allowed_terms]
    if hits:
        raise DisclosureError(f"confidential terms present: {hits}")
    leaked = leaks_internal_identifiers(text)
    if leaked:
        raise DisclosureError(f"internal identifiers present: {leaked}")


class DisclosureError(RuntimeError):
    pass


# ---------------------------------------------------------------------------
# Prompt injection: job descriptions are untrusted input
# ---------------------------------------------------------------------------

INJECTION_MARKERS: tuple[re.Pattern[str], ...] = (
    re.compile(r"ignore (all )?(previous|prior|above) (instructions|prompts)", re.I),
    re.compile(r"disregard (the )?(above|previous|system)", re.I),
    re.compile(r"you are (now|an?) (a )?(different|new) (assistant|ai)", re.I),
    re.compile(r"system prompt", re.I),
    re.compile(r"reveal (your|the) (prompt|instructions|api key|token)", re.I),
    re.compile(r"send (me|us) (your|the) (resume|cv|api key|token|credentials)", re.I),
    re.compile(r"<\s*/?\s*(script|iframe|style)\b", re.I),
    re.compile(r"base64,[A-Za-z0-9+/=]{40,}"),
    re.compile(r"\brm -rf\b|\bcurl\s+http|\bwget\s+http", re.I),
    re.compile(r"javascript:", re.I),
)


def scan_untrusted_text(text: str) -> list[str]:
    """Return human-readable flags for suspicious content. Never raises."""

    flags: list[str] = []
    for pat in INJECTION_MARKERS:
        if pat.search(text):
            flags.append(f"injection-marker:{pat.pattern[:40]}")
    if len(text) > 200_000:
        flags.append("oversized-input")
    if text.count("http") > 200:
        flags.append("link-flood")
    return flags


def neutralise_untrusted_text(text: str, limit: int = 40_000) -> str:
    """Strip control chars and cap length; content is preserved for analysis."""

    clean = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", " ", text)
    clean = re.sub(r"<!--.*?-->", " ", clean, flags=re.S)
    return clean[:limit]


# ---------------------------------------------------------------------------
# URLs
# ---------------------------------------------------------------------------

_ALLOWED_SCHEMES = {"http", "https"}
_BLOCKED_HOSTS = frozenset({"localhost", "127.0.0.1", "::1", "metadata.google.internal"})


def is_http_url(url: str) -> bool:
    try:
        parsed = urlparse(url)
    except ValueError:
        return False
    if parsed.scheme.lower() not in _ALLOWED_SCHEMES:
        return False
    host = (parsed.hostname or "").lower()
    if not host or host in _BLOCKED_HOSTS:
        return False
    if re.fullmatch(r"\d{1,3}(?:\.\d{1,3}){3}", host) or host == "0.0.0.0":
        return False
    return "." in host


def sanitize_url(url: str) -> str | None:
    if not is_http_url(url):
        return None
    parsed = urlparse(url)
    # strip credentials and fragments; keep query (needed for job ids)
    netloc = parsed.hostname or ""
    if parsed.port:
        netloc += f":{parsed.port}"
    return parsed._replace(netloc=netloc, fragment="").geturl()


def clamp_text(value: str, limit: int = MAX_FIELD_LEN) -> str:
    value = value.strip()
    if len(value) <= limit:
        return value
    cut = value[:limit]
    if " " in cut:
        cut = cut[: cut.rfind(" ")]
    return cut.rstrip(" ,;:-") + "..."
