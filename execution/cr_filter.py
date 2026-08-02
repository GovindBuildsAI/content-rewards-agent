"""Decide whether a Content Rewards campaign qualifies. Step 1 + Step 3 pass-1.

Every numeric floor and keyword in SKILL.md's Step 1 lives here instead of in
prose, because a rule the model has to remember mid-task is a rule it can skip.
The disqualifier terms are read live from the skill's own `disqualifiers.md`, so
that file stays the single growing source of truth (Step 11).

What this CANNOT decide is returned as `manual_checks` rather than silently
passed: adult content, account-eligibility wording, compositing-vs-overlay
judgment. Those need a read. The point is that they come back as an explicit
to-answer list instead of being forgotten.

CLI:
    python execution/cr_filter.py terms
    python execution/cr_filter.py screen campaign.json
    python execution/cr_filter.py selftest
"""

import json
import re
import sys
from pathlib import Path

from config import get
from cr_niches import skills_dir

CLIPPER_REFS = "content-rewards-clipper/references"


def disqualifiers_md() -> Path:
    path = skills_dir() / CLIPPER_REFS / "disqualifiers.md"
    if not path.exists():
        raise FileNotFoundError(f"disqualifiers.md not found at {path}")
    return path


def _section(text: str, heading: str) -> str:
    """Return the body under a `## heading`, up to the next `##`."""
    match = re.search(
        rf"^##\s+{re.escape(heading)}.*?$(.*?)(?=^##\s|\Z)",
        text,
        re.MULTILINE | re.DOTALL,
    )
    return match.group(1) if match else ""


def load_rules() -> dict:
    """Parse disqualifiers.md into the mechanical parts + the manual ones."""
    text = disqualifiers_md().read_text()

    keyword_body = _section(text, "Keyword scan")
    pass0_body = _section(text, "Pass-0 gates")
    if not keyword_body or not pass0_body:
        raise ValueError(
            f"Could not find the 'Keyword scan' / 'Pass-0 gates' sections in "
            f"{disqualifiers_md()}. Its headings changed — fix this parser before "
            f"trusting a screening result."
        )

    # Backticked terms are the unambiguous, machine-checkable ones. The prose
    # also backticks file references (`SKILL.md`, `troubleshooting.md`) — those
    # are citations, not terms to scan for.
    terms = [
        t.strip().lower()
        for t in re.findall(r"`([^`]+)`", keyword_body)
        if not t.strip().lower().endswith(".md") and "/" not in t
    ]

    # `bio link` and friends are explicitly NOT disqualifying on their own —
    # they are a Step 8 flag. Keep them separate rather than failing on them.
    flag_only = {"bio link", "link in bio", "tracking link", "overlay"}
    hard_terms = [t for t in terms if t not in flag_only]
    flag_terms = [t for t in terms if t in flag_only]

    # Pass-0 agency gates: bolded names on the region-block and Propaganda
    # bullets. Bullets wrap across source lines, so split on bullets, not lines.
    blocked: list[str] = []
    for bullet in re.split(r"\n\s*-\s+", pass0_body):
        flat = " ".join(bullet.split())
        names = [b.lower() for b in re.findall(r"\*\*([\w][\w .&-]*)\*\*", flat)]
        if "Region-blocked" in flat:
            blocked += [n for n in names if "region-blocked" not in n]
        elif flat.startswith("**Propaganda**"):
            blocked.append("propaganda")
    if not blocked:
        raise ValueError(
            f"Parsed no blocked agencies from {disqualifiers_md()}'s Pass-0 section. "
            f"Check its formatting — a silently empty gate is worse than no gate."
        )

    return {
        "hard_terms": sorted(set(hard_terms)),
        "flag_terms": sorted(set(flag_terms)),
        "blocked_agencies": sorted(set(blocked)),
        "source": str(disqualifiers_md()),
    }


# Judgment calls the scan cannot make. Returned on every screen so the directive
# has to answer them out loud rather than assume they passed.
MANUAL_CHECKS = [
    "Adult/NSFW: is the product, course, or actual source footage sexualized? "
    "(Standing skip, no need to ask the user — see disqualifiers.md 2026-07-25.)",
    "Account eligibility: does the brief demand a dedicated/topic-restricted account, "
    "a new account, or a follower/view minimum the real niche account fails?",
    "Overlay wording: is it a legitimate on-screen-text ask, or multi-source "
    "compositing? Compositing is out of scope for ClipForge.",
    "Spoken dialogue: do the sources actually have speech? Without it the ASR "
    "caption layer is inert — flag to the user as a fit problem before committing.",
    "Risk pattern: Personal-brand + named clipping agency + multi-page rules doc? "
    "If so, read that doc's 'Never Do' section FIRST.",
]


def _rate_ok(rates: dict, floor: float) -> tuple[bool, list[str]]:
    """Both IG and YT must clear the floor — a YT-tier miss is the common one."""
    problems = []
    for platform in ("instagram", "youtube"):
        value = rates.get(platform)
        if value is None:
            problems.append(f"no {platform} payout tier listed")
        elif float(value) < floor:
            problems.append(f"{platform} CPM ${float(value):.2f}/1K is below ${floor:.2f}/1K")
    return not problems, problems


def screen(campaign: dict) -> dict:
    """Screen one campaign. `campaign` is what the agent read off the page.

    Recognised keys:
        name, agency, category            — identity
        rates {instagram, youtube, ...}   — per-platform CPM in $/1K
        cpm                               — fallback single CPM if rates absent
        budget_total, budget_spent        — from the Discover card
        platforms [..]                    — required platforms
        brief_text                        — full extracted text of every doc
        asset_filenames [..]              — Resources section FILE NAMES
    """
    rules = load_rules()
    floor_cpm = float(get("CR_MIN_CPM", "1.0"))
    floor_budget = float(get("CR_MIN_BUDGET_REMAINING", "650"))

    failures: list[str] = []
    warnings: list[str] = []
    passed: list[str] = []

    # --- Pass 0: agency gate (cheapest, kills a campaign regardless of brief) --
    agency = str(campaign.get("agency", "")).lower()
    hit = [a for a in rules["blocked_agencies"] if a and a in agency]
    if hit:
        failures.append(f"PASS-0 blocked agency: {', '.join(hit)} (disqualifiers.md)")
    elif agency:
        passed.append(f"agency {campaign['agency']!r} not on the blocked list")

    # --- Budget remaining ---------------------------------------------------
    total, spent = campaign.get("budget_total"), campaign.get("budget_spent")
    if total is None or spent is None:
        failures.append("budget_total/budget_spent missing — read them off the card")
    else:
        remaining = float(total) - float(spent)
        if remaining < floor_budget:
            failures.append(f"${remaining:,.0f} remaining is below the ${floor_budget:,.0f} floor")
        else:
            passed.append(f"${remaining:,.0f} budget remaining")

    # --- CPM, per platform --------------------------------------------------
    rates = campaign.get("rates") or {}
    if rates:
        ok, problems = _rate_ok(rates, floor_cpm)
        (passed if ok else failures).extend(
            problems or [f"IG+YT CPM both clear ${floor_cpm:.2f}/1K"]
        )
    elif campaign.get("cpm") is not None:
        value = float(campaign["cpm"])
        if value < floor_cpm:
            failures.append(f"CPM ${value:.2f}/1K is below ${floor_cpm:.2f}/1K")
        else:
            passed.append(f"CPM ${value:.2f}/1K")
            warnings.append(
                "Single CPM given, not per-platform rates. Check the YouTube tier "
                "specifically — a missing/low YT tier is the most common miss."
            )
    else:
        failures.append("no CPM or per-platform rates supplied")

    # --- Both platforms required -------------------------------------------
    platforms = {str(p).lower() for p in campaign.get("platforms", [])}
    missing = {"instagram", "youtube"} - platforms
    if not platforms:
        failures.append("platforms not supplied")
    elif missing:
        failures.append(f"does not require {', '.join(sorted(missing))} — dual-platform only")
    else:
        passed.append("requires both Instagram and YouTube")

    # --- Keyword scan over brief text AND asset file names ------------------
    haystack = " \n ".join(
        [str(campaign.get("brief_text", ""))] + list(campaign.get("asset_filenames", []))
    ).lower()
    if not haystack.strip():
        warnings.append(
            "No brief_text supplied — this was a Discover-card screen only. "
            "Re-run after Step 3 with the full extracted text and asset file names."
        )
    else:
        for term in rules["hard_terms"]:
            if term in haystack:
                failures.append(f"disqualifying term found: {term!r}")
        for term in rules["flag_terms"]:
            if term in haystack:
                warnings.append(f"flag term {term!r} present — carry into Step 8, not a fail")
        if not any(t in haystack for t in rules["hard_terms"]):
            passed.append(f"clean against {len(rules['hard_terms'])} disqualifier terms")

    return {
        "campaign": campaign.get("name", "(unnamed)"),
        "qualified": not failures,
        "verdict": "QUALIFIED" if not failures else "DISQUALIFIED",
        "failures": failures,
        "warnings": warnings,
        "passed": passed,
        "manual_checks": MANUAL_CHECKS,
        "floors": {"cpm": floor_cpm, "budget_remaining": floor_budget},
    }


def selftest() -> int:
    """Confirm the parser still finds what disqualifiers.md is known to contain."""
    rules = load_rules()
    problems = []
    for expected in ("watermark", "composite", "opus clip"):
        if expected not in rules["hard_terms"]:
            problems.append(f"expected hard term {expected!r} not parsed")
    for expected in ("cliphaus", "cliplaunch", "propaganda"):
        if expected not in rules["blocked_agencies"]:
            problems.append(f"expected blocked agency {expected!r} not parsed")

    good = screen({
        "name": "Good Campaign", "agency": "Clip Farm", "rates": {"instagram": 2.0, "youtube": 2.0},
        "budget_total": 250000, "budget_spent": 1000, "platforms": ["instagram", "youtube"],
        "brief_text": "Post clips of the podcast. Tag the account.",
    })
    if not good["qualified"]:
        problems.append(f"clean campaign was rejected: {good['failures']}")

    bad = screen({
        "name": "Bad Campaign", "agency": "ClipHaus", "rates": {"instagram": 0.5},
        "budget_total": 1000, "budget_spent": 900, "platforms": ["tiktok"],
        "brief_text": "No AI subtitles.", "asset_filenames": ["logo-watermark.png"],
    })
    for needle in ("blocked agency", "below the", "does not require", "watermark"):
        if not any(needle in f for f in bad["failures"]):
            problems.append(f"bad campaign missed {needle!r}: {bad['failures']}")

    for problem in problems:
        print(f"FAIL  {problem}")
    if not problems:
        print(f"OK    {len(rules['hard_terms'])} hard terms, "
              f"{len(rules['blocked_agencies'])} blocked agencies, both fixtures correct")
    return 1 if problems else 0


if __name__ == "__main__":
    args = sys.argv[1:]
    command = args[0] if args else "terms"

    if command == "terms":
        print(json.dumps(load_rules(), indent=2))
    elif command == "screen":
        payload = json.loads(Path(args[1]).read_text()) if len(args) > 1 else json.load(sys.stdin)
        campaigns = payload if isinstance(payload, list) else [payload]
        results = [screen(c) for c in campaigns]
        print(json.dumps(results if len(results) > 1 else results[0], indent=2))
        sys.exit(0 if all(r["qualified"] for r in results) else 2)
    elif command == "selftest":
        sys.exit(selftest())
    else:
        sys.exit("Usage: cr_filter.py [terms | screen <file.json> | selftest]")
