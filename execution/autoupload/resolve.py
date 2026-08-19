"""Selector resolution for the posting platforms.

The engine lives in `execution/selectorlib.py` — `crweb/` needed the same
fallback-and-drift-report machinery for Content Rewards, and one copy of that
logic is the point. This module is the binding: it owns *which* table the
posting drivers read, and keeps the flat function API the drivers already use.

`SelectorError` is re-exported so `except resolve.SelectorError` in the drivers
keeps catching the same class the engine raises.
"""

from __future__ import annotations

import sys
from pathlib import Path

from playwright.sync_api import Locator, Page

from .settings import ACTION_TIMEOUT_MS, PACKAGE_ROOT

# execution/ is on sys.path via settings.py's own import of config.
_EXECUTION = Path(__file__).resolve().parents[1]
if str(_EXECUTION) not in sys.path:
    sys.path.insert(0, str(_EXECUTION))

from selectorlib import SelectorError, SelectorTable  # noqa: E402

__all__ = [
    "SelectorError", "TABLE", "table", "candidates", "find", "click",
    "maybe_click", "fill_rich_text", "set_file", "drift_report",
]

# The one table for Instagram + YouTube.
TABLE = SelectorTable(PACKAGE_ROOT / "selectors.json", default_timeout_ms=ACTION_TIMEOUT_MS)


def table() -> dict:
    return TABLE.table()


def candidates(platform: str, key: str) -> list[str]:
    return TABLE.candidates(platform, key)


def find(page: Page, platform: str, key: str, *,
         timeout_ms: int = ACTION_TIMEOUT_MS, required: bool = True) -> Locator | None:
    return TABLE.find(page, platform, key, timeout_ms=timeout_ms, required=required)


def click(page: Page, platform: str, key: str, *, timeout_ms: int = ACTION_TIMEOUT_MS) -> None:
    TABLE.click(page, platform, key, timeout_ms=timeout_ms)


def maybe_click(page: Page, platform: str, key: str, *, timeout_ms: int = 5000) -> bool:
    return TABLE.maybe_click(page, platform, key, timeout_ms=timeout_ms)


def fill_rich_text(page: Page, platform: str, key: str, text: str, *,
                   timeout_ms: int = ACTION_TIMEOUT_MS) -> None:
    TABLE.fill_rich_text(page, platform, key, text, timeout_ms=timeout_ms)


def set_file(page: Page, platform: str, key: str, path: Path, *,
             timeout_ms: int = ACTION_TIMEOUT_MS) -> None:
    TABLE.set_file(page, platform, key, path, timeout_ms=timeout_ms)


def drift_report() -> dict:
    return TABLE.drift_report()
