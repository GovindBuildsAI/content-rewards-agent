"""Read the niche account map — the single source of truth for routing.

`_shared/references/niches.md` in the clipping project owns this data. Both
skills (clipper + warm-up scrolling) read that file, so this script parses it
rather than keeping a second copy that could drift.

What it answers: which Instagram handle, YouTube channel, Brave profile,
deviceId and VPN location belong to a niche, and whether that channel's
one-time US location setup has been done.

CLI:
    python execution/cr_niches.py list
    python execution/cr_niches.py get 4
    python execution/cr_niches.py match "trading streamer talks about the market"
"""

import json
import re
import sys
from dataclasses import asdict, dataclass
from pathlib import Path

from config import get

# The "anime" profile is personal use. It is not in the table below and must
# never be posted or scrolled from — see niches.md's closing note.


@dataclass
class Niche:
    number: int
    name: str
    category: str
    instagram: str
    youtube: str
    brave_profile: str
    device_id: str
    vpn_location: str
    yt_location_set: bool
    notes: str

    def as_dict(self) -> dict:
        return asdict(self)


def clipping_root() -> Path:
    root = Path(get("CLIPPING_ROOT", "~/Desktop/cliping")).expanduser()
    if not root.exists():
        raise FileNotFoundError(
            f"CLIPPING_ROOT does not exist: {root}. Set it in .env to the folder "
            f"holding clipping-tool-main/ and .claude/skills/."
        )
    return root


def skills_dir() -> Path:
    return clipping_root() / ".claude" / "skills"


def niches_md() -> Path:
    path = skills_dir() / "_shared" / "references" / "niches.md"
    if not path.exists():
        raise FileNotFoundError(f"niches.md not found at {path}")
    return path


def _cells(line: str) -> list[str]:
    return [c.strip() for c in line.strip().strip("|").split("|")]


def _rows(text: str, header_starts: str) -> list[list[str]]:
    """Pull the body rows of the markdown table whose header starts with a token."""
    out: list[list[str]] = []
    in_table = False
    for line in text.splitlines():
        if not line.lstrip().startswith("|"):
            in_table = False
            continue
        cells = _cells(line)
        if not in_table:
            if cells and cells[0] == header_starts:
                in_table = True
            continue
        if set("".join(cells)) <= set("-: "):  # the |---|---| separator
            continue
        out.append(cells)
    return out


def load() -> list[Niche]:
    """Parse both tables in niches.md and join them on niche number."""
    text = niches_md().read_text()

    # Priority table: | # | Niche | Primary category | What it looks like |
    meta: dict[int, tuple[str, str]] = {}
    for cells in _rows(text, "#"):
        if len(cells) >= 3 and cells[0].isdigit():
            meta[int(cells[0])] = (cells[1], cells[2])

    # Account map: | Niche # | IG | YT | Brave profile | YT loc? | deviceId | VPN | Notes |
    niches: list[Niche] = []
    for cells in _rows(text, "Niche #"):
        if not cells or not cells[0].isdigit():
            continue
        cells += [""] * (8 - len(cells))
        number = int(cells[0])
        name, category = meta.get(number, ("", ""))
        niches.append(
            Niche(
                number=number,
                name=name,
                category=category,
                instagram=cells[1],
                youtube=cells[2],
                brave_profile=cells[3].strip('"'),
                yt_location_set=cells[4].startswith("✅"),
                device_id=cells[5].strip("`"),
                vpn_location=cells[6],
                notes=cells[7],
            )
        )
    if not niches:
        raise ValueError(
            f"Parsed no account-map rows from {niches_md()}. The table header or "
            f"column order may have changed — check it before trusting a run."
        )
    return sorted(niches, key=lambda n: n.number)


def get_niche(number: int) -> Niche:
    for niche in load():
        if niche.number == number:
            return niche
    raise KeyError(f"No niche #{number}. Known: {[n.number for n in load()]}")


def match(text: str) -> list[dict]:
    """Rank niches against free text (a campaign title/brief). Advisory only.

    Deliberately a hint, not a decision: Step 7 is a real niche judgment call and
    a keyword score cannot make it. Use this to shortlist, then choose.
    """
    keywords = {
        1: ["gaming", "stream", "twitch", "gameplay", "clutch", "streamer"],
        2: ["podcast", "talk show", "interview", "episode", "host"],
        3: ["football", "soccer", "sports", "fifa", "match", "goal", "athlete"],
        4: ["finance", "trading", "stock", "crypto", "market", "invest", "trader"],
        5: ["business", "entrepreneur", "founder", "hustle", "mindset", "motivat"],
        6: ["health", "fitness", "wellness", "workout", "nutrition", "medical"],
        7: ["casino", "gambling", "slots", "bet", "jackpot", "poker"],
        8: ["ai ", "artificial intelligence", "saas", "tech product", "app demo", "tool"],
        9: ["consumer", "product demo", "ugc", "gadget", "review", "unboxing"],
        10: ["celebrity", "pop culture", "reaction", "red carpet", "artist", "music"],
    }
    low = text.lower()
    scored = []
    for niche in load():
        hits = [k for k in keywords.get(niche.number, []) if k in low]
        if hits:
            scored.append({**niche.as_dict(), "score": len(hits), "matched": hits})
    return sorted(scored, key=lambda r: (-r["score"], r["number"]))


def _print_table(niches: list[Niche]) -> None:
    for n in niches:
        loc = "US set" if n.yt_location_set else "NEEDS US LOCATION SETUP"
        print(f"{n.number:>2}. {n.name}")
        print(f"    IG @{n.instagram}  |  YT {n.youtube}  ({loc})")
        print(f"    profile {n.brave_profile!r}  device {n.device_id}  VPN {n.vpn_location}")
        if n.notes:
            print(f"    note: {n.notes}")


if __name__ == "__main__":
    args = sys.argv[1:]
    command = args[0] if args else "list"

    if command == "list":
        _print_table(load())
    elif command == "get":
        print(json.dumps(get_niche(int(args[1])).as_dict(), indent=2))
    elif command == "match":
        print(json.dumps(match(" ".join(args[1:])), indent=2))
    else:
        sys.exit("Usage: cr_niches.py [list | get <n> | match <text>]")
