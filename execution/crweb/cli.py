"""CLI. Every destructive path requires asking for it explicitly.

    python -m crweb.cli doctor
    python -m crweb.cli discover [--screen] [--out FILE]
    python -m crweb.cli brief --url URL --campaign NAME [--candidates FILE]
    python -m crweb.cli join  --url URL --campaign NAME --candidates FILE [--live]
    python -m crweb.cli submit --campaign-url "Name=https://..." [--live]

`join` and `submit` are dry runs unless `--live` is passed. That default is
deliberate: they are the paths that make irreversible, outward-facing changes to
the user's account, and the repo's posture everywhere else is to refuse rather
than warn. `discover` and `brief` are read-only and need no flag.
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime
from pathlib import Path

from .settings import (
    CANDIDATE_DIR,
    CHROME_BINARY,
    CHROME_PROFILE,
    CHROME_ROOT,
    DISCOVER_URL,
    MIN_BUDGET_REMAINING,
    MIN_CPM,
)


def _run_id() -> str:
    return datetime.now().strftime("%Y%m%d-%H%M%S")


def _emit(payload) -> None:
    print(json.dumps(payload, indent=2, ensure_ascii=False, default=str))


# --- doctor -----------------------------------------------------------------


def cmd_doctor(args) -> int:
    from . import browser
    from .selectors import TABLE

    checks: list[tuple[bool, str, str]] = []

    checks.append((CHROME_BINARY.exists(), "Chrome binary", str(CHROME_BINARY)))
    checks.append((CHROME_ROOT.is_dir(), "Chrome user-data-dir", str(CHROME_ROOT)))

    running = browser.chrome_is_running()
    checks.append((
        not running, "Chrome is closed",
        "SingletonLock covers the whole user-data-dir — quit Chrome entirely"
        if running else "no Chrome process holding the profile",
    ))

    profile_dir = CHROME_ROOT / CHROME_PROFILE
    checks.append((profile_dir.is_dir(), f"Profile {CHROME_PROFILE!r} exists", str(profile_dir)))

    try:
        table = TABLE.table()
        keys = sum(len(v) for v in table.values())
        checks.append((bool(table), "selectors.json parses", f"{len(table)} sections, {keys} keys"))
    except Exception as error:
        checks.append((False, "selectors.json parses", str(error)))

    try:
        import cr_filter
        rules = cr_filter.load_rules()
        checks.append((
            True, "cr_filter reachable",
            f"{len(rules['hard_terms'])} terms, {len(rules['blocked_agencies'])} blocked agencies",
        ))
    except Exception as error:
        checks.append((False, "cr_filter reachable", str(error)))

    try:
        import cr_tracker
        checks.append((True, "tracker reachable", str(cr_tracker.tracker_path())))
    except Exception as error:
        checks.append((False, "tracker reachable", str(error)))

    try:
        import playwright  # noqa: F401
        checks.append((True, "Playwright importable", sys.modules["playwright"].__file__ or ""))
    except Exception as error:
        checks.append((False, "Playwright importable", str(error)))

    width = max(len(label) for _, label, _ in checks)
    for ok, label, detail in checks:
        print(f"[{'PASS' if ok else 'FAIL'}] {label:<{width}}  {detail}")

    print()
    print(f"floors: CPM >= ${MIN_CPM}, budget remaining >= ${MIN_BUDGET_REMAINING}")
    print(f"discover: {DISCOVER_URL}")

    failed = [label for ok, label, _ in checks if not ok]
    if failed:
        print(f"\nnot ready: {', '.join(failed)}")
        return 1
    print("\nready for a live run")
    return 0


# --- discover ---------------------------------------------------------------


def cmd_discover(args) -> int:
    from . import browser, discover

    out_path = Path(args.out).expanduser() if args.out else (
        CANDIDATE_DIR / f"candidates_{datetime.now():%Y-%m-%d}.json"
    )
    run_id = _run_id()

    with browser.chrome_context() as context:
        page = browser.blank_page(context)
        try:
            result = discover.read_feed(page, max_scrolls=args.max_scrolls)
        except Exception:
            browser.capture(page, run_id, "discover-failed")
            raise

        candidates = result.candidates()

        payload: dict = {
            "date": datetime.now().strftime("%Y-%m-%d"),
            "source": DISCOVER_URL,
            "scrolls": result.scrolls,
            "found": len(candidates),
            "notes": result.notes,
        }

        if args.screen:
            screened = discover.screen_all(candidates)
            payload["qualified"] = [
                s for s in screened if s["verdict"].get("qualified")
            ]
            payload["rejected"] = [
                s for s in screened if not s["verdict"].get("qualified")
            ]
            payload["qualified_count"] = len(payload["qualified"])
            payload["rejected_count"] = len(payload["rejected"])
        else:
            payload["candidates"] = candidates

    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n")

    print(f"wrote {out_path}")
    print(f"  {payload['found']} card(s) read in {payload['scrolls']} scroll(s)")
    if args.screen:
        print(f"  {payload['qualified_count']} qualified, {payload['rejected_count']} rejected")
        for entry in payload["qualified"]:
            c = entry["candidate"]
            print(f"    QUALIFIED  {c['name']}  {c.get('url', '')}")
    for note in payload["notes"]:
        print(f"  note: {note}")
    return 0


# --- brief ------------------------------------------------------------------


def _load_verdict(path: str | None, campaign: str) -> tuple[dict | None, dict | None]:
    """Return (candidate, verdict) for `campaign` from a discover output file."""
    if not path:
        return None, None
    data = json.loads(Path(path).expanduser().read_text())
    for bucket in ("qualified", "rejected"):
        for entry in data.get(bucket, []):
            if entry["candidate"].get("name") == campaign:
                return entry["candidate"], entry["verdict"]
    for candidate in data.get("candidates", []):
        if candidate.get("name") == campaign:
            return candidate, None
    return None, None


def cmd_brief(args) -> int:
    from . import browser, campaign as campaign_mod

    candidate, _ = _load_verdict(args.candidates, args.campaign)
    run_id = _run_id()

    with browser.chrome_context() as context:
        page = browser.blank_page(context)
        try:
            brief = campaign_mod.extract_brief(page, url=args.url, campaign=args.campaign)
        except Exception:
            browser.capture(page, run_id, "brief-failed")
            raise

    path = brief.save()
    payload = {
        "campaign": args.campaign,
        "brief": str(path),
        "body_chars": len(brief.body),
        "resource_links": brief.resource_links,
        "resource_names": brief.resource_names,
    }

    if candidate is not None:
        payload["rescreen"] = campaign_mod.rescreen_with_brief(candidate, brief)

    _emit(payload)
    return 0


# --- join -------------------------------------------------------------------


def cmd_join(args) -> int:
    from . import browser, campaign as campaign_mod

    candidate, verdict = _load_verdict(args.candidates, args.campaign)
    if verdict is None:
        print(
            f"No cr_filter verdict for {args.campaign!r} in {args.candidates!r}. "
            f"Run `discover --screen` first — joining an unscreened campaign is "
            f"the thing this refuses to do.",
            file=sys.stderr,
        )
        return 2

    run_id = _run_id()
    with browser.chrome_context() as context:
        page = browser.blank_page(context)
        try:
            result = campaign_mod.join(
                page, url=args.url, campaign=args.campaign,
                verdict=verdict, live=args.live,
            )
        except campaign_mod.NotScreened as error:
            print(str(error), file=sys.stderr)
            return 2
        except Exception:
            browser.capture(page, run_id, "join-failed")
            raise

    _emit({
        "campaign": result.campaign, "url": result.url, "status": result.status,
        "live": result.live, "detail": result.detail,
    })
    return 0 if result.status != "unconfirmed" else 1


# --- submit -----------------------------------------------------------------


def _campaign_urls(pairs: list[str] | None) -> dict[str, str]:
    out: dict[str, str] = {}
    for pair in pairs or []:
        if "=" not in pair:
            raise SystemExit(f"--campaign-url expects 'Name=https://...', got {pair!r}")
        name, url = pair.split("=", 1)
        out[name.strip()] = url.strip()
    return out


def cmd_submit(args) -> int:
    from . import browser, submit as submit_mod
    from .selectors import TABLE

    urls = _campaign_urls(args.campaign_url)
    rows = submit_mod.submittable_rows()
    if not rows:
        print("nothing to submit — no tracker row has a live link awaiting submission")
        return 0

    run_id = _run_id()
    with browser.chrome_context() as context:
        page = browser.blank_page(context)
        try:
            report = submit_mod.run(page, campaign_urls=urls, live=args.live, limit=args.limit)
        except Exception:
            browser.capture(page, run_id, "submit-failed")
            raise

    _emit({
        "live": report.live,
        "counts": report.counts(),
        "outcomes": [o.__dict__ for o in report.outcomes],
        "selector_drift": TABLE.drift_report(),
    })
    return 0 if not report.counts().get("failed") else 1


# --- selectors --------------------------------------------------------------


def cmd_selectors(args) -> int:
    from .selectors import TABLE
    _emit(TABLE.table())
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(prog="crweb", description=__doc__)
    sub = ap.add_subparsers(dest="cmd", required=True)

    d = sub.add_parser("doctor", help="every precondition for a live run")
    d.set_defaults(func=cmd_doctor)

    s = sub.add_parser("selectors", help="dump the selector table")
    s.set_defaults(func=cmd_selectors)

    di = sub.add_parser("discover", help="read the Discover feed (read-only)")
    di.add_argument("--screen", action="store_true", help="run cr_filter on every card")
    di.add_argument("--out", help="where to write the candidates JSON")
    di.add_argument("--max-scrolls", type=int, default=None)
    di.set_defaults(func=cmd_discover)

    b = sub.add_parser("brief", help="extract a campaign brief (read-only)")
    b.add_argument("--url", required=True)
    b.add_argument("--campaign", required=True)
    b.add_argument("--candidates", help="discover output, to re-screen with the brief")
    b.set_defaults(func=cmd_brief)

    j = sub.add_parser("join", help="join a screened campaign; dry run unless --live")
    j.add_argument("--url", required=True)
    j.add_argument("--campaign", required=True)
    j.add_argument("--candidates", required=True, help="discover --screen output")
    j.add_argument("--live", action="store_true")
    j.set_defaults(func=cmd_join)

    sb = sub.add_parser("submit", help="submit live links; dry run unless --live")
    sb.add_argument("--campaign-url", action="append",
                    help="'Campaign Name=https://...'; repeatable")
    sb.add_argument("--limit", type=int)
    sb.add_argument("--live", action="store_true")
    sb.set_defaults(func=cmd_submit)

    args = ap.parse_args()
    if getattr(args, "max_scrolls", None) is None and hasattr(args, "max_scrolls"):
        from .settings import MAX_DISCOVER_SCROLLS
        args.max_scrolls = MAX_DISCOVER_SCROLLS
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
