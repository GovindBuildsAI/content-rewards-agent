#!/usr/bin/env python3
"""Bridge the tracker to the autoupload worksheet.

The batch lives in two CSVs — `tracker.csv` (source of truth) and
`posting_worksheet_<date>.csv` (the Step 8 artefact, with resolved file paths
and niche numbers). `autoupload` consumes neither: it wants a worksheet.json
whose jobs carry a clip path, a niche, and per-platform captions.

Nothing bridged the two. The 84-row batch built on 2026-07-31 sat unposted for
10 days behind exactly that gap, so this is the missing link, not a
convenience: `build` produces a worksheet.json that `autoupload plan` accepts.

Two things it refuses rather than warns about, because both already shipped
broken work:

  - a clip named in the CSV that is not on disk — a half-complete worksheet
    looks fine in `plan` and silently drops posts
  - a row whose account_used disagrees with the tracker on campaign+clip —
    a clip is identified by (campaign, filename, platform), never the filename
    alone, and `1.mp4` exists in seven campaigns here

YouTube needs a title and the CSVs carry only a description. `--titles` decides
where it comes from; there is no silent default, for the same reason
`captions.get_preset()` now raises instead of falling back to bold_white.

CLI:
    python execution/cr_worksheet.py build \
        --posting-worksheet "~/Downloads/Content Rewards/posting_worksheet_2026-07-31.csv" \
        --out .tmp/worksheet_backlog.json
    python execution/cr_worksheet.py build ... --exclude "Coinbase Clipping"
    python execution/cr_worksheet.py verify --out .tmp/worksheet_backlog.json
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import re
import sys
from pathlib import Path

CR_ROOT = Path(os.path.expanduser("~/Downloads/Content Rewards"))
TRACKER = CR_ROOT / "tracker.csv"

# YouTube hard-caps the title field; the driver truncates to the same number.
YT_TITLE_MAX = 100

PLATFORM_KEY = {"instagram": "instagram", "youtube": "youtube"}


def _niche_of(account: str) -> int:
    """`niche10-Pop Cult entertainment` -> 10.

    The label half drifts (the same channel appeared as both
    'Pop Cult entertainment' and 'niche10-Pop Cult entertainment' before the
    07-31 normalisation). The `nicheN-` prefix is the stable part.
    """
    m = re.match(r"\s*niche\s*(\d+)\s*-", account, re.I)
    if not m:
        raise ValueError(f"cannot read a niche number from account {account!r}")
    n = int(m.group(1))
    if not 1 <= n <= 10:
        raise ValueError(f"niche {n} out of range in account {account!r}")
    return n


# A title this short is a fragment, not a title — "Early vs", "Follow main
# @Ouinexofficial". Below this the deriver keeps reading instead of cutting.
_MIN_TITLE = 30

# Campaign-mandated attribution that leads many descriptions. It is a
# requirement bullet, never a title, and it is identical across every clip in
# the campaign — 7 Ouinex clips all derived to "Follow main @Ouinexofficial"
# before this was stripped.
_BOILERPLATE = re.compile(
    r"^\s*(?:follow(?:\s+main)?|subscribe\s+to|credit)\b[^.!?]*?"
    r"(?:[.!?]|\s+[—–-]\s+|$)",
    re.I,
)


def _derive_title(caption: str) -> str:
    """First real clause of the approved description, hashtags stripped.

    Deliberately conservative: the captions cleared the Step 8 gate, so leading
    with their own opening clause keeps the title inside what was approved
    rather than inventing new copy at posting time.

    Returns "" when nothing usable survives — the caller refuses the row rather
    than posting a fragment as a YouTube title.
    """
    text = " ".join(caption.split())

    # Peel attribution prefixes until the real copy starts.
    for _ in range(3):
        stripped = _BOILERPLATE.sub("", text, count=1).strip()
        if stripped == text or not stripped:
            break
        text = stripped

    text = re.sub(r"#\w+", "", text).strip()

    # Cut at the first sentence boundary; if that leaves a fragment, keep
    # reading. An em-dash only counts as a boundary once there is enough
    # before it to stand as a title on its own.
    candidates = re.split(r"(?<=[.!?])\s+", text)
    title = ""
    for part in candidates:
        title = f"{title} {part}".strip() if title else part.strip()
        if len(title) >= _MIN_TITLE:
            break

    if len(title) > YT_TITLE_MAX:
        head = re.split(r"\s+[—–]\s+", title, maxsplit=1)[0].strip()
        title = head if _MIN_TITLE <= len(head) <= YT_TITLE_MAX else title

    title = title.strip(" .,-—–|")
    if len(title) > YT_TITLE_MAX:
        title = title[:YT_TITLE_MAX].rsplit(" ", 1)[0].rstrip(" .,-—–|")

    # Stripping an attribution prefix usually leaves the sentence mid-flow and
    # lowercase. Only the first character changes; the rest keeps the approved
    # casing, including deliberate lowercase brand names.
    if title and title[0].islower():
        title = title[0].upper() + title[1:]

    return title if len(title) >= _MIN_TITLE else ""


def _load_tracker() -> dict:
    """(campaign, clip, platform) -> row, for cross-checking the CSV."""
    if not TRACKER.exists():
        return {}
    out = {}
    with TRACKER.open(newline="") as fh:
        for row in csv.DictReader(fh):
            key = (
                row["campaign"].strip(),
                row["clip_filename"].strip(),
                row["platform"].strip().lower(),
            )
            out[key] = row
    return out


def build(args) -> int:
    src = Path(os.path.expanduser(args.posting_worksheet))
    if not src.exists():
        print(f"no posting worksheet at {src}", file=sys.stderr)
        return 2

    with src.open(newline="") as fh:
        rows = list(csv.DictReader(fh))
    if not rows:
        print("posting worksheet is empty", file=sys.stderr)
        return 2

    tracker = _load_tracker()
    excluded = {e.strip() for e in (args.exclude or [])}

    jobs: dict[tuple[str, str], dict] = {}
    problems: list[str] = []
    skipped_excluded = 0
    skipped_posted = 0

    for i, row in enumerate(rows, start=2):  # header is line 1
        campaign = row["campaign"].strip()
        clip = row["clip"].strip()
        platform = row["platform"].strip().lower()

        if campaign in excluded:
            skipped_excluded += 1
            continue

        if platform not in PLATFORM_KEY:
            problems.append(f"line {i}: unknown platform {platform!r}")
            continue

        # The tracker is the source of truth on what is still outstanding.
        trow = tracker.get((campaign, clip, platform))
        if trow is None:
            problems.append(
                f"line {i}: {campaign}/{clip} [{platform}] has no tracker row — "
                "refusing to post something the tracker does not know about"
            )
            continue
        if trow["live_link"].strip() or trow["upload_status"].strip() != "not_posted":
            skipped_posted += 1
            continue

        # Cross-check the account the CSV names against the tracker's.
        if trow["account_used"].strip() != row["account"].strip():
            try:
                if _niche_of(trow["account_used"]) != _niche_of(row["account"]):
                    problems.append(
                        f"line {i}: {campaign}/{clip} [{platform}] account disagrees — "
                        f"tracker {trow['account_used']!r} vs worksheet {row['account']!r}"
                    )
                    continue
            except ValueError as exc:
                problems.append(f"line {i}: {exc}")
                continue

        try:
            niche = _niche_of(row["account"])
        except ValueError as exc:
            problems.append(f"line {i}: {exc}")
            continue

        clip_path = CR_ROOT / row["file"].strip()
        if not clip_path.exists():
            problems.append(f"line {i}: clip not on disk: {clip_path}")
            continue

        key = (campaign, clip)
        job = jobs.setdefault(
            key,
            {
                "clip": str(clip_path),
                "niche": niche,
                "campaign": campaign,
                "source_video": trow.get("source_video", "").strip(),
                "platforms": {},
            },
        )
        if job["niche"] != niche:
            problems.append(
                f"line {i}: {campaign}/{clip} maps to niche {niche} here but "
                f"niche {job['niche']} on its other platform row"
            )
            continue

        caption = row["caption"].strip()
        if not caption:
            problems.append(f"line {i}: {campaign}/{clip} [{platform}] has an empty caption")
            continue

        spec = {"caption": caption}
        if platform == "youtube":
            if args.titles == "derive":
                title = _derive_title(caption)
            else:  # "require"
                title = row.get("title", "").strip()
            if not title:
                problems.append(
                    f"line {i}: {campaign}/{clip} needs a YouTube title "
                    f"(--titles={args.titles} produced nothing)"
                )
                continue
            spec["title"] = title

        job["platforms"][PLATFORM_KEY[platform]] = spec

    # A clip with only one of its two platform rows usable is a half-post.
    for (campaign, clip), job in list(jobs.items()):
        if not job["platforms"]:
            del jobs[(campaign, clip)]

    if problems:
        print(f"REFUSING to write a worksheet — {len(problems)} problem(s):", file=sys.stderr)
        for p in problems:
            print(f"  {p}", file=sys.stderr)
        return 3

    out_jobs = [jobs[k] for k in sorted(jobs)]
    doc = {
        "_comment": (
            f"Generated by cr_worksheet.py from {src.name}. "
            "Accounts are intentionally absent — autoupload resolves them from "
            "niches.md via the niche number, so a worksheet cannot send a clip "
            "to the wrong account."
        ),
        "date": args.date,
        "jobs": out_jobs,
    }

    out = Path(os.path.expanduser(args.out))
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(doc, indent=2, ensure_ascii=False) + "\n")

    posts = sum(len(j["platforms"]) for j in out_jobs)
    print(f"wrote {out}")
    print(f"  {len(out_jobs)} clip(s) -> {posts} post(s)")
    if skipped_excluded:
        print(f"  {skipped_excluded} row(s) skipped by --exclude")
    if skipped_posted:
        print(f"  {skipped_posted} row(s) skipped — already posted per tracker")
    return 0


def verify(args) -> int:
    out = Path(os.path.expanduser(args.out))
    if not out.exists():
        print(f"no worksheet at {out}", file=sys.stderr)
        return 2
    doc = json.loads(out.read_text())
    missing = [j["clip"] for j in doc["jobs"] if not Path(j["clip"]).exists()]
    if missing:
        print(f"{len(missing)} clip(s) named in the worksheet are not on disk:", file=sys.stderr)
        for m in missing:
            print(f"  {m}", file=sys.stderr)
        return 3
    posts = sum(len(j["platforms"]) for j in doc["jobs"])
    print(f"ok  {len(doc['jobs'])} clip(s), {posts} post(s), every file present")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(prog="cr_worksheet.py", description=__doc__)
    sub = ap.add_subparsers(dest="cmd", required=True)

    b = sub.add_parser("build", help="tracker + posting CSV -> autoupload worksheet.json")
    b.add_argument("--posting-worksheet", required=True)
    b.add_argument("--out", required=True)
    b.add_argument("--date", required=True, help="the run date recorded in the worksheet")
    b.add_argument("--exclude", action="append", help="campaign to leave out; repeatable")
    b.add_argument(
        "--titles",
        choices=["derive", "require"],
        default="require",
        help="'require' reads a title column; 'derive' takes the caption's opening clause",
    )
    b.set_defaults(func=build)

    v = sub.add_parser("verify", help="every clip in a worksheet is on disk")
    v.add_argument("--out", required=True)
    v.set_defaults(func=verify)

    args = ap.parse_args()
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
