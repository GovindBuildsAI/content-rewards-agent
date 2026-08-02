"""Profile binding — the step that decides which account a clip goes to.

A wrong binding posts a finance clip to a gambling account, or worse, to the
personal profile. So the refusals matter more than the happy path, and most of
these tests are about refusing.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

EXECUTION = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(EXECUTION))

from autoupload import profiles  # noqa: E402
from cr_niches import Niche  # noqa: E402


def make_niche(number=4, profile_name="5- finance and trading", **kwargs):
    defaults = dict(
        number=number,
        name="Finance & trading commentary",
        category="Personal brand",
        instagram="trad.ingfinance",
        youtube="trading and finance clips",
        brave_profile=profile_name,
        device_id="50233be7",
        vpn_location="Germany",
        yt_location_set=True,
        notes="",
    )
    defaults.update(kwargs)
    return Niche(**defaults)


@pytest.fixture()
def fake_index(monkeypatch):
    def install(mapping: dict[str, str]):
        monkeypatch.setattr(profiles, "brave_profile_index", lambda: mapping)
        monkeypatch.setattr(Path, "is_dir", lambda self: True)
    return install


# --- Refusals ---------------------------------------------------------------


def test_forbidden_profile_is_refused_even_if_niches_md_claims_it(fake_index):
    """niches.md is editable. The denylist is not negotiable by editing it."""
    fake_index({"anime": "Default"})
    niche = make_niche(profile_name="anime")

    with pytest.raises(profiles.ProfileError, match="forbidden profile"):
        profiles.resolve(niche)


def test_ambiguous_name_is_refused_rather_than_guessed(fake_index):
    """Two containment candidates is a coin flip, and a coin flip posts live.

    Only reachable when there is NO exact match — an exact match always wins,
    which is why the two Brave names below both merely *contain* the niches.md
    name rather than equalling it.
    """
    fake_index({
        "5- finance and trading": "Profile 5",
        "5- finance and crypto": "Profile 11",
    })
    with pytest.raises(profiles.ProfileError, match="more than one"):
        profiles.resolve(make_niche(profile_name="5- finance"))


def test_exact_match_wins_over_a_containment_candidate(fake_index):
    """Deliberate: an exact name is never ambiguous just because a longer one exists."""
    fake_index({
        "5- finance and trading": "Profile 5",
        "5- finance and trading (old)": "Profile 11",
    })
    binding = profiles.resolve(make_niche(profile_name="5- finance and trading"))

    assert binding.profile_dir == "Profile 5"
    assert binding.exact_name_match is True


def test_unknown_profile_name_is_refused_with_the_available_list(fake_index):
    fake_index({"3- podcasts and talkshows": "Profile 3"})
    with pytest.raises(profiles.ProfileError, match="matches no Brave profile"):
        profiles.resolve(make_niche())


def test_empty_profile_column_is_refused(fake_index):
    fake_index({"5- finance and trading": "Profile 5"})
    with pytest.raises(profiles.ProfileError, match="no 'Brave profile name'"):
        profiles.resolve(make_niche(profile_name=""))


# --- Tolerated drift --------------------------------------------------------


def test_punctuation_drift_between_the_two_files_is_tolerated(fake_index):
    """'5 - finance and trading' vs '5- finance and trading' is not a failure."""
    fake_index({"5 - Finance and Trading": "Profile 5"})
    binding = profiles.resolve(make_niche(profile_name="5- finance and trading"))

    assert binding.profile_dir == "Profile 5"
    assert binding.exact_name_match is False, "flagged as inexact, but resolved"


def test_account_lookup_is_per_platform(fake_index):
    fake_index({"5- finance and trading": "Profile 5"})
    binding = profiles.resolve(make_niche())

    assert binding.account_for("instagram") == "trad.ingfinance"
    assert binding.account_for("youtube") == "trading and finance clips"
    with pytest.raises(profiles.ProfileError):
        binding.account_for("tiktok")


# --- Against the real machine -----------------------------------------------


def test_all_ten_niches_resolve_on_this_machine():
    """The claim DESIGN.md §2a rests on, checked against real files."""
    bindings = profiles.resolve_all()

    assert len(bindings) == 10
    assert all(b.exact_name_match for b in bindings), (
        "every niches.md profile name matched Brave's Local State exactly"
    )
    assert len({b.profile_dir for b in bindings}) == 10, "no two niches share a profile"


def test_personal_profile_is_claimed_by_nobody():
    unclaimed = {name for _, name in profiles.unclaimed_profiles()}
    assert "anime" in unclaimed
