"""Niche -> Brave profile directory, derived from data we already trust.

niches.md records a `deviceId` it calls provisional and a positional profile name
it says drifts. Neither is safe to automate against. But Brave's own `Local
State` maps each profile *directory* to the literal name the profile was created
under, and those names match niches.md's "Brave profile name" column exactly for
all ten niches (verified 2026-08-02, see probe_profiles.py).

So the resolution chain is: niche number -> niches.md profile name -> Local State
-> profile directory. No deviceId, no identity glance, no positional guessing.

Safety posture: this module resolves ONLY profiles a niche claims, and refuses
any profile on the forbidden list even if niches.md were edited to claim it.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from .settings import BRAVE_ROOT, FORBIDDEN_PROFILE_NAMES, EXECUTION  # noqa: F401

import sys

if str(EXECUTION) not in sys.path:
    sys.path.insert(0, str(EXECUTION))

from cr_niches import Niche, load as load_niches  # noqa: E402


class ProfileError(RuntimeError):
    """Refusing to resolve a profile. Never downgraded to a warning."""


@dataclass(frozen=True)
class ProfileBinding:
    """One niche, bound to one on-disk Brave profile."""

    niche: Niche
    profile_dir: str          # e.g. "Profile 5"
    profile_name: str         # the name Brave has, not the name niches.md has
    exact_name_match: bool

    @property
    def path(self) -> Path:
        return BRAVE_ROOT / self.profile_dir

    @property
    def instagram(self) -> str:
        return self.niche.instagram

    @property
    def youtube(self) -> str:
        return self.niche.youtube

    def account_for(self, platform: str) -> str:
        if platform == "instagram":
            return self.instagram
        if platform == "youtube":
            return self.youtube
        raise ProfileError(f"Unknown platform {platform!r}")


def normalise(name: str) -> str:
    """Profile names are hand-typed: '1- sports' / '1 - sports' / '1. sports'."""
    return "".join(c for c in name.lower() if c.isalnum())


FORBIDDEN_KEYS = {normalise(n) for n in FORBIDDEN_PROFILE_NAMES}


@lru_cache(maxsize=1)
def brave_profile_index() -> dict[str, str]:
    """Profile display name -> profile directory, from Brave's Local State."""
    state = BRAVE_ROOT / "Local State"
    if not state.exists():
        raise ProfileError(
            f"Brave Local State not found at {state}. Set BRAVE_USER_DATA_DIR in "
            f".env if Brave lives somewhere else on this machine."
        )
    try:
        cache = json.loads(state.read_text()).get("profile", {}).get("info_cache", {})
    except json.JSONDecodeError as error:
        raise ProfileError(f"Brave Local State is not readable JSON: {error}") from None
    if not cache:
        raise ProfileError(
            f"No profiles in {state}'s profile.info_cache. Brave's format may have "
            f"changed — fix this before trusting any profile resolution."
        )
    return {entry.get("name", ""): directory for directory, entry in cache.items()}


def resolve(niche: Niche) -> ProfileBinding:
    """Bind one niche to its Brave profile directory, or refuse."""
    index = brave_profile_index()
    lookup = {normalise(name): (name, directory) for name, directory in index.items()}
    key = normalise(niche.brave_profile)

    if not key:
        raise ProfileError(
            f"Niche {niche.number} ({niche.name}) has no 'Brave profile name' in "
            f"niches.md. Fill that column in before automating this niche."
        )

    hit = lookup.get(key)
    if hit is None:
        # Tolerate punctuation drift between the two files, but only when the
        # containment match is unambiguous. Two candidates is a refusal, not a
        # coin flip — picking the wrong profile posts to the wrong account.
        candidates = [v for k, v in lookup.items() if key in k or k in key]
        if len(candidates) == 1:
            hit = candidates[0]
        elif len(candidates) > 1:
            names = ", ".join(repr(n) for n, _ in candidates)
            raise ProfileError(
                f"Niche {niche.number}'s profile name {niche.brave_profile!r} matches "
                f"more than one Brave profile ({names}). Disambiguate niches.md."
            )
        else:
            available = ", ".join(repr(n) for n in sorted(index))
            raise ProfileError(
                f"Niche {niche.number}'s profile {niche.brave_profile!r} matches no "
                f"Brave profile. Available: {available}"
            )

    profile_name, profile_dir = hit

    if normalise(profile_name) in FORBIDDEN_KEYS:
        raise ProfileError(
            f"Niche {niche.number} resolves to the forbidden profile "
            f"{profile_name!r}. niches.md: never post, scroll or act from it. "
            f"Refusing regardless of what the account map says."
        )

    if not (BRAVE_ROOT / profile_dir).is_dir():
        raise ProfileError(
            f"Brave lists profile {profile_dir!r} but {BRAVE_ROOT / profile_dir} "
            f"does not exist on disk."
        )

    return ProfileBinding(
        niche=niche,
        profile_dir=profile_dir,
        profile_name=profile_name,
        exact_name_match=profile_name == niche.brave_profile,
    )


def resolve_all() -> list[ProfileBinding]:
    """Every niche, bound. Raises on the first one that cannot be resolved."""
    return [resolve(niche) for niche in load_niches()]


def by_number(number: int) -> ProfileBinding:
    for binding in resolve_all():
        if binding.niche.number == number:
            return binding
    raise ProfileError(f"No niche #{number} in niches.md")


def unclaimed_profiles() -> list[tuple[str, str]]:
    """(directory, name) for every Brave profile no niche claims.

    The forbidden personal profile must appear here. If it ever stops appearing,
    something has claimed it and preflight should stop the run.
    """
    claimed = {b.profile_dir for b in resolve_all()}
    return sorted(
        (directory, name)
        for name, directory in brave_profile_index().items()
        if directory not in claimed
    )
