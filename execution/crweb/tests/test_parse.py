"""The parsing is where a wrong answer stays silent, so it gets the tests.

A selector that breaks raises. A budget read backwards does not — it quietly
promotes a drained campaign past Pass 0, which is the expensive failure the
discover directive was rewritten around.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

EXECUTION = Path(__file__).resolve().parents[2]
if str(EXECUTION) not in sys.path:
    sys.path.insert(0, str(EXECUTION))

from crweb import parse  # noqa: E402


# --- money ------------------------------------------------------------------


@pytest.mark.parametrize(
    "text,expected",
    [
        ("$1,234.56", 1234.56),
        ("$650", 650.0),
        ("$1.2k", 1200.0),
        ("$3K", 3000.0),
        ("$2M", 2_000_000.0),
        ("no money here", None),
    ],
)
def test_money_reads_suffixes_and_commas(text, expected):
    assert parse.money(text) == expected


# --- budget -----------------------------------------------------------------


@pytest.mark.parametrize(
    "text",
    [
        "$1,200 of $5,000",
        "$1,200 / $5,000",
        "$1,200 spent of $5,000",
        "Budget: $1,200 out of $5,000 spent",
    ],
)
def test_budget_is_spent_of_total_in_every_phrasing(text):
    spent, total = parse.budget(text)
    assert (spent, total) == (1200.0, 5000.0)


def test_budget_never_reads_total_as_spent():
    """The card says spent-of-total. Reversing it promotes drained campaigns."""
    spent, total = parse.budget("$4,900 of $5,000")
    assert spent == 4900.0 and total == 5000.0
    assert parse.remaining("$4,900 of $5,000") == 100.0


def test_a_drained_campaign_has_no_remaining_budget():
    """`$X/$X` is the exact shape the directive calls out as a Pass-0 kill."""
    assert parse.remaining("$5,000/$5,000") == 0.0


def test_budget_absent_is_none_not_zero():
    """cr_filter reports a missing budget as a failure; a confident 0 hides it."""
    assert parse.budget("Great campaign, join now") == (None, None)
    assert parse.remaining("Great campaign") is None


# --- rates ------------------------------------------------------------------


def test_rate_is_attributed_only_to_a_named_platform():
    found = parse.rates("Instagram $1.50 per 1K  •  YouTube $0.80 per 1K")
    assert found == {"instagram": 1.5, "youtube": 0.8}


def test_missing_youtube_tier_stays_missing():
    """The most common miss on this site. It must not be inferred from IG."""
    found = parse.rates("Instagram Reels — $2.00/1K views")
    assert found == {"instagram": 2.0}
    assert "youtube" not in found


def test_unlabelled_rate_is_attributed_to_nobody():
    """A guessed YouTube tier is worse than an absent one: absent fails loudly."""
    assert parse.rates("$1.75 per 1K views") == {}


def test_one_rate_naming_two_platforms_is_attributed_to_neither():
    """Reads as a shared rate to a human; acting on the guess is the miss."""
    assert parse.rates("Instagram and YouTube $1.50/1K") == {}


def test_agency_name_containing_x_does_not_invent_a_twitter_tier():
    """Regression: substring matching read the x in 'Ouinex' as X/Twitter."""
    found = parse.rates("Ouinex • YouTube $1.20 per 1K")
    assert found == {"youtube": 1.2}
    assert "x" not in parse.platforms("Ouinex Podcast Clipping")


@pytest.mark.parametrize(
    "text",
    ["$1.50/1K", "$1.50 per 1,000", "$1.50 / 1k views", "$1.50 per thousand"],
)
def test_rate_phrasings(text):
    assert parse.rates(f"YouTube {text}") == {"youtube": 1.5}


# --- platforms --------------------------------------------------------------


def test_platforms_picks_up_reels_and_shorts_wording():
    assert set(parse.platforms("Reels and Shorts only")) == {"instagram", "youtube"}


# --- candidate --------------------------------------------------------------


def test_candidate_matches_cr_filter_schema():
    card = "Ouinex Podcast Clipping\nOuinex\nInstagram $1.50 per 1K • YouTube $1.20 per 1K\n$900 of $5,000"
    out = parse.candidate(
        name="Ouinex Podcast Clipping", agency="Ouinex", card_text=card, url="/campaign/42"
    )
    assert out["name"] == "Ouinex Podcast Clipping"
    assert out["budget_spent"] == 900.0
    assert out["budget_total"] == 5000.0
    assert out["rates"] == {"instagram": 1.5, "youtube": 1.2}
    assert set(out["platforms"]) == {"instagram", "youtube"}


def test_candidate_omits_budget_keys_it_could_not_read():
    """Absent beats defaulted — cr_filter's missing-budget failure must fire."""
    out = parse.candidate(name="Mystery", card_text="Join now!")
    assert "budget_total" not in out
    assert "budget_spent" not in out


def test_candidate_feeds_cr_filter_without_translation():
    """The point of the schema choice: no adapter between the two layers."""
    import cr_filter

    card = "Test\nInstagram $2.00 per 1K • YouTube $2.00 per 1K\n$100 of $9,000"
    out = parse.candidate(name="Test", agency="Indie", card_text=card)
    verdict = cr_filter.screen(out)
    assert "qualified" in verdict
