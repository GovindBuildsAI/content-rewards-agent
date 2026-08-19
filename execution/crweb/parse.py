"""Turn Discover card text into the dict `cr_filter.screen()` already expects.

Deliberately pure: no Playwright, no network. Card text is the part most likely
to be wrong in a way that silently passes — a missed YouTube tier or a budget
read as remaining-instead-of-spent does not raise, it just qualifies a campaign
that should have died at Pass 0. So the parsing lives here where it can be
tested against real card strings, and `discover.py` only has to fetch text.

The schema is `cr_filter`'s, not a new one:
    name, agency, category           — identity
    rates {instagram, youtube, ...}  — per-platform CPM in $/1K
    budget_total, budget_spent       — from the card
    platforms [..]                   — required platforms
"""

from __future__ import annotations

import re

# "$1,234.56" / "$1.2k" / "$3K"
_MONEY = re.compile(r"\$\s*([\d,]+(?:\.\d+)?)\s*([kKmM])?")

# "$1,234 of $5,000", "$1,234 / $5,000", "$1,234 spent of $5,000"
_BUDGET_PAIR = re.compile(
    r"\$\s*([\d,]+(?:\.\d+)?)\s*([kKmM])?"
    r"\s*(?:of|/|out of|spent of)\s*"
    r"\$\s*([\d,]+(?:\.\d+)?)\s*([kKmM])?",
    re.I,
)

# Word-boundary patterns, not substrings. A naive "x" matches the x inside
# "Ouinex" and invents a Twitter tier out of the agency's name; a naive "ig"
# matches "signed". Every short alias below is anchored for that reason.
_PLATFORM_PATTERNS = {
    "instagram": r"\b(?:instagram|reels?|ig)\b",
    "youtube": r"\b(?:youtube|shorts?|yt)\b",
    "tiktok": r"\b(?:tiktok|tik\s+tok)\b",
    "x": r"\b(?:twitter|x\.com)\b|(?<![\w.])X(?![\w.])",
    "facebook": r"\b(?:facebook|fb)\b",
}

# Cards render tiers as separated chunks: "Instagram $1.50/1K • YouTube $0.80/1K".
# Splitting on those separators is what keeps YouTube from inheriting
# Instagram's rate — proximity alone does not, because the neighbouring tier is
# often closer than the platform's own label.
_SEGMENT_SPLIT = re.compile(r"[•·|\n\r]+|(?<=\d)\s{2,}(?=[A-Za-z])")

_SUFFIX = {"k": 1_000, "m": 1_000_000}


def money(text: str) -> float | None:
    """First dollar amount in `text`, k/m suffixes expanded. None if absent."""
    match = _MONEY.search(text or "")
    if not match:
        return None
    return _to_float(match.group(1), match.group(2))


def _to_float(digits: str, suffix: str | None) -> float:
    value = float(digits.replace(",", ""))
    if suffix:
        value *= _SUFFIX.get(suffix.lower(), 1)
    return value


def budget(text: str) -> tuple[float | None, float | None]:
    """(spent, total) from a card's budget string.

    Content Rewards writes spent-of-total, so `$5,000/$5,000` is a drained
    campaign, not a rich one. Reading it the other way round is the single most
    expensive parsing mistake available here — it promotes exactly the campaigns
    Pass 0 exists to kill — hence its own test.
    """
    match = _BUDGET_PAIR.search(text or "")
    if not match:
        return None, None
    spent = _to_float(match.group(1), match.group(2))
    total = _to_float(match.group(3), match.group(4))
    return spent, total


def remaining(text: str) -> float | None:
    """total - spent, or None when the card does not give both."""
    spent, total = budget(text)
    if spent is None or total is None:
        return None
    return max(0.0, total - spent)


def rates(text: str) -> dict[str, float]:
    """Per-platform CPM, keyed like cr_filter expects.

    A missing or low YouTube tier is the most common miss on this site — the
    directive says so — so a rate is only ever attributed to a platform named in
    the same segment. An unlabelled rate is returned under no platform at all
    rather than being smeared across both, because a guessed YouTube tier is
    worse than an absent one: absent shows up as a failure, guessed does not.

    Likewise a segment naming two platforms and one rate attributes to neither.
    "Instagram and YouTube $1.50/1K" reads as a shared rate to a human, but
    acting on that guess is how a campaign with no YouTube tier gets clipped.
    """
    found: dict[str, float] = {}

    for segment in _SEGMENT_SPLIT.split(text or ""):
        rate = _rate_in(segment)
        if rate is None:
            continue
        named = [p for p, pattern in _PLATFORM_PATTERNS.items()
                 if re.search(pattern, segment, re.I)]
        if len(named) == 1:
            found.setdefault(named[0], rate)

    return found


_RATE = re.compile(
    r"\$\s*([\d,]+(?:\.\d+)?)\s*(?:per\s*|/\s*)\s*(?:1\s*[kK]|1,?000|k\b|K\b|thousand)",
    re.I,
)


def _rate_in(window: str) -> float | None:
    match = _RATE.search(window)
    if match:
        return float(match.group(1).replace(",", ""))
    return None


def platforms(text: str) -> list[str]:
    """Platform names mentioned on the card, lowercased."""
    blob = text or ""
    return [p for p, pattern in _PLATFORM_PATTERNS.items()
            if re.search(pattern, blob, re.I)]


def candidate(*, name: str, agency: str = "", card_text: str = "", url: str = "",
              category: str = "") -> dict:
    """Assemble the dict `cr_filter.screen()` takes, from one card's text.

    Fields the card does not state are left absent rather than defaulted —
    cr_filter reports a missing budget as a failure, and that is the behaviour
    we want over a confident zero.
    """
    spent, total = budget(card_text)
    out: dict = {
        "name": name.strip(),
        "agency": agency.strip(),
        "url": url,
        "platforms": platforms(card_text),
        "card_text": card_text.strip(),
    }
    if category:
        out["category"] = category.strip()
    if spent is not None:
        out["budget_spent"] = spent
    if total is not None:
        out["budget_total"] = total

    found = rates(card_text)
    if found:
        out["rates"] = found
    return out
