"""Selector resolution with drift reporting, shared by every browser package.

Extracted from `autoupload/resolve.py` when `crweb/` needed the same machinery
for Content Rewards. UI drift is the known failure mode of browser automation,
and a second copy of the fallback-and-report logic would mean fixing that
failure mode twice — so the engine lives here and each package binds it to its
own `selectors.json`.

Every lookup tries a list of candidates in order. Which candidate matched is
recorded, because *falling through to a later candidate is the early warning
that a UI changed* — it shows up in a run report before it shows up as a broken
batch. A lookup that exhausts its candidates raises with the full list, so the
fix is obvious from the error alone.
"""

from __future__ import annotations

import json
from collections import Counter
from pathlib import Path

from playwright.sync_api import Locator, Page, TimeoutError as PlaywrightTimeout


class SelectorError(RuntimeError):
    """No candidate matched. Includes every candidate tried."""


class SelectorTable:
    """One `selectors.json`, plus the drift counters for lookups against it.

    Drift is per-table on purpose: `crweb` falling through on a Content Rewards
    selector says nothing about the health of Instagram's, and a shared counter
    would blur the two in the run report that exists to tell them apart.
    """

    def __init__(self, path: Path, *, default_timeout_ms: int):
        self.path = Path(path)
        self.default_timeout_ms = default_timeout_ms
        self.drift: Counter[str] = Counter()
        self.matched: dict[str, str] = {}
        self._table: dict | None = None

    # --- the table ----------------------------------------------------------

    def table(self) -> dict:
        if self._table is None:
            data = json.loads(self.path.read_text())
            self._table = {k: v for k, v in data.items() if not k.startswith("_")}
        return self._table

    def candidates(self, platform: str, key: str) -> list[str]:
        try:
            entry = self.table()[platform][key]
        except KeyError:
            known = ", ".join(sorted(self.table().get(platform, {})))
            raise SelectorError(
                f"No selector {key!r} for {platform!r}. Known keys: {known}"
            ) from None
        if isinstance(entry, str):
            return [entry]
        return list(entry)

    # --- lookups ------------------------------------------------------------

    def find(
        self,
        page: Page,
        platform: str,
        key: str,
        *,
        timeout_ms: int | None = None,
        required: bool = True,
    ) -> Locator | None:
        """First candidate that resolves to a visible element, or raise/None."""
        timeout_ms = timeout_ms or self.default_timeout_ms
        options = self.candidates(platform, key)
        per_candidate = max(1000, timeout_ms // max(len(options), 1))
        tried: list[str] = []

        for index, selector in enumerate(options):
            # `>> visible=true` filters to visible nodes BEFORE .first picks one.
            # Plain `.first` picks in DOM order, so a multi-step dialog that keeps
            # its earlier "Next" in the DOM (hidden) resolves to the wrong element
            # and then times out waiting for it to become visible.
            locator = page.locator(f"{selector} >> visible=true").first
            try:
                locator.wait_for(state="visible", timeout=per_candidate)
            except PlaywrightTimeout:
                tried.append(selector)
                continue

            tag = f"{platform}.{key}"
            self.matched[tag] = selector
            if index > 0:
                self.drift[tag] += 1
            return locator

        if not required:
            return None
        raise SelectorError(
            f"{platform}.{key}: none of {len(options)} candidates matched a visible "
            f"element within {timeout_ms}ms. Tried, in order:\n  "
            + "\n  ".join(tried)
            + f"\n\nFix the candidate list in {self.path} — that file exists so "
            f"this is a one-line edit, not a code change."
        )

    def click(self, page: Page, platform: str, key: str, *, timeout_ms: int | None = None) -> None:
        self.find(page, platform, key, timeout_ms=timeout_ms).click()

    def maybe_click(self, page: Page, platform: str, key: str, *, timeout_ms: int = 5000) -> bool:
        """Click if present. For steps the UI shows only sometimes."""
        locator = self.find(page, platform, key, timeout_ms=timeout_ms, required=False)
        if locator is None:
            return False
        locator.click()
        return True

    def text_of(
        self, page: Page, platform: str, key: str, *, timeout_ms: int = 5000
    ) -> str:
        """Visible text of the first match, or "" — for scraping, not driving."""
        locator = self.find(page, platform, key, timeout_ms=timeout_ms, required=False)
        if locator is None:
            return ""
        try:
            return (locator.inner_text() or "").strip()
        except Exception:
            return ""

    def fill_rich_text(
        self, page: Page, platform: str, key: str, text: str, *, timeout_ms: int | None = None
    ) -> None:
        """Type into a contenteditable. `fill()` silently no-ops on some of these.

        Setting `.value` or using fill() can leave the element looking correct
        while the app still holds an empty string. Typing is slower and works.
        """
        locator = self.find(page, platform, key, timeout_ms=timeout_ms)
        locator.click()
        locator.press("ControlOrMeta+a")
        locator.press("Delete")
        locator.type(text, delay=8)

    def set_file(
        self, page: Page, platform: str, key: str, path: Path, *, timeout_ms: int | None = None
    ) -> None:
        """No native picker is ever opened — the path goes in over CDP.

        The input is often hidden (`display:none`) behind a styled button, so
        this deliberately does NOT wait for visibility the way find() does.
        """
        timeout_ms = timeout_ms or self.default_timeout_ms
        if not path.exists():
            raise SelectorError(f"File does not exist: {path}")

        options = self.candidates(platform, key)
        tried: list[str] = []
        for selector in options:
            locator = page.locator(selector).first
            try:
                locator.wait_for(
                    state="attached", timeout=max(1000, timeout_ms // len(options))
                )
                locator.set_input_files(str(path.resolve()))
                self.matched[f"{platform}.{key}"] = selector
                return
            except PlaywrightTimeout:
                tried.append(selector)
            except Exception as error:  # attached but not a real file input
                tried.append(f"{selector} ({type(error).__name__})")

        raise SelectorError(
            f"{platform}.{key}: no file input accepted {path.name}. Tried:\n  "
            + "\n  ".join(tried)
        )

    # --- reporting ----------------------------------------------------------

    def drift_report(self) -> dict:
        """Which selectors are falling through. Surfaced at the end of a run."""
        return {
            "matched": dict(sorted(self.matched.items())),
            "fell_through": {k: v for k, v in sorted(self.drift.items())},
            "healthy": not self.drift,
        }
