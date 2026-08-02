"""Selector resolution with drift reporting.

Every lookup tries a list of candidates in order. Which candidate matched is
recorded, because *falling through to a later candidate is the early warning
that a UI changed* — it shows up in a run report before it shows up as a broken
batch. A lookup that exhausts its candidates raises with the full list, so the
fix is obvious from the error alone.
"""

from __future__ import annotations

import json
from collections import Counter
from functools import lru_cache
from pathlib import Path

from playwright.sync_api import Locator, Page, TimeoutError as PlaywrightTimeout

from .settings import ACTION_TIMEOUT_MS, PACKAGE_ROOT


class SelectorError(RuntimeError):
    """No candidate matched. Includes every candidate tried."""


# How often each (platform, key) fell through to a non-first candidate.
DRIFT: Counter[str] = Counter()
MATCHED: dict[str, str] = {}


@lru_cache(maxsize=1)
def table() -> dict:
    path = PACKAGE_ROOT / "selectors.json"
    data = json.loads(path.read_text())
    return {k: v for k, v in data.items() if not k.startswith("_")}


def candidates(platform: str, key: str) -> list[str]:
    try:
        entry = table()[platform][key]
    except KeyError:
        known = ", ".join(sorted(table().get(platform, {})))
        raise SelectorError(
            f"No selector {key!r} for {platform!r}. Known keys: {known}"
        ) from None
    if isinstance(entry, str):
        return [entry]
    return list(entry)


def find(
    page: Page,
    platform: str,
    key: str,
    *,
    timeout_ms: int = ACTION_TIMEOUT_MS,
    required: bool = True,
) -> Locator | None:
    """First candidate that resolves to a visible element, or raise/None."""
    options = candidates(platform, key)
    per_candidate = max(1000, timeout_ms // max(len(options), 1))
    tried: list[str] = []

    for index, selector in enumerate(options):
        # `>> visible=true` filters to visible nodes BEFORE .first picks one.
        # Plain `.first` picks in DOM order, so a multi-step dialog that keeps
        # its earlier "Next" in the DOM (hidden) resolves to the wrong element
        # and then times out waiting for it to become visible. Caught by
        # harness/verify_mechanism.py, which is exactly the shape of the real
        # Instagram and Studio flows.
        locator = page.locator(f"{selector} >> visible=true").first
        try:
            locator.wait_for(state="visible", timeout=per_candidate)
        except PlaywrightTimeout:
            tried.append(selector)
            continue

        tag = f"{platform}.{key}"
        MATCHED[tag] = selector
        if index > 0:
            DRIFT[tag] += 1
        return locator

    if not required:
        return None
    raise SelectorError(
        f"{platform}.{key}: none of {len(options)} candidates matched a visible "
        f"element within {timeout_ms}ms. Tried, in order:\n  "
        + "\n  ".join(tried)
        + f"\n\nFix the candidate list in {PACKAGE_ROOT / 'selectors.json'} — "
        f"that file exists so this is a one-line edit, not a code change."
    )


def click(page: Page, platform: str, key: str, *, timeout_ms: int = ACTION_TIMEOUT_MS) -> None:
    find(page, platform, key, timeout_ms=timeout_ms).click()


def maybe_click(page: Page, platform: str, key: str, *, timeout_ms: int = 5000) -> bool:
    """Click if present. For steps the UI shows only sometimes."""
    locator = find(page, platform, key, timeout_ms=timeout_ms, required=False)
    if locator is None:
        return False
    locator.click()
    return True


def fill_rich_text(page: Page, platform: str, key: str, text: str,
                   *, timeout_ms: int = ACTION_TIMEOUT_MS) -> None:
    """Type into a contenteditable. `fill()` silently no-ops on some of these.

    Instagram's caption box and YouTube's title/description are contenteditable
    divs wired to framework state; setting `.value` or using fill() can leave the
    element looking correct while the app still holds an empty string — which
    ships a post with no caption. Typing is slower and actually works.
    """
    locator = find(page, platform, key, timeout_ms=timeout_ms)
    locator.click()
    locator.press("ControlOrMeta+a")
    locator.press("Delete")
    locator.type(text, delay=8)


def set_file(page: Page, platform: str, key: str, path: Path,
             *, timeout_ms: int = ACTION_TIMEOUT_MS) -> None:
    """The whole reason this approach works — no native picker is ever opened.

    The input is often hidden (`display:none`) behind a styled button, so this
    deliberately does NOT wait for visibility the way find() does.
    """
    if not path.exists():
        raise SelectorError(f"Clip does not exist: {path}")

    options = candidates(platform, key)
    tried: list[str] = []
    for selector in options:
        locator = page.locator(selector).first
        try:
            locator.wait_for(state="attached", timeout=max(1000, timeout_ms // len(options)))
            locator.set_input_files(str(path.resolve()))
            MATCHED[f"{platform}.{key}"] = selector
            return
        except PlaywrightTimeout:
            tried.append(selector)
        except Exception as error:  # attached but not a real file input
            tried.append(f"{selector} ({type(error).__name__})")

    raise SelectorError(
        f"{platform}.{key}: no file input accepted {path.name}. Tried:\n  "
        + "\n  ".join(tried)
    )


def drift_report() -> dict:
    """Which selectors are falling through. Surfaced at the end of every run."""
    return {
        "matched": dict(sorted(MATCHED.items())),
        "fell_through": {k: v for k, v in sorted(DRIFT.items())},
        "healthy": not DRIFT,
    }
