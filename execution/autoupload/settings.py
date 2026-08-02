"""Configuration. Reuses the repo's own .env loader rather than a second one.

Everything tunable lives here or in .env — never inline in a driver. The repo's
rule is that a number you have to remember mid-task is a number you will get
wrong, and that applies to timeouts and window boundaries as much as to CPM
floors.
"""

from __future__ import annotations

import sys
from pathlib import Path

# execution/autoupload/settings.py -> repo root
REPO_ROOT = Path(__file__).resolve().parents[2]
EXECUTION = REPO_ROOT / "execution"

# The repo's config.py owns .env loading, ROOT and tmp_path. Reuse it so this
# package cannot drift from the rest of the system's idea of where things are.
if str(EXECUTION) not in sys.path:
    sys.path.insert(0, str(EXECUTION))

from config import get, tmp_path  # noqa: E402  (needs the path insert above)

PACKAGE_ROOT = Path(__file__).resolve().parent

# --- Brave ------------------------------------------------------------------

BRAVE_ROOT = Path(
    get("BRAVE_USER_DATA_DIR", "~/Library/Application Support/BraveSoftware/Brave-Browser")
).expanduser()

BRAVE_BINARY = Path(
    get("BRAVE_BINARY", "/Applications/Brave Browser.app/Contents/MacOS/Brave Browser")
)

# Profiles that must never be driven, matched on the profile's display name after
# normalisation. niches.md: "Never post, scroll, or otherwise act from it."
# This is a denylist on top of the allowlist in profiles.py — belt and braces,
# because the cost of getting it wrong is posting to someone's personal account.
FORBIDDEN_PROFILE_NAMES = {"anime"}

# --- Timing -----------------------------------------------------------------
# Generous by default. A slow upload that succeeds beats a fast one that leaves
# a claimed row and half-created draft behind.

NAV_TIMEOUT_MS = int(get("AU_NAV_TIMEOUT_MS", "60000"))
ACTION_TIMEOUT_MS = int(get("AU_ACTION_TIMEOUT_MS", "30000"))
UPLOAD_TIMEOUT_MS = int(get("AU_UPLOAD_TIMEOUT_MS", "900000"))  # 15 min per clip
SLOW_MO_MS = int(get("AU_SLOW_MO_MS", "250"))

# Pause between posts on one account. Ten uploads back-to-back at machine speed
# is the loudest possible automation signal; this is cheap insurance.
INTER_POST_DELAY_S = float(get("AU_INTER_POST_DELAY_S", "45"))

# --- Scheduling -------------------------------------------------------------
# SKILL.md Step 9: spread the day's posts across 1:00-2:00 AM IST. The system
# clock is already IST, so no conversion.

SCHEDULE_WINDOW_START = get("AU_SCHEDULE_START", "01:00")
SCHEDULE_WINDOW_END = get("AU_SCHEDULE_END", "02:00")

# --- Run state --------------------------------------------------------------

# Run artefacts are intermediates, so they belong in .tmp/ per CLAUDE.md's
# file-organisation rule — deletable and always regenerated.
ARTIFACT_DIR = Path(get("AU_ARTIFACT_DIR", str(tmp_path("autoupload", "runs"))))
LOCK_DIR = Path(get("AU_LOCK_DIR", str(tmp_path("autoupload", "locks"))))

# A claim older than this is stale — the process that made it is gone. Never
# blind-retried; it goes to `reconcile`. Longer than UPLOAD_TIMEOUT_MS on
# purpose, so a slow-but-alive upload is never mistaken for a dead one.
STALE_CLAIM_MINUTES = int(get("AU_STALE_CLAIM_MINUTES", "30"))

__all__ = [
    "REPO_ROOT", "EXECUTION", "PACKAGE_ROOT",
    "BRAVE_ROOT", "BRAVE_BINARY", "FORBIDDEN_PROFILE_NAMES",
    "NAV_TIMEOUT_MS", "ACTION_TIMEOUT_MS", "UPLOAD_TIMEOUT_MS", "SLOW_MO_MS",
    "INTER_POST_DELAY_S", "SCHEDULE_WINDOW_START", "SCHEDULE_WINDOW_END",
    "ARTIFACT_DIR", "LOCK_DIR", "STALE_CLAIM_MINUTES",
    "get", "tmp_path",
]
