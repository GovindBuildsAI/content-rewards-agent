"""Playwright over the real Chrome profile that is signed in to Content Rewards.

Why a persistent context: the user's Chrome is already authenticated. Pointing
Chromium at the same user-data-dir inherits that session, so nothing here ever
sees a password. That is a hard rule, enforced in `assert_session_alive()`: a
login wall is an abort, never a prompt to fill in. The directive says it in
prose — "Already logged in — never log in yourself, never create an account,
never enter a password" — and this is where that becomes enforceable.

The launch rails (SingletonLock, headed-only, login detection, failure capture)
are shared with `autoupload/` via `execution/browserlib.py`.
"""

from __future__ import annotations

import sys
from contextlib import contextmanager
from pathlib import Path

from playwright.sync_api import BrowserContext, Page, sync_playwright

from .settings import (
    ACTION_TIMEOUT_MS,
    ARTIFACT_DIR,
    CHROME_BINARY,
    CHROME_PROCESS,
    CHROME_PROFILE,
    CHROME_ROOT,
    EXECUTION,
    LOCK_DIR,
    NAV_TIMEOUT_MS,
    SLOW_MO_MS,
)

if str(EXECUTION) not in sys.path:
    sys.path.insert(0, str(EXECUTION))

from browserlib import (  # noqa: E402
    LAUNCH_ARGS,
    BrowserError,
    LoginRequired,
    assert_can_launch,
    capture as _capture,
    dir_lock,
    looks_like_checkpoint,
    looks_like_login,
    process_is_running,
)

__all__ = [
    "BrowserError", "LoginRequired", "chrome_is_running", "assert_can_launch_chrome",
    "chrome_context", "blank_page", "assert_session_alive", "capture", "artifact_dir",
]


def chrome_is_running() -> bool:
    return process_is_running(CHROME_PROCESS, CHROME_ROOT)


def assert_can_launch_chrome() -> None:
    assert_can_launch(
        binary=CHROME_BINARY,
        root=CHROME_ROOT,
        pattern=CHROME_PROCESS,
        name="Chrome",
        env_var="CHROME_BINARY",
    )
    profile_dir = CHROME_ROOT / CHROME_PROFILE
    if not profile_dir.is_dir():
        available = sorted(
            p.name for p in CHROME_ROOT.iterdir()
            if p.is_dir() and (p / "Preferences").exists()
        )
        raise BrowserError(
            f"Chrome profile {CHROME_PROFILE!r} not found at {profile_dir}. "
            f"Set CR_CHROME_PROFILE in .env. Profiles with a Preferences file: "
            f"{', '.join(available) or '(none found)'}"
        )


@contextmanager
def chrome_context(*, slow_mo_ms: int = SLOW_MO_MS):
    """A Playwright context bound to the real Content Rewards Chrome profile."""
    assert_can_launch_chrome()

    with dir_lock(LOCK_DIR, f"chrome-{CHROME_PROFILE}"):
        with sync_playwright() as playwright:
            context: BrowserContext = playwright.chromium.launch_persistent_context(
                user_data_dir=str(CHROME_ROOT),
                executable_path=str(CHROME_BINARY),
                headless=False,        # extensions + detection; see browserlib
                slow_mo=slow_mo_ms,
                accept_downloads=True,  # briefs link PDFs and Docs exports
                args=[*LAUNCH_ARGS, f"--profile-directory={CHROME_PROFILE}"],
                viewport={"width": 1440, "height": 900},
            )
            context.set_default_timeout(ACTION_TIMEOUT_MS)
            context.set_default_navigation_timeout(NAV_TIMEOUT_MS)
            try:
                yield context
            finally:
                for page in list(context.pages):
                    try:
                        page.close()
                    except Exception:
                        pass
                context.close()


def blank_page(context: BrowserContext) -> Page:
    """A usable page, reusing the context's initial tab rather than stacking."""
    return context.pages[0] if context.pages else context.new_page()


def assert_session_alive(page: Page) -> None:
    """Abort if the Content Rewards session died. Never offer to log in.

    The directive's rule is absolute and this is its enforcement point: a
    campaign is worth nothing next to the user's account, so an expired session
    stops the run rather than prompting for anything.
    """
    marker = looks_like_login(page)
    if marker:
        raise LoginRequired(
            f"Content Rewards is showing a login wall (matched {marker!r}, url: "
            f"{page.url}). The session expired. Log in manually in Chrome, then "
            f"re-run — this will never enter a credential itself."
        )

    phrase = looks_like_checkpoint(page)
    if phrase:
        raise LoginRequired(
            f"Content Rewards is showing a checkpoint ({phrase!r}) at {page.url}. "
            f"Stop and clear it by hand — do not automate through it."
        )


def artifact_dir(run_id: str) -> Path:
    path = ARTIFACT_DIR / run_id
    path.mkdir(parents=True, exist_ok=True)
    return path


def capture(page: Page, run_id: str, label: str) -> Path | None:
    return _capture(page, artifact_dir(run_id), label)
