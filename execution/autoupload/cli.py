"""CLI. Every destructive path requires asking for it explicitly.

    python -m autoupload.cli profiles
    python -m autoupload.cli doctor
    python -m autoupload.cli plan     worksheet.json
    python -m autoupload.cli post     worksheet.json --live
    python -m autoupload.cli claims
    python -m autoupload.cli reconcile
    python -m autoupload.cli release  "Coinbase Clipping" 3.mp4 instagram [--force]

`post` is a dry run unless `--live` is passed. That default is deliberate: this
is the layer that makes irreversible, outward-facing changes, and the repo's
posture everywhere else is to refuse rather than warn.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import profiles, resolve, tracker
from .browser import assert_can_launch, brave_is_running
from .runner import WorksheetError, load_worksheet, preflight, run
from .settings import BRAVE_BINARY, BRAVE_ROOT


def cmd_profiles(args) -> int:
    try:
        bindings = profiles.resolve_all()
    except profiles.ProfileError as error:
        print(f"REFUSED  {error}", file=sys.stderr)
        return 1

    for binding in bindings:
        flag = " " if binding.exact_name_match else "~"
        print(f"{flag}{binding.niche.number:>2}. {binding.profile_dir:<10} "
              f"IG @{binding.instagram:<24} YT {binding.youtube}")
        print(f"     {binding.profile_name!r}")

    print("\nUnclaimed (the personal profile must be here):")
    for directory, name in profiles.unclaimed_profiles():
        print(f"  {directory:<10} {name!r}")
    return 0


def cmd_doctor(args) -> int:
    """Everything that must be true before a live run, checked cheaply."""
    checks: list[tuple[str, bool, str]] = []

    checks.append(("Brave binary", BRAVE_BINARY.exists(), str(BRAVE_BINARY)))
    checks.append(("Brave user-data-dir", BRAVE_ROOT.is_dir(), str(BRAVE_ROOT)))
    checks.append((
        "Brave is closed", not brave_is_running(),
        "SingletonLock covers the whole user-data-dir — quit Brave entirely",
    ))

    try:
        bindings = profiles.resolve_all()
        checks.append(("All 10 niches resolve", len(bindings) == 10,
                       f"{len(bindings)} resolved"))
        exact = sum(1 for b in bindings if b.exact_name_match)
        checks.append(("Profile names match exactly", exact == len(bindings),
                       f"{exact}/{len(bindings)} exact"))
    except profiles.ProfileError as error:
        checks.append(("All 10 niches resolve", False, str(error)))

    unclaimed = dict((n, d) for d, n in profiles.unclaimed_profiles())
    forbidden_safe = any(
        profiles.normalise(name) in profiles.FORBIDDEN_KEYS for name in unclaimed
    )
    checks.append(("Personal profile unclaimed", forbidden_safe,
                   f"unclaimed: {sorted(unclaimed) or 'none'}"))

    try:
        import playwright
        checks.append(("Playwright importable", True, playwright.__file__ or ""))
    except ImportError as error:
        checks.append(("Playwright importable", False, str(error)))

    claims = tracker.all_claims()
    checks.append(("No stale claims", not tracker.stale_claims(),
                   f"{len(claims)} open claim(s)"))

    width = max(len(name) for name, _, _ in checks)
    ok = True
    for name, passed, detail in checks:
        ok &= passed
        print(f"[{'PASS' if passed else 'FAIL'}] {name:<{width}}  {detail}")

    print(f"\n{'ready for a live run' if ok else 'NOT ready — fix the FAILs above'}")
    return 0 if ok else 1


def cmd_plan(args) -> int:
    try:
        jobs = load_worksheet(Path(args.worksheet), schedule=not args.no_schedule)
    except (WorksheetError, profiles.ProfileError) as error:
        print(f"REFUSED  {error}", file=sys.stderr)
        return 1

    problems = preflight(jobs)
    for job in jobs:
        when = job.publish_at.strftime("%Y-%m-%d %H:%M") if job.publish_at else "now"
        print(f"  niche {job.niche:>2}  {job.platform:<9} @{job.account:<24} "
              f"{job.clip.name:<12} {when}")

    print(f"\n{len(jobs)} job(s) across "
          f"{len({j.niche for j in jobs})} niche(s)")
    if problems:
        print(f"\n{len(problems)} blocking problem(s):")
        for problem in problems:
            print(f"  - {problem}")
        return 1
    print("preflight clean")
    return 0


def cmd_post(args) -> int:
    try:
        jobs = load_worksheet(Path(args.worksheet), schedule=not args.no_schedule)
    except (WorksheetError, profiles.ProfileError) as error:
        print(f"REFUSED  {error}", file=sys.stderr)
        return 1

    if args.live:
        try:
            assert_can_launch()
        except Exception as error:
            print(f"REFUSED  {error}", file=sys.stderr)
            return 1

    report = run(jobs, dry_run=not args.live, stop_on_error=not args.keep_going)
    summary = report.summary()
    print(json.dumps(summary, indent=2))

    if summary["claims_left_for_reconcile"]:
        print(
            f"\n{summary['claims_left_for_reconcile']} claim(s) left in place — "
            f"bytes may have reached the platform. Run `reconcile` and look at the "
            f"account before re-running anything.",
            file=sys.stderr,
        )
    return 0 if not summary["errors"] and not summary["failed"] else 1


def cmd_claims(args) -> int:
    claims = tracker.all_claims()
    if not claims:
        print("no open claims")
        return 0
    for record in claims.values():
        print(f"{record.campaign:<32} {record.clip_filename:<10} "
              f"{record.platform:<9} {record.state:<12} "
              f"{record.age_minutes():>6.0f}m  @{record.account_used}")
    return 0


def cmd_reconcile(args) -> int:
    report = tracker.reconcile()
    print(json.dumps(report, indent=2))
    return 0 if report["clean"] else 2


def cmd_release(args) -> int:
    try:
        released = tracker.release(args.campaign, args.clip, args.platform,
                                   force=args.force)
    except tracker.ClaimError as error:
        print(f"REFUSED  {error}", file=sys.stderr)
        return 1
    print("released" if released else "no such claim")
    return 0


def cmd_selectors(args) -> int:
    print(json.dumps(resolve.table(), indent=2))
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="autoupload", description=__doc__)
    sub = parser.add_subparsers(dest="cmd", required=True)

    sub.add_parser("profiles", help="niche -> Brave profile bindings")
    sub.add_parser("doctor", help="every precondition for a live run")
    sub.add_parser("claims", help="open claims")
    sub.add_parser("reconcile", help="classify stale claims")
    sub.add_parser("selectors", help="dump the selector table")

    p = sub.add_parser("plan", help="expand + preflight a worksheet, post nothing")
    p.add_argument("worksheet")
    p.add_argument("--no-schedule", action="store_true")

    p = sub.add_parser("post", help="dry run unless --live")
    p.add_argument("worksheet")
    p.add_argument("--live", action="store_true", help="actually post")
    p.add_argument("--no-schedule", action="store_true")
    p.add_argument("--keep-going", action="store_true",
                   help="continue to the next niche after a profile-level failure")

    p = sub.add_parser("release", help="drop a claim")
    p.add_argument("campaign")
    p.add_argument("clip")
    p.add_argument("platform")
    p.add_argument("--force", action="store_true")

    args = parser.parse_args(argv)
    return {
        "profiles": cmd_profiles,
        "doctor": cmd_doctor,
        "plan": cmd_plan,
        "post": cmd_post,
        "claims": cmd_claims,
        "reconcile": cmd_reconcile,
        "release": cmd_release,
        "selectors": cmd_selectors,
    }[args.cmd](args)


if __name__ == "__main__":
    sys.exit(main())
