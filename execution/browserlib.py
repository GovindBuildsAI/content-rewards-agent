"""Chromium launch rails shared by every browser package.

`autoupload/` drives ten Brave profiles; `crweb/` drives one Chrome profile for
Content Rewards. The browser differs, the rails do not: the same SingletonLock
constraint, the same headed-only requirement, the same "a login wall is an
abort, never a prompt" rule, and the same need for a screenshot when a selector
finally moves.

The two hard constraints, stated once here rather than in each package:

  * **The target browser must be fully closed.** Chromium's SingletonLock sits
    at the user-data-dir root, not per profile, so one open window blocks every
    profile in that browser.
  * **Headed only.** Extensions do not load in headless, and headless is the
    single loudest automation signal there is.
"""

from __future__ import annotations

import subprocess
import time
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

from playwright.sync_api import Page


class BrowserError(RuntimeError):
    """Refusing to drive a browser. Never downgraded to a warning."""


class LoginRequired(BrowserError):
    """A session expired. Stop and tell the user — never type a credential."""


LAUNCH_ARGS = [
    # Without this Chromium advertises navigator.webdriver and several UIs
    # degrade or refuse to render. Standard automation hygiene on your own
    # authenticated sessions — not a fingerprint-spoofing layer, and no attempt
    # is made here to look like a different machine than it is.
    "--disable-blink-features=AutomationControlled",
    "--no-first-run",
    "--no-default-browser-check",
    "--disable-features=Translate,ChromeWhatsNewUI",
]


def process_is_running(pattern: str, root: Path) -> bool:
    """True if a browser process holds the user-data-dir.

    Falls back to the SingletonLock file when pgrep is unavailable, because a
    false "not running" here corrupts a profile.
    """
    try:
        result = subprocess.run(["pgrep", "-f", pattern], capture_output=True, text=True)
    except FileNotFoundError:
        return (root / "SingletonLock").exists()
    return result.returncode == 0 and bool(result.stdout.strip())


def assert_can_launch(*, binary: Path, root: Path, pattern: str, name: str, env_var: str) -> None:
    """Every reason a launch would fail, checked before the run starts."""
    if not binary.exists():
        raise BrowserError(f"{name} binary not found at {binary}. Set {env_var} in .env.")
    if not root.is_dir():
        raise BrowserError(f"{name} user-data-dir not found at {root}.")
    if process_is_running(pattern, root):
        raise BrowserError(
            f"{name} is running. Chromium's SingletonLock covers the whole "
            f"user-data-dir, not one profile, so every profile is blocked while "
            f"any {name} window is open. Quit {name} entirely and re-run."
        )


@contextmanager
def dir_lock(lock_dir: Path, key: str):
    """One run per profile. Two contexts on one profile dir corrupts it."""
    lock_dir.mkdir(parents=True, exist_ok=True)
    path = lock_dir / f"{key.replace(' ', '_').replace('/', '_')}.lock"
    if path.exists():
        age = time.time() - path.stat().st_mtime
        raise BrowserError(
            f"{key} is locked by another run ({age / 60:.0f}m old, {path}). "
            f"If that run is dead, delete the lock file."
        )
    path.write_text(f"{datetime.now().isoformat()}\n")
    try:
        yield
    finally:
        path.unlink(missing_ok=True)


LOGIN_MARKERS = (
    "/accounts/login",
    "accounts.google.com/signin",
    "accounts.google.com/servicelogin",
    "/login",
    "/signin",
    "/sign-in",
)

CHECKPOINT_PHRASES = (
    "confirm you're human",
    "confirm you are human",
    "suspicious login",
    "verify it's you",
)


def looks_like_login(page: Page) -> str:
    """The login marker that matched, or "". Callers decide how loudly to fail."""
    url = (page.url or "").lower()
    for marker in LOGIN_MARKERS:
        if marker in url:
            return marker
    return ""


def looks_like_checkpoint(page: Page) -> str:
    """The checkpoint phrase that matched, or ""."""
    try:
        body = (page.content() or "").lower()
    except Exception:
        return ""
    for phrase in CHECKPOINT_PHRASES:
        if phrase in body:
            return phrase
    return ""


def capture(page: Page, directory: Path, label: str) -> Path | None:
    """Screenshot + HTML on failure. Selector breakage is the expected failure
    mode of this whole approach, and it is undebuggable without these."""
    try:
        directory.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%H%M%S")
        shot = directory / f"{stamp}_{label}.png"
        page.screenshot(path=str(shot), full_page=False)
        (directory / f"{stamp}_{label}.html").write_text(page.content(), errors="replace")
        return shot
    except Exception:
        return None  # never let diagnostics mask the real error
