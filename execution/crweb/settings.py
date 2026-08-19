"""Configuration for the Content Rewards browser package.

Everything tunable lives here or in .env — never inline in a module. Mirrors
`autoupload/settings.py` deliberately: the two packages are read side by side
when something breaks, and a different shape in each is a tax on that reading.
"""

from __future__ import annotations

import sys
from pathlib import Path

# execution/crweb/settings.py -> repo root
REPO_ROOT = Path(__file__).resolve().parents[2]
EXECUTION = REPO_ROOT / "execution"

# The repo's config.py owns .env loading, ROOT and tmp_path. Reuse it so this
# package cannot drift from the rest of the system's idea of where things are.
if str(EXECUTION) not in sys.path:
    sys.path.insert(0, str(EXECUTION))

from config import get, tmp_path  # noqa: E402  (needs the path insert above)

PACKAGE_ROOT = Path(__file__).resolve().parent

# --- Chrome -----------------------------------------------------------------
# Content Rewards runs in CHROME, a separate browser from the ten Brave niche
# profiles. That separation is a standing user rule — never open Content
# Rewards in a Brave niche profile — and keeping the binaries in separate
# settings modules is how the code keeps it.

CHROME_ROOT = Path(
    get("CHROME_USER_DATA_DIR", "~/Library/Application Support/Google/Chrome")
).expanduser()

CHROME_BINARY = Path(
    get("CHROME_BINARY", "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")
)

# The profile directory name inside CHROME_ROOT, not its display name.
CHROME_PROFILE = get("CR_CHROME_PROFILE", "Default")

# pgrep pattern that finds a running Chrome holding the user-data-dir.
CHROME_PROCESS = "Google Chrome"

# --- Content Rewards --------------------------------------------------------

BASE_URL = get("CR_BASE_URL", "https://contentrewards.com").rstrip("/")
DISCOVER_URL = f"{BASE_URL}/discover"

# --- Timing -----------------------------------------------------------------
# Generous by default. A slow page that loads beats a fast timeout that leaves
# a campaign half-joined.

NAV_TIMEOUT_MS = int(get("CRW_NAV_TIMEOUT_MS", "60000"))
ACTION_TIMEOUT_MS = int(get("CRW_ACTION_TIMEOUT_MS", "30000"))
SLOW_MO_MS = int(get("CRW_SLOW_MO_MS", "250"))

# Pause between joins/submissions. Back-to-back actions at machine speed is the
# loudest possible automation signal; this is cheap insurance.
INTER_ACTION_DELAY_S = float(get("CRW_INTER_ACTION_DELAY_S", "6"))

# How far to scroll the Discover feed looking for cards. It lazy-loads, so a
# single screen is not the campaign list.
MAX_DISCOVER_SCROLLS = int(get("CRW_MAX_DISCOVER_SCROLLS", "40"))

# --- Screening floors -------------------------------------------------------
# Read here only to report them; cr_filter.py remains the authority that
# applies them, so there is exactly one place a floor can be changed.

MIN_CPM = float(get("CR_MIN_CPM", "1.0"))
MIN_BUDGET_REMAINING = float(get("CR_MIN_BUDGET_REMAINING", "650"))

# --- Run state --------------------------------------------------------------
# Run artefacts are intermediates, so they belong in .tmp/ per CLAUDE.md's
# file-organisation rule — deletable and always regenerated.

ARTIFACT_DIR = Path(get("CRW_ARTIFACT_DIR", str(tmp_path("crweb", "runs"))))
LOCK_DIR = Path(get("CRW_LOCK_DIR", str(tmp_path("crweb", "locks"))))
CANDIDATE_DIR = Path(get("CRW_CANDIDATE_DIR", str(tmp_path("crweb", "candidates"))))
BRIEF_DIR = Path(get("CRW_BRIEF_DIR", str(tmp_path("briefs"))))

__all__ = [
    "REPO_ROOT", "EXECUTION", "PACKAGE_ROOT",
    "CHROME_ROOT", "CHROME_BINARY", "CHROME_PROFILE", "CHROME_PROCESS",
    "BASE_URL", "DISCOVER_URL",
    "NAV_TIMEOUT_MS", "ACTION_TIMEOUT_MS", "SLOW_MO_MS",
    "INTER_ACTION_DELAY_S", "MAX_DISCOVER_SCROLLS",
    "MIN_CPM", "MIN_BUDGET_REMAINING",
    "ARTIFACT_DIR", "LOCK_DIR", "CANDIDATE_DIR", "BRIEF_DIR",
    "get", "tmp_path",
]
