"""Step 1: read the Discover feed and emit screenable candidates.

Read-only by design. Nothing here joins, applies, or writes to the user's
account, which is why `discover` needs no `--live` flag while `join` and
`submit` do. The output is a list of `cr_filter`-shaped dicts, so Layer 2 can
screen the whole feed before opening a single brief — the ordering the discover
directive was rewritten around after ~28 campaigns were vetted the expensive way
and every one failed.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field

from playwright.sync_api import Page

from . import parse
from .browser import assert_session_alive
from .selectors import TABLE
from .settings import BASE_URL, DISCOVER_URL, MAX_DISCOVER_SCROLLS


@dataclass
class Card:
    """One Discover card, before any screening."""

    name: str
    url: str
    text: str
    agency: str = ""

    def to_candidate(self) -> dict:
        return parse.candidate(
            name=self.name, agency=self.agency, card_text=self.text, url=self.url
        )


@dataclass
class DiscoverResult:
    cards: list[Card] = field(default_factory=list)
    scrolls: int = 0
    notes: list[str] = field(default_factory=list)

    def candidates(self) -> list[dict]:
        return [c.to_candidate() for c in self.cards]


def _absolute(href: str) -> str:
    if href.startswith("http"):
        return href
    return f"{BASE_URL}/{href.lstrip('/')}"


def _scroll_feed(page: Page, max_scrolls: int) -> int:
    """The feed lazy-loads, so one screen is not the campaign list.

    Stops when the card count stops growing rather than after a fixed number of
    scrolls — a fixed count either truncates a long feed or wastes time on a
    short one.
    """
    seen = 0
    stable = 0
    scrolls = 0

    for _ in range(max_scrolls):
        count = page.locator(TABLE.candidates("discover", "card")[0]).count()
        if count == seen:
            stable += 1
            if stable >= 2:
                break
        else:
            stable = 0
            seen = count

        page.mouse.wheel(0, 2000)
        scrolls += 1
        page.wait_for_timeout(600)

        # Some feeds paginate behind a button instead of on scroll.
        TABLE.maybe_click(page, "discover", "load_more", timeout_ms=1200)

    return scrolls


def read_feed(page: Page, *, max_scrolls: int = MAX_DISCOVER_SCROLLS) -> DiscoverResult:
    """Open Discover, exhaust the feed, and return one Card per campaign."""
    result = DiscoverResult()

    page.goto(DISCOVER_URL, wait_until="domcontentloaded")
    assert_session_alive(page)

    # The feed container is a soft check: if it never appears the card lookup
    # below will raise with the full candidate list, which is the better error.
    TABLE.find(page, "discover", "feed", timeout_ms=15000, required=False)

    result.scrolls = _scroll_feed(page, max_scrolls)

    card_selector = TABLE.candidates("discover", "card")[0]
    handles = page.locator(card_selector)
    total = handles.count()

    if total == 0:
        result.notes.append(
            f"No cards matched {card_selector!r} on {DISCOVER_URL}. Either the "
            f"feed is genuinely empty or the selector moved — check the captured "
            f"artefacts before concluding there is no work."
        )
        return result

    seen_urls: set[str] = set()
    for index in range(total):
        card = handles.nth(index)
        try:
            href = card.get_attribute("href") or ""
            text = (card.inner_text() or "").strip()
        except Exception:
            continue

        if not text:
            continue

        url = _absolute(href) if href else ""
        if url and url in seen_urls:
            continue  # the same campaign linked twice in one feed
        if url:
            seen_urls.add(url)

        # The first non-empty line is the title on every layout seen so far;
        # the dedicated title selector is tried first and this is the fallback.
        lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
        name = lines[0] if lines else "(unnamed)"
        agency = lines[1] if len(lines) > 1 else ""

        result.cards.append(Card(name=name, url=url, text=text, agency=agency))

    return result


def screen_all(candidates: list[dict]) -> list[dict]:
    """Run every candidate through cr_filter. Layer 3 decides, not this module.

    Kept here so the CLI can screen without importing cr_filter itself, but the
    verdict is entirely cr_filter's — the floors and the disqualifier list have
    exactly one home, and it is not this package.
    """
    import cr_filter

    out = []
    for candidate in candidates:
        verdict = cr_filter.screen(candidate)
        out.append({"candidate": candidate, "verdict": verdict})
        time.sleep(0)  # no rate limit here; kept explicit for symmetry with join
    return out
