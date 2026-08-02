"""Playwright over the real Brave profiles, with the rails that make it safe.

Why this works at all: `page.set_input_files()` writes a path straight into the
`<input type="file">` over CDP. The native macOS picker never opens, so the
folder-grouping problem that shaped the manual flow simply does not exist — a
job carries its own absolute path and nothing has to be "selected".

Why a persistent context: the ten profiles are already authenticated by the
user. Pointing Chromium at the same user-data-dir inherits those sessions, so
nothing here ever sees a password. That is a hard rule, enforced in
`assert_logged_in()`: a login wall is an abort, never a prompt to fill in.

Two constraints inherited from Chromium and stated honestly:

  * **All of Brave must be closed.** The SingletonLock is at the user-data-dir
    root, not per profile, so one open Brave window blocks every profile.
  * **Headed only.** Extensions do not load in headless, and headless is the
    single loudest automation signal there is.
"""

from __future__ import annotations

import subprocess
import time
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

from playwright.sync_api import BrowserContext, Page, sync_playwright

from .profiles import ProfileBinding
from .settings import (
    ACTION_TIMEOUT_MS,
    ARTIFACT_DIR,
    BRAVE_BINARY,
    BRAVE_ROOT,
    LOCK_DIR,
    NAV_TIMEOUT_MS,
    SLOW_MO_MS,
)


class BrowserError(RuntimeError):
    """Refusing to drive a browser. Never downgraded to a warning."""


class LoginRequired(BrowserError):
    """A session expired. Stop and tell the user — never type a credential."""


# --- Preconditions ----------------------------------------------------------


def brave_is_running() -> bool:
    """True if any Brave process holds the user-data-dir."""
    try:
        result = subprocess.run(
            ["pgrep", "-f", "Brave Browser"], capture_output=True, text=True
        )
    except FileNotFoundError:
        return (BRAVE_ROOT / "SingletonLock").exists()
    return result.returncode == 0 and bool(result.stdout.strip())


def assert_can_launch() -> None:
    """Every reason a launch would fail, checked before the batch starts."""
    if not BRAVE_BINARY.exists():
        raise BrowserError(
            f"Brave binary not found at {BRAVE_BINARY}. Set BRAVE_BINARY in .env."
        )
    if not BRAVE_ROOT.is_dir():
        raise BrowserError(f"Brave user-data-dir not found at {BRAVE_ROOT}.")
    if brave_is_running():
        raise BrowserError(
            "Brave is running. Chromium's SingletonLock covers the whole "
            "user-data-dir, not one profile, so every profile is blocked while "
            "any Brave window is open. Quit Brave entirely and re-run."
        )


# --- Per-profile lock -------------------------------------------------------


@contextmanager
def profile_lock(binding: ProfileBinding):
    """One run per profile. Two contexts on one profile dir corrupts it."""
    LOCK_DIR.mkdir(parents=True, exist_ok=True)
    path = LOCK_DIR / f"{binding.profile_dir.replace(' ', '_')}.lock"
    if path.exists():
        age = time.time() - path.stat().st_mtime
        raise BrowserError(
            f"{binding.profile_dir} is locked by another run ({age / 60:.0f}m old, "
            f"{path}). If that run is dead, delete the lock file."
        )
    path.write_text(f"{datetime.now().isoformat()}\n")
    try:
        yield
    finally:
        path.unlink(missing_ok=True)


# --- Launch -----------------------------------------------------------------

LAUNCH_ARGS = [
    # Without this Chromium advertises navigator.webdriver and several upload
    # UIs degrade or refuse to render. Standard automation hygiene on your own
    # authenticated sessions — not a fingerprint-spoofing layer, and no attempt
    # is made here to look like a different machine than it is.
    "--disable-blink-features=AutomationControlled",
    "--no-first-run",
    "--no-default-browser-check",
    "--disable-features=Translate,ChromeWhatsNewUI",
    # Brave-specific noise that otherwise steals focus on first launch.
    "--disable-brave-update",
]


@contextmanager
def profile_context(binding: ProfileBinding, *, slow_mo_ms: int = SLOW_MO_MS):
    """A Playwright context bound to one niche's real Brave profile."""
    assert_can_launch()

    with profile_lock(binding):
        with sync_playwright() as playwright:
            context: BrowserContext = playwright.chromium.launch_persistent_context(
                user_data_dir=str(BRAVE_ROOT),
                executable_path=str(BRAVE_BINARY),
                headless=False,           # extensions + detection; see module docstring
                slow_mo=slow_mo_ms,
                accept_downloads=False,
                args=[*LAUNCH_ARGS, f"--profile-directory={binding.profile_dir}"],
                viewport={"width": 1440, "height": 900},
            )
            context.set_default_timeout(ACTION_TIMEOUT_MS)
            context.set_default_navigation_timeout(NAV_TIMEOUT_MS)
            try:
                yield context
            finally:
                # Close every page first; Brave occasionally hangs on a bare
                # context.close() with an upload still settling.
                for page in list(context.pages):
                    try:
                        page.close()
                    except Exception:
                        pass
                context.close()


def blank_page(context: BrowserContext) -> Page:
    """A usable page, reusing the context's initial tab rather than stacking."""
    page = context.pages[0] if context.pages else context.new_page()
    return page


# --- Session safety ---------------------------------------------------------

LOGIN_MARKERS = (
    "/accounts/login",
    "accounts.google.com/signin",
    "accounts.google.com/ServiceLogin",
    "/login",
)


def assert_logged_in(page: Page, *, platform: str, expected: str) -> None:
    """Abort if the session died. Never offer to log in, never type a password.

    `expected` is the handle or channel name from niches.md. Matching it is the
    automated version of the manual "identity glance" the skill docs require
    before every profile switch — the check that stops a clip going to the
    wrong account.
    """
    url = (page.url or "").lower()
    if any(marker in url for marker in LOGIN_MARKERS):
        raise LoginRequired(
            f"{platform} is showing a login wall for the profile that should be "
            f"{expected!r} (url: {page.url}). The session expired. Log in manually "
            f"in Brave, then re-run — this will never enter a credential itself."
        )

    body = (page.content() or "").lower()
    for phrase in ("confirm you're human", "confirm you are human", "suspicious login"):
        if phrase in body:
            raise LoginRequired(
                f"{platform} is showing a checkpoint ('{phrase}') on {expected!r}. "
                f"Stop. See _shared/references/browser-recovery.md — niche 7 has hit "
                f"this before. Clear it by hand, do not automate through it."
            )


def verify_identity(page: Page, *, expected: str) -> bool:
    """Soft check that the visible account matches. Logged, not fatal on its own."""
    needle = expected.strip().lstrip("@").lower()
    if not needle:
        return False
    return needle in (page.content() or "").lower()


# --- Artefacts --------------------------------------------------------------


def artifact_dir(run_id: str) -> Path:
    path = ARTIFACT_DIR / run_id
    path.mkdir(parents=True, exist_ok=True)
    return path


def capture(page: Page, run_id: str, label: str) -> Path | None:
    """Screenshot + HTML on failure. Selector breakage is the expected failure
    mode of this whole approach, and it is undebuggable without these."""
    try:
        directory = artifact_dir(run_id)
        stamp = datetime.now().strftime("%H%M%S")
        shot = directory / f"{stamp}_{label}.png"
        page.screenshot(path=str(shot), full_page=False)
        (directory / f"{stamp}_{label}.html").write_text(
            page.content(), errors="replace"
        )
        return shot
    except Exception:
        return None  # never let diagnostics mask the real error
