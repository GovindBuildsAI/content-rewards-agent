"""Prove the Content Rewards mechanism offline — no account is touched.

This runs the REAL discover/join/submit code against local fixture pages. It is
not a mock of those modules; it is those modules, with only the URLs pointed at
files. What it establishes:

  1. The Discover feed is read and every card parsed into a cr_filter candidate.
  2. Screening kills the cases that should die: a drained `$X/$X` budget, a
     missing YouTube tier, and a single rate that names two platforms.
  3. `join` refuses a campaign with no passing verdict, is a no-op without
     --live, and waits for a real confirmation with it.
  4. The brief extractor captures Resources FILE NAMES, not just body text —
     the watermark-in-a-filename miss the directive records.
  5. A failed submission is NOT written to the tracker.
  6. Selector fall-through is detected and reported.

    python execution/crweb/harness/verify_crweb.py [--keep-open]

It launches a THROWAWAY user-data-dir, never the user's real Chrome profile, so
it neither needs Chrome closed nor touches a signed-in session.
"""

from __future__ import annotations

import argparse
import json
import shutil
import sys
import tempfile
from pathlib import Path

EXECUTION = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(EXECUTION))

from playwright.sync_api import sync_playwright  # noqa: E402

from browserlib import LAUNCH_ARGS  # noqa: E402
from crweb import campaign as campaign_mod  # noqa: E402
from crweb import discover as discover_mod  # noqa: E402
from crweb import submit as submit_mod  # noqa: E402
from crweb.selectors import TABLE  # noqa: E402
from crweb.settings import CHROME_BINARY  # noqa: E402

HERE = Path(__file__).parent
DISCOVER = (HERE / "fake_discover.html").resolve()
CAMPAIGN = (HERE / "fake_campaign.html").resolve()
SUBMIT = (HERE / "fake_submit.html").resolve()

LIVE_LINK = "https://www.instagram.com/reel/HARNESS123/"

results: list[tuple[bool, str, str]] = []


def check(ok: bool, label: str, detail: str = "") -> None:
    results.append((bool(ok), label, detail))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--keep-open", action="store_true")
    args = parser.parse_args()

    workdir = Path(tempfile.mkdtemp(prefix="crweb-harness-"))

    try:
        with sync_playwright() as playwright:
            # The real Chrome binary against a THROWAWAY user-data-dir. Using
            # the actual browser (rather than Playwright's bundled Chromium)
            # means this needs no `playwright install`, and the throwaway dir
            # has its own SingletonLock — so it runs happily while the user's
            # own Chrome is open, and cannot see their session.
            context = playwright.chromium.launch_persistent_context(
                user_data_dir=str(workdir / "profile"),
                executable_path=str(CHROME_BINARY),
                headless=False,
                args=list(LAUNCH_ARGS),
                viewport={"width": 1440, "height": 900},
            )
            context.set_default_timeout(15000)
            page = context.pages[0] if context.pages else context.new_page()

            run_discover(page)
            run_join(page)
            run_brief(page)
            run_submit(page)

            drift = TABLE.drift_report()
            check(
                not drift["healthy"],
                "selector fall-through detected and reported",
                json.dumps(drift["fell_through"]),
            )

            if not args.keep_open:
                context.close()
    finally:
        if not args.keep_open:
            shutil.rmtree(workdir, ignore_errors=True)

    width = max(len(label) for _, label, _ in results)
    print()
    for ok, label, detail in results:
        print(f"[{'PASS' if ok else 'FAIL'}] {label:<{width}}  {detail}")

    failed = [label for ok, label, _ in results if not ok]
    print()
    if failed:
        print(f"MECHANISM NOT VERIFIED — {len(failed)} failed: {', '.join(failed)}")
        return 1
    print("MECHANISM VERIFIED")
    return 0


# --- stages -----------------------------------------------------------------

_screened: dict[str, dict] = {}


def run_discover(page) -> None:
    discover_mod.DISCOVER_URL = DISCOVER.as_uri()
    result = discover_mod.read_feed(page, max_scrolls=3)

    check(len(result.cards) == 5, "read every Discover card", f"{len(result.cards)} cards")

    candidates = {c["name"]: c for c in result.candidates()}

    healthy = candidates.get("Trailblazers Podcast x Geoff Woo", {})
    check(
        healthy.get("rates") == {"instagram": 1.8, "youtube": 1.4},
        "per-platform tiers parsed off the card",
        json.dumps(healthy.get("rates")),
    )
    check(
        (healthy.get("budget_spent"), healthy.get("budget_total")) == (900.0, 8000.0),
        "budget read as spent-of-total",
        f"{healthy.get('budget_spent')} of {healthy.get('budget_total')}",
    )

    ouinex = candidates.get("Ouinex Podcast Clipping", {})
    check(
        "x" not in (ouinex.get("rates") or {}),
        "agency name with an x did not invent a Twitter tier",
        json.dumps(ouinex.get("rates")),
    )

    import cr_filter

    for name, candidate in candidates.items():
        _screened[name] = cr_filter.screen(candidate)

    check(
        _screened["Trailblazers Podcast x Geoff Woo"].get("qualified") is True,
        "a healthy campaign qualifies",
    )
    check(
        _screened["Drained Campaign"].get("qualified") is False,
        "a drained $X/$X budget is rejected",
        "; ".join(_screened["Drained Campaign"].get("failures", []))[:80],
    )
    check(
        _screened["Instagram Only Campaign"].get("qualified") is False,
        "a missing YouTube tier is rejected",
        "; ".join(_screened["Instagram Only Campaign"].get("failures", []))[:80],
    )
    check(
        _screened["Shared Rate Campaign"].get("qualified") is False,
        "one rate naming two platforms does not pass as two tiers",
        "; ".join(_screened["Shared Rate Campaign"].get("failures", []))[:80],
    )


def run_join(page) -> None:
    url = CAMPAIGN.as_uri()
    name = "Trailblazers Podcast x Geoff Woo"

    # 1. No verdict at all -> refuse.
    try:
        campaign_mod.join(page, url=url, campaign=name, verdict=None, live=True)
        check(False, "join refuses a campaign with no verdict")
    except campaign_mod.NotScreened:
        check(True, "join refuses a campaign with no verdict")

    # 2. A failing verdict -> refuse, even with --live.
    try:
        campaign_mod.join(
            page, url=url, campaign="Drained Campaign",
            verdict=_screened["Drained Campaign"], live=True,
        )
        check(False, "join refuses a campaign that failed screening")
    except campaign_mod.NotScreened:
        check(True, "join refuses a campaign that failed screening")

    # 3. Dry run -> finds the button, clicks nothing.
    dry = campaign_mod.join(page, url=url, campaign=name, verdict=_screened[name], live=False)
    check(dry.status == "dry_run", "join without --live clicks nothing", dry.detail)
    check(
        page.locator("#joined").is_hidden(),
        "the page confirms nothing was clicked in a dry run",
    )

    # 4. Live -> clicks and waits for the async confirmation.
    live = campaign_mod.join(page, url=url, campaign=name, verdict=_screened[name], live=True)
    check(live.status == "joined", "join --live waits for a real confirmation", live.detail)


def run_brief(page) -> None:
    brief = campaign_mod.extract_brief(
        page, url=CAMPAIGN.as_uri(), campaign="Trailblazers Podcast x Geoff Woo"
    )
    check(len(brief.body) > 40, "brief body extracted", f"{len(brief.body)} chars")

    watermarked = [n for n in brief.resource_names if "WATERMARK" in n.upper()]
    check(
        bool(watermarked),
        "Resources FILE NAMES captured, not just body text",
        watermarked[0] if watermarked else "none found",
    )

    verdict = campaign_mod.rescreen_with_brief(
        {"name": "Trailblazers Podcast x Geoff Woo", "rates": {"instagram": 1.8, "youtube": 1.4},
         "budget_total": 8000, "budget_spent": 900, "platforms": ["instagram", "youtube"]},
        brief,
    )
    check(
        verdict.get("qualified") is False,
        "a watermark hidden in a filename is caught on re-screen",
        "; ".join(verdict.get("failures", []))[:90],
    )


def run_submit(page) -> None:
    marked: list[tuple] = []
    original = submit_mod.cr_tracker.mark
    submit_mod.cr_tracker.mark = lambda *a, **k: marked.append((a, k))  # never touch the real tracker

    try:
        row = {
            "clip_filename": "1.mp4", "campaign": "Harness Campaign",
            "platform": "Instagram", "live_link": LIVE_LINK, "submitted_to_CR": "false",
        }

        dry = submit_mod.submit_one(page, row, url=SUBMIT.as_uri(), live=False)
        check(dry.status == "dry_run", "submit without --live sends nothing", dry.detail)
        check(not marked, "a dry run never writes to the tracker")

        ok = submit_mod.submit_one(page, row, url=SUBMIT.as_uri(), live=True)
        check(ok.status == "submitted", "submit --live waits for confirmation", ok.detail)
        typed = page.locator("#link").input_value()
        check(typed == LIVE_LINK, "the real live link was typed into the field", typed)
        check(len(marked) == 1, "a confirmed submission is recorded once", f"{len(marked)} call(s)")

        marked.clear()
        blank = submit_mod.submit_one(
            page, {**row, "live_link": "  "}, url=SUBMIT.as_uri(), live=True
        )
        check(blank.status == "skipped", "a row with no live link is never submitted", blank.detail)

        marked.clear()
        failed = submit_mod.submit_one(
            page, row, url=SUBMIT.as_uri() + "#dupe", live=True
        )
        check(failed.status == "failed", "a rejected submission is reported as failed", failed.detail[:60])
        check(not marked, "a FAILED submission is not recorded in the tracker")
    finally:
        submit_mod.cr_tracker.mark = original


if __name__ == "__main__":
    sys.exit(main())
