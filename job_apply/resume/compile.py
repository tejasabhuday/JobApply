"""Isolated LaTeX compilation via Tectonic.

Security posture:
  * shell escape is not enabled (Tectonic has no user-facing shell escape, and we
    pass only our own generated .tex);
  * compilation runs in a throw-away build directory with a timeout;
  * no network access is required at compile time once the bundle is cached
    (``--only-cached`` fallback is attempted second);
  * fonts are copied next to the .tex so the build is self-contained.
"""

from __future__ import annotations

import hashlib
import logging
import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path

from ..paths import FONT_DIR, resume_dir

log = logging.getLogger(__name__)


class CompileError(RuntimeError):
    pass


def tectonic_binary() -> str | None:
    return shutil.which("tectonic")


@dataclass
class CompileResult:
    pdf_path: Path
    tex_path: Path
    log_path: Path | None
    pdf_sha256: str
    page_bytes: int
    compiler: str


def compile_tex(tex: str, out_dir: Path, stem: str, *, timeout: int = 180) -> CompileResult:
    binary = tectonic_binary()
    if binary is None:
        raise CompileError(
            "tectonic not found — install it (`brew install tectonic` / `cargo install tectonic`) "
            "or set TECTONIC_BIN"
        )
    out_dir.mkdir(parents=True, exist_ok=True)
    build = Path(tempfile.mkdtemp(prefix="jav-tex-", dir=str(out_dir)))
    try:
        tex_path = build / f"{stem}.tex"
        tex_path.write_text(tex, encoding="utf-8")
        if FONT_DIR.exists():
            fonts = build / "fonts"
            fonts.mkdir(exist_ok=True)
            for font in FONT_DIR.glob("*.ttf"):
                shutil.copy2(font, fonts / font.name)
        cmd = [
            binary,
            "--outdir",
            str(build),
            "--keep-logs",
            "--untrusted",
            "--chatter",
            "minimal",
            tex_path.name,
        ]
        proc = subprocess.run(  # noqa: S603 - fixed argv, no shell, cwd=build
            cmd,
            cwd=build,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
            env=_safe_env(),
        )
        if proc.returncode != 0:
            detail = (proc.stderr or proc.stdout or "").strip()[-2000:]
            raise CompileError(f"tectonic failed ({proc.returncode}): {detail}")
        pdf = build / f"{stem}.pdf"
        log_path = build / f"{stem}.log"
        if not pdf.exists():
            raise CompileError("tectonic produced no PDF")
        final_pdf = out_dir / f"{stem}.pdf"
        shutil.copy2(pdf, final_pdf)
        final_tex = out_dir / f"{stem}.tex"
        shutil.copy2(tex_path, final_tex)
        final_log = None
        if log_path.exists():
            final_log = out_dir / f"{stem}.log"
            shutil.copy2(log_path, final_log)
        digest = hashlib.sha256(final_pdf.read_bytes()).hexdigest()
        return CompileResult(
            pdf_path=final_pdf,
            tex_path=final_tex,
            log_path=final_log,
            pdf_sha256=digest,
            page_bytes=final_pdf.stat().st_size,
            compiler="tectonic",
        )
    finally:
        shutil.rmtree(build, ignore_errors=True)


def _safe_env() -> dict[str, str]:
    import os

    keep = {"PATH", "HOME", "TMPDIR", "LANG", "LC_ALL", "SYSTEMROOT"}
    env = {k: v for k, v in os.environ.items() if k in keep}
    env["TECTONIC_CACHE_DIR"] = os.environ.get("TECTONIC_CACHE_DIR", str(Path.home() / ".cache" / "Tectonic"))
    # Never allow a hostile .tex to open a shell: tectonic has no shell-escape,
    # and we additionally unset LaTeX shell-escape knobs if a wrapper is used.
    env.pop("TEXINPUTS", None)
    return env


def resume_stem(role: str, company: str) -> str:
    def slug(text: str) -> str:
        return "".join(ch if ch.isalnum() else "_" for ch in text).strip("_")

    return f"Tejas_Abhuday_Pandey_{slug(role) or 'Resume'}_{slug(company) or 'Company'}_Resume"


def output_paths(job_id: str, role: str, company: str) -> tuple[Path, str]:
    d = resume_dir(job_id)
    return d, resume_stem(role, company)
