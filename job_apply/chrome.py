"""Use the operator's own Chrome session, without ever touching a password.

Two ways to borrow the browser that already has LinkedIn/Naukri logged in:

``copy`` (default)
    Copy the *cookie jar* of the operator's Chrome profile into
    ``private/browser-profile-chrome`` and drive it with Playwright's
    ``channel="chrome"``. Chrome holds an exclusive lock on a live profile, so
    the running profile cannot be attached to; a copy is the only way to reuse
    the session while Chrome stays open. Decryption still happens inside real
    Chrome, using the operator's own keychain entry — job-apply never reads a
    key or a password.

``cdp``
    Attach to a Chrome the operator started with ``--remote-debugging-port``,
    i.e. the live browser with the live session. No copy at all.

In both cases the browser is visible by default and nothing is submitted that
the safety policy refuses.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .paths import PRIVATE_DIR

__all__ = [
    "ChromeAccess",
    "ChromeProfile",
    "chrome_access",
    "chrome_running",
    "cookie_summary",
    "open_context",
    "sync_profile",
]

CHROME_ROOT = Path.home() / "Library" / "Application Support" / "Google" / "Chrome"
COPY_DIR = PRIVATE_DIR / "browser-profile-chrome"

#: Only what a session needs. Cache, history and extensions stay untouched.
_COPY_FILES = ("Cookies", "Cookies-journal", "Preferences", "Secure Preferences", "Login Data")
#: Playwright adds this by default, and it makes Chrome derive a *mock* key
#: instead of reading "Chrome Safe Storage" from the keychain. Every copied
#: cookie is `v10`-encrypted with the real key, so with the mock keychain Chrome
#: cannot decrypt a single one and the session is silently empty.
_IGNORE_DEFAULT_ARGS = ["--use-mock-keychain"]
#: A visible browser, and no "Chrome did not shut down correctly" bubble on a
#: copied profile — the bubble steals focus from the page under test.
_ARGS = [
    "--no-first-run",
    "--no-default-browser-check",
    "--hide-crash-restore-bubble",
    "--disable-session-crashed-bubble",
]


@dataclass(slots=True)
class ChromeProfile:
    source: Path
    dest: Path
    copied: tuple[str, ...] = ()
    cookie_hosts: dict[str, int] = field(default_factory=dict)

    @property
    def ready(self) -> bool:
        return (self.dest / "Default" / "Cookies").exists()


@dataclass(slots=True)
class ChromeAccess:
    """How to reach a browser that already holds the operator's session."""

    mode: str  # "cdp" | "copy" | "bundled"
    profile: ChromeProfile | None = None
    endpoint: str | None = None

    def describe(self) -> str:
        if self.mode == "cdp":
            return f"live Chrome over CDP at {self.endpoint}"
        if self.mode == "copy" and self.profile is not None:
            prof = self.profile
            boards = ", ".join(f"{k}={v}" for k, v in prof.cookie_hosts.items())
            return f"copied Chrome profile from {prof.source.name} ({boards or 'no board cookies'})"
        return "bundled Chromium (no Chrome session available)"


def _host_counts(cookies_db: Path) -> dict[str, int]:
    import sqlite3

    wanted = ("linkedin.com", "naukri.com", "indeed.com")
    try:
        conn = sqlite3.connect(f"file:{cookies_db}?mode=ro", uri=True)
        rows = conn.execute("SELECT host_key FROM cookies").fetchall()
        conn.close()
    except sqlite3.Error:  # locked, absent or unreadable
        return {}
    counts = dict.fromkeys(wanted, 0)
    for (host,) in rows:
        for want in wanted:
            if want in host:
                counts[want] += 1
    return {k: v for k, v in counts.items() if v}


def cookie_summary() -> dict[str, dict[str, int]]:
    """Which Chrome profile holds which job-board session (read-only)."""

    out: dict[str, dict[str, int]] = {}
    if not CHROME_ROOT.exists():
        return out
    for path in sorted(CHROME_ROOT.iterdir()):
        jar = path / "Cookies"
        if path.is_dir() and jar.exists():
            counts = _host_counts(jar)
            if counts:
                out[path.name] = counts
    return out


def chrome_running() -> bool:
    try:
        out = subprocess.run(
            ["pgrep", "-f", "Google Chrome.app/Contents/MacOS/Google Chrome"],
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError:
        return False
    return bool(out.stdout.strip())


def _cdp_endpoint(port: int = 9222) -> str | None:
    url = f"http://127.0.0.1:{port}/json/version"
    try:
        with urllib.request.urlopen(url, timeout=1.5) as resp:  # noqa: S310 - fixed loopback URL
            json.loads(resp.read().decode())
    except (OSError, ValueError, urllib.error.URLError):
        return None
    return f"http://127.0.0.1:{port}"


def sync_profile(*, dest: Path | None = None, source: Path | None = None) -> ChromeProfile:
    """Copy the profile with the most job-board sessions into a private dir."""

    if not CHROME_ROOT.exists():
        raise FileNotFoundError(f"no Chrome data directory at {CHROME_ROOT}")
    if source is not None:
        candidates = [Path(source)]
    else:
        candidates = [p for p in CHROME_ROOT.iterdir() if p.is_dir() and (p / "Cookies").exists()]
    if not candidates:
        raise FileNotFoundError("no Chrome profile with a cookie jar was found")

    def score(path: Path) -> int:
        return sum(_host_counts(path / "Cookies").values())

    src = max(candidates, key=score)
    target = Path(dest or COPY_DIR)
    (target / "Default").mkdir(parents=True, exist_ok=True)
    if (CHROME_ROOT / "Local State").exists():
        shutil.copy2(CHROME_ROOT / "Local State", target / "Local State")
    copied = []
    for name in _COPY_FILES:
        file = src / name
        if file.exists():
            shutil.copy2(file, target / "Default" / name)
            copied.append(name)
    return ChromeProfile(
        source=src,
        dest=target,
        copied=tuple(copied),
        cookie_hosts=_host_counts(target / "Default" / "Cookies"),
    )


def chrome_access(*, mode: str = "auto", cdp_port: int = 9222) -> ChromeAccess:
    """Choose the best available route to a signed-in browser."""

    if mode not in {"auto", "cdp", "copy", "bundled"}:
        raise ValueError(f"unknown chrome mode {mode!r}")
    if mode in {"auto", "cdp"}:
        endpoint = _cdp_endpoint(cdp_port)
        if endpoint:
            return ChromeAccess(mode="cdp", endpoint=endpoint)
        if mode == "cdp":
            raise RuntimeError(
                f"no Chrome debugging endpoint on port {cdp_port}. Start Chrome with "
                f"--remote-debugging-port={cdp_port} or use --chrome copy."
            )
    if mode in {"auto", "copy"}:
        profile = sync_profile()
        if profile.ready:
            return ChromeAccess(mode="copy", profile=profile)
        if mode == "copy":
            raise RuntimeError("could not copy a Chrome profile")
    return ChromeAccess(mode="bundled")


def open_context(pw: Any, access: ChromeAccess, *, headless: bool = False) -> tuple[Any, bool]:
    """Open a context for ``access``; returns ``(context, owns_context)``.

    With CDP the context belongs to the operator's live browser, so callers must
    only close the pages they opened, never the browser itself.
    """
    chromium = pw.chromium
    if access.mode == "cdp":
        browser = chromium.connect_over_cdp(access.endpoint)
        context = browser.contexts[0] if browser.contexts else browser.new_context()
        return context, False
    if access.mode == "copy" and access.profile is not None:
        context = chromium.launch_persistent_context(
            user_data_dir=str(access.profile.dest),
            channel="chrome",
            headless=headless,
            viewport={"width": 1440, "height": 1000},
            locale="en-IN",
            timezone_id="Asia/Kolkata",
            accept_downloads=False,
            args=_ARGS,
            ignore_default_args=_IGNORE_DEFAULT_ARGS,
        )
        return context, True
    context = chromium.launch_persistent_context(
        user_data_dir=str(PRIVATE_DIR / "browser-profile-fallback"),
        headless=headless,
        viewport={"width": 1440, "height": 1000},
        locale="en-IN",
        accept_downloads=False,
    )
    return context, True


def close_context(context: Any, owns_context: bool) -> None:
    """Close what we opened; leave the operator's live browser alone."""

    if not owns_context:
        return
    try:
        context.close()
    except Exception:  # noqa: BLE001 - teardown noise must not fail a run
        pass
