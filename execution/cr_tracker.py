"""The tracker CSV, and the rules it exists to enforce.

SKILL.md calls this file "the single source of truth for three hard rules":
never reuse a caption, never post the same clip twice on one platform, never
re-clip a source video already used for a campaign. Prose cannot enforce those
over hundreds of rows — a query can.

A clip is identified by (campaign, clip_filename, platform), not by filename.
cr_clip_campaign.md step 9 renames every campaign's clips numerically in its own
folder, so `1.mp4` exists in seven campaigns here. Keying on the filename alone
blocked clip #1 of every campaign after the first, and let one `mark()` call
write the same live link into seven campaigns' rows (both measured 2026-08-02).

A row is also a PLAN, not a post: rows are written at caption/assignment time
and marked live later, so only a row with a live link or a posted status counts
as posted. See `is_posted()`.

Caption checking is deliberately fuzzy. SKILL.md says to treat "sounds a bit
like one I wrote last week" as a rewrite signal, not just an exact-string match,
so this compares normalised text with a similarity ratio and reports the closest
prior caption instead of only flagging exact collisions.

CLI:
    python execution/cr_tracker.py init
    python execution/cr_tracker.py check-source "Coco Jones" https://drive/...
    python execution/cr_tracker.py check-caption "her boldest song yet is out now"
    python execution/cr_tracker.py check-clip 3.mp4 instagram --campaign "Coco Jones"
    python execution/cr_tracker.py quota trad.ingfinance
    python execution/cr_tracker.py add row.json
    python execution/cr_tracker.py mark 3.mp4 instagram --live-link https://... --submitted \
        --campaign "Coco Jones"
    python execution/cr_tracker.py pending
    python execution/cr_tracker.py cleanup-ready
    python execution/cr_tracker.py today
"""

import argparse
import csv
import json
import re
import sys
from datetime import date
from difflib import SequenceMatcher
from pathlib import Path

from config import get

COLUMNS = [
    "clip_filename", "campaign", "source_video", "platform", "account_used",
    "caption", "upload_status", "live_link", "submitted_to_CR", "date",
]

# Below this, two captions are different enough to ship. Tuned to catch
# reworded-but-same-angle captions, not just exact repeats.
SIMILARITY_LIMIT = 0.85


def output_dir() -> Path:
    return Path(get("CR_OUTPUT_DIR", "~/Downloads/Content Rewards")).expanduser()


def tracker_path() -> Path:
    return output_dir() / "tracker.csv"


def init() -> Path:
    path = tracker_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    if not path.exists():
        with path.open("w", newline="") as handle:
            csv.DictWriter(handle, fieldnames=COLUMNS).writeheader()
    return path


def rows() -> list[dict]:
    path = tracker_path()
    if not path.exists():
        return []
    with path.open(newline="") as handle:
        return [r for r in csv.DictReader(handle) if any(v.strip() for v in r.values())]


def append(row: dict) -> dict:
    """Append one row after enforcing every rule that applies to it."""
    unknown = set(row) - set(COLUMNS)
    if unknown:
        raise ValueError(f"Unknown columns: {', '.join(sorted(unknown))}")

    complete = {c: str(row.get(c, "")) for c in COLUMNS}
    complete.setdefault("date", "")
    if not complete["date"]:
        complete["date"] = date.today().isoformat()
    if not complete["upload_status"]:
        complete["upload_status"] = "pending"

    blocks = []
    if complete["clip_filename"] and complete["platform"]:
        # Campaign-scoped: the row knows its own campaign, and clip filenames
        # repeat across campaign folders.
        check = check_clip(complete["clip_filename"], complete["platform"],
                           complete["campaign"] or None)
        if not check["ok"]:
            blocks.append(check["reason"])
    if complete["caption"]:
        check = check_caption(complete["caption"])
        if not check["ok"]:
            blocks.append(check["reason"])
    if complete["account_used"]:
        check = quota(complete["account_used"], complete["date"])
        if check["remaining"] <= 0:
            blocks.append(check["reason"])
    if blocks:
        raise ValueError("Refusing to append:\n  - " + "\n  - ".join(blocks))

    init()
    with tracker_path().open("a", newline="") as handle:
        csv.DictWriter(handle, fieldnames=COLUMNS).writerow(complete)
    return complete


# --- The three hard rules ---------------------------------------------------


def check_source(campaign: str, source_video: str) -> dict:
    """Rule 3: a source video is fed to ClipForge once per campaign, ever."""
    campaign_key, source_key = campaign.strip().lower(), source_video.strip().lower()
    for row in rows():
        if (row["campaign"].strip().lower() == campaign_key
                and row["source_video"].strip().lower() == source_key):
            return {
                "ok": False,
                "reason": f"source already clipped for {campaign!r} on {row['date']} "
                          f"(produced {row['clip_filename']}) — pick another source",
                "first_used": row["date"],
            }
    return {"ok": True, "reason": "source is new for this campaign"}


def _normalise(caption: str) -> str:
    text = caption.lower()
    text = re.sub(r"https?://\S+", " ", text)
    text = re.sub(r"#\w+", " ", text)           # hashtags repeat by design
    text = re.sub(r"[^a-z0-9\s]", " ", text)    # emoji, punctuation
    return " ".join(text.split())


def check_caption(caption: str) -> dict:
    """Rule 1: never reuse a caption — not exactly, not approximately."""
    candidate = _normalise(caption)
    if not candidate:
        return {"ok": False, "reason": "caption is empty after normalisation"}

    closest, score = "", 0.0
    for row in rows():
        prior = _normalise(row["caption"])
        if not prior:
            continue
        ratio = SequenceMatcher(None, candidate, prior).ratio()
        if ratio > score:
            closest, score = row["caption"], ratio

    if score >= SIMILARITY_LIMIT:
        verdict = "identical to" if score > 0.99 else f"{score:.0%} similar to"
        return {
            "ok": False,
            "reason": f"caption is {verdict} an existing one — rewrite it",
            "closest": closest,
            "similarity": round(score, 3),
        }
    return {
        "ok": True,
        "reason": "caption is new",
        "closest": closest,
        "similarity": round(score, 3),
    }


# A row in one of these states, or carrying a live link, records a real post.
# Anything else is a plan: the pipeline writes rows at caption/assignment time
# (Steps 6-7) and marks them live later, so a row's existence does NOT mean a
# post happened. Every row in the tracker on 2026-08-02 was `not_posted`.
POSTED_STATES = {"live", "scheduled", "posted", "uploaded", "public", "published"}


def is_posted(row: dict) -> bool:
    return bool(row.get("live_link", "").strip()) or \
        row.get("upload_status", "").strip().lower() in POSTED_STATES


def matching_rows(clip_filename: str, platform: str, campaign: str | None = None) -> list[dict]:
    """Rows for this clip+platform, optionally narrowed to one campaign."""
    clip_key, platform_key = clip_filename.strip().lower(), platform.strip().lower()
    campaign_key = campaign.strip().lower() if campaign is not None else None
    return [
        row for row in rows()
        if row["clip_filename"].strip().lower() == clip_key
        and row["platform"].strip().lower() == platform_key
        and (campaign_key is None or row["campaign"].strip().lower() == campaign_key)
    ]


def check_clip(clip_filename: str, platform: str, campaign: str | None = None) -> dict:
    """Rule 2: one clip posts once per platform (once to IG, once to YT).

    `campaign` is part of the clip's identity and should always be passed.
    cr_clip_campaign.md step 9 renames every campaign's clips numerically in its
    own folder, so `1.mp4` exists in seven campaigns in this tracker. Matching on
    the filename alone blocked clip #1 of every campaign after the first.

    Only a row that records a REAL post blocks. A planned row is reported as
    `planned` so the caller can update it in place instead of duplicating it.
    """
    hits = matching_rows(clip_filename, platform, campaign)
    where = f" for {campaign!r}" if campaign is not None else ""

    posted = [row for row in hits if is_posted(row)]
    if posted:
        row = posted[0]
        return {
            "ok": False,
            "planned": False,
            "reason": f"{clip_filename} already went to {platform}{where} via "
                      f"@{row['account_used']} on {row['date']}"
                      + (f" ({row['live_link']})" if row["live_link"].strip() else ""),
        }

    if hits:
        return {
            "ok": True,
            "planned": True,
            "reason": f"{clip_filename}/{platform}{where} has a planned row "
                      f"(status={hits[0]['upload_status'] or 'blank'}, no live link) "
                      f"— update it in place rather than adding a second row",
        }

    return {"ok": True, "planned": False,
            "reason": f"{clip_filename} not yet posted to {platform}{where}"}


def canonical_account(account: str) -> str:
    """Resolve any way an account has been written down to one stable key.

    Historical rows record accounts as "niche8-AI Hustle Vault"; niches.md calls
    the same account "aihustlvault". Counting those as two accounts would let a
    niche quietly post double its daily cap, so both resolve to "niche8" here.
    Falls back to the normalised raw string when nothing matches.
    """
    raw = account.strip().lstrip("@").lower()
    if not raw:
        return ""
    explicit = re.match(r"niche\s*(\d+)", raw)
    if explicit:
        return f"niche{int(explicit.group(1))}"
    try:
        from cr_niches import load
        for niche in load():
            names = {niche.instagram.lower(), niche.youtube.lower(), niche.name.lower()}
            if any(n and (n == raw or n in raw) for n in names):
                return f"niche{niche.number}"
    except Exception:
        pass  # niches.md unreadable — fall back to raw matching rather than crash
    return raw


def quota(account: str, day: str | None = None) -> dict:
    """The per-account daily cap (10/account/day, Step 7)."""
    day = day or date.today().isoformat()
    cap = int(get("CR_CLIPS_PER_ACCOUNT_PER_DAY", "10"))
    account_key = canonical_account(account)
    used = sum(
        1 for row in rows()
        if canonical_account(row["account_used"]) == account_key
        and row["date"] == day
    )
    remaining = cap - used
    return {
        "account": account, "date": day, "cap": cap, "used": used,
        "remaining": max(0, remaining),
        "reason": f"@{account} is at {used}/{cap} for {day}"
                  + ("" if remaining > 0 else " — cap reached, do not force more"),
    }


# --- Run state --------------------------------------------------------------


def mark(clip_filename: str, platform: str, live_link: str = "",
         upload_status: str = "", submitted: bool = False,
         campaign: str | None = None) -> dict:
    """Update ONE row in place as a post goes live and gets submitted.

    `campaign` disambiguates. Without it this used to update every row sharing
    the filename — measured on 2026-08-02, one call wrote the same live_link into
    7 campaigns' rows, six of them then pointing at another campaign's post. Now
    an ambiguous call raises instead of corrupting rows.
    """
    all_rows = rows()
    hits = [
        row for row in all_rows
        if row["clip_filename"].strip().lower() == clip_filename.strip().lower()
        and row["platform"].strip().lower() == platform.strip().lower()
        and (campaign is None
             or row["campaign"].strip().lower() == campaign.strip().lower())
    ]

    if not hits:
        where = f" in {campaign!r}" if campaign else ""
        raise KeyError(f"No tracker row for {clip_filename} on {platform}{where}")

    if len(hits) > 1:
        campaigns = sorted({row["campaign"] for row in hits})
        raise ValueError(
            f"{clip_filename}/{platform} matches {len(hits)} rows across "
            f"{len(campaigns)} campaigns ({', '.join(campaigns)}). Pass "
            f"--campaign to say which one. Refusing rather than updating all — "
            f"clip filenames repeat across campaign folders."
        )

    hit = hits[0]
    if live_link:
        hit["live_link"] = live_link
    if upload_status:
        hit["upload_status"] = upload_status
    elif live_link:
        hit["upload_status"] = "live"
    if submitted:
        hit["submitted_to_CR"] = "yes"

    with tracker_path().open("w", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=COLUMNS)
        writer.writeheader()
        writer.writerows(all_rows)
    return hit


def pending() -> list[dict]:
    """Rows still owed a live link or a Content Rewards submission."""
    return [
        r for r in rows()
        if r["submitted_to_CR"].strip().lower() not in ("yes", "true", "1")
        or not r["live_link"].strip()
    ]


def cleanup_ready() -> list[dict]:
    """Clips submitted on BOTH platforms — safe to delete locally (Step 5/10).

    Grouped by (campaign, clip), not by filename: `1.mp4` exists in seven
    campaigns here, and grouping by name alone could report a clip as ready to
    delete on the strength of a different campaign's submissions.
    """
    done: dict[tuple[str, str], set[str]] = {}
    for row in rows():
        if row["submitted_to_CR"].strip().lower() in ("yes", "true", "1"):
            key = (row["campaign"], row["clip_filename"])
            done.setdefault(key, set()).add(row["platform"].strip().lower())
    return [
        {"campaign": campaign, "clip_filename": clip}
        for (campaign, clip), platforms in sorted(done.items())
        if {"instagram", "youtube"} <= platforms
    ]


def today_summary(day: str | None = None) -> dict:
    day = day or date.today().isoformat()
    todays = [r for r in rows() if r["date"] == day]
    clips = {r["clip_filename"] for r in todays if r["clip_filename"]}
    target = int(get("CR_DAILY_UNIQUE_CLIP_TARGET", "100"))
    by_account: dict[str, int] = {}
    for row in todays:
        if row["account_used"]:
            by_account[row["account_used"]] = by_account.get(row["account_used"], 0) + 1
    return {
        "date": day,
        "unique_clips": len(clips),
        "target": target,
        "posts": len(todays),
        "live": sum(1 for r in todays if r["live_link"].strip()),
        "submitted": sum(1 for r in todays
                         if r["submitted_to_CR"].strip().lower() in ("yes", "true", "1")),
        "by_account": dict(sorted(by_account.items())),
        "campaigns": sorted({r["campaign"] for r in todays if r["campaign"]}),
    }


def _emit(result) -> None:
    print(json.dumps(result, indent=2))
    if isinstance(result, dict) and result.get("ok") is False:
        sys.exit(2)


def _dispatch(args) -> None:
    if args.cmd == "init":
        print(f"tracker at {init()}")
    elif args.cmd == "check-source":
        _emit(check_source(args.campaign, args.source))
    elif args.cmd == "check-caption":
        _emit(check_caption(args.caption))
    elif args.cmd == "check-clip":
        _emit(check_clip(args.clip, args.platform, args.campaign))
    elif args.cmd == "quota":
        _emit(quota(args.account, args.date))
    elif args.cmd == "add":
        _emit(append(json.loads(Path(args.json_file).read_text())))
    elif args.cmd == "mark":
        _emit(mark(args.clip, args.platform, args.live_link, args.status,
                   args.submitted, args.campaign))
    elif args.cmd == "pending":
        _emit(pending())
    elif args.cmd == "cleanup-ready":
        _emit(cleanup_ready())
    elif args.cmd == "today":
        _emit(today_summary(args.date))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="cmd", required=True)

    sub.add_parser("init")
    p = sub.add_parser("check-source"); p.add_argument("campaign"); p.add_argument("source")
    p = sub.add_parser("check-caption"); p.add_argument("caption")
    p = sub.add_parser("check-clip")
    p.add_argument("clip"); p.add_argument("platform"); p.add_argument("--campaign")
    p = sub.add_parser("quota"); p.add_argument("account"); p.add_argument("--date")
    p = sub.add_parser("add"); p.add_argument("json_file")
    p = sub.add_parser("mark")
    p.add_argument("clip"); p.add_argument("platform")
    p.add_argument("--live-link", default=""); p.add_argument("--status", default="")
    p.add_argument("--submitted", action="store_true")
    p.add_argument("--campaign", help="required when the filename repeats across campaigns")
    sub.add_parser("pending")
    sub.add_parser("cleanup-ready")
    p = sub.add_parser("today"); p.add_argument("--date")

    args = parser.parse_args()
    try:
        _dispatch(args)
    except (ValueError, KeyError) as error:
        # A refused write is an expected outcome, not a crash. Say why, exit 2.
        sys.exit(f"{error}" if isinstance(error, ValueError) else f"{error.args[0]}")
