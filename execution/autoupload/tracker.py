"""Crash-safe claims, on a campaign-scoped clip identity. DESIGN.md §6.

Two problems, both proven against the live tracker on 2026-08-02.

**1. Rows are written before the post, so a crash goes unnoticed.**
`cr_tracker.append()` writes its row *after* the post goes out. Attended, a crash
in that window gets caught by eye. Unattended, `check_clip` finds no row and
approves the repeat — the dedup guard goes blind exactly when it is needed. Fixed
by a two-phase write: a claim recorded in a sidecar *before* any bytes leave,
promoted to a tracker row only once the platform confirms.

**2. `clip_filename` is not a unique clip identity.**
`cr_clip_campaign.md` step 9 renames every campaign's clips numerically in its own
folder, so `1.mp4` exists in seven campaigns in the live tracker. `cr_tracker`
keys on the bare filename, which means:

  * `check_clip("1.mp4", "instagram")` blocks every campaign after the first —
    clip #1 of every later campaign is locked out forever;
  * `mark()` updates *every* matching row, so one call wrote the same live_link
    into 7 campaigns' rows (measured, not theorised);
  * `cleanup_ready()` groups by filename and can mark the wrong campaign's file
    for deletion.

So this module keys on **(campaign, clip_filename, platform)** and does its own
row reads and writes rather than routing through `cr_tracker`'s filename-scoped
helpers. Caption and quota checks still delegate — those are genuinely global.

**Planned rows vs posted rows.** Every row in the live tracker is
`upload_status=not_posted` with no live_link: the pipeline writes rows at caption
and assignment time (Steps 6-7) and marks them live later. A row's existence
therefore does NOT mean a post happened. Only a row with a live link or a posted
status blocks; a planned row is *adopted* by the run and updated in place, so
committing does not duplicate it.
"""

from __future__ import annotations

import csv
import fcntl
import json
import os
import sys
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field
from datetime import date, datetime
from pathlib import Path

from .settings import EXECUTION, STALE_CLAIM_MINUTES

if str(EXECUTION) not in sys.path:
    sys.path.insert(0, str(EXECUTION))

import cr_tracker  # noqa: E402


class ClaimError(RuntimeError):
    """A refused claim. Expected outcome, not a crash — but never ignored."""


CLAIMING = "claiming"          # row reserved, upload not yet started
UPLOADING = "uploading"        # bytes are going to the platform right now
UNCONFIRMED = "unconfirmed"    # upload returned, tracker commit did not finish

def _norm(value: str) -> str:
    return (value or "").strip().lower()


def is_posted_row(row: dict) -> bool:
    """Delegates — `cr_tracker` owns this definition now."""
    return cr_tracker.is_posted(row)


@dataclass
class Claim:
    clip_filename: str
    platform: str
    campaign: str = ""
    account_used: str = ""
    caption: str = ""
    source_video: str = ""
    title: str = ""
    state: str = CLAIMING
    claimed_at: str = ""
    upload_started_at: str = ""
    live_link: str = ""
    run_id: str = ""
    pid: int = field(default_factory=os.getpid)

    @property
    def key(self) -> str:
        return claim_key(self.campaign, self.clip_filename, self.platform)

    def age_minutes(self) -> float:
        if not self.claimed_at:
            return float("inf")
        try:
            started = datetime.fromisoformat(self.claimed_at)
        except ValueError:
            return float("inf")
        return (datetime.now() - started).total_seconds() / 60.0

    def is_stale(self, limit_minutes: int = STALE_CLAIM_MINUTES) -> bool:
        return self.age_minutes() > limit_minutes


def claim_key(campaign: str, clip_filename: str, platform: str) -> str:
    """The natural key. Campaign first — filenames repeat across campaigns."""
    return f"{_norm(campaign)}::{_norm(clip_filename)}::{_norm(platform)}"


# --- Tracker rows, campaign-scoped ------------------------------------------


def find_row(campaign: str, clip_filename: str, platform: str) -> dict | None:
    """The one row for this clip in this campaign on this platform, if any."""
    hits = cr_tracker.matching_rows(clip_filename, platform, campaign)
    return hits[0] if hits else None


def check_clip(campaign: str, clip_filename: str, platform: str) -> dict:
    """Campaign-scoped clip check. Delegates — one implementation, not two.

    `cr_tracker.check_clip` gained the campaign argument and the planned-vs-posted
    distinction when this was merged, so this is now a thin argument reorder kept
    for call-site readability (campaign first, matching the claim key order).
    """
    return cr_tracker.check_clip(clip_filename, platform, campaign)


def _write_rows_unlocked(rows: list[dict]) -> None:
    path = cr_tracker.tracker_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(".csv.tmp")
    with temp.open("w", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=cr_tracker.COLUMNS)
        writer.writeheader()
        writer.writerows(rows)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(temp, path)


def _upsert_row_unlocked(record: Claim, *, live_link: str, upload_status: str) -> dict:
    """Adopt the planned row if there is one, else append. Campaign-scoped.

    Deliberately does not call `cr_tracker.append`: that runs the filename-scoped
    `check_clip`, which would reject this row because another campaign happens to
    have a clip with the same name. Every rule it would have enforced was already
    enforced at claim time.
    """
    cr_tracker.init()
    rows = cr_tracker.rows()
    payload = {
        "clip_filename": record.clip_filename,
        "campaign": record.campaign,
        "source_video": record.source_video,
        "platform": record.platform,
        "account_used": record.account_used,
        "caption": record.caption,
        "upload_status": upload_status,
        "live_link": live_link or record.live_link,
        "submitted_to_CR": "",
        "date": (record.claimed_at or datetime.now().isoformat())[:10] or date.today().isoformat(),
    }

    for row in rows:
        if (_norm(row["campaign"]) == _norm(record.campaign)
                and _norm(row["clip_filename"]) == _norm(record.clip_filename)
                and _norm(row["platform"]) == _norm(record.platform)):
            row["upload_status"] = payload["upload_status"]
            row["live_link"] = payload["live_link"]
            if not row["account_used"]:
                row["account_used"] = payload["account_used"]
            if not row["caption"]:
                row["caption"] = payload["caption"]
            if not row["source_video"]:
                row["source_video"] = payload["source_video"]
            _write_rows_unlocked(rows)
            return row

    rows.append({column: payload.get(column, "") for column in cr_tracker.COLUMNS})
    _write_rows_unlocked(rows)
    return rows[-1]


# --- Claim storage ----------------------------------------------------------


def claims_path() -> Path:
    return cr_tracker.output_dir() / "claims.json"


def _lock_path() -> Path:
    return cr_tracker.output_dir() / ".claims.lock"


@contextmanager
def _locked():
    """Exclusive lock across processes. Autonomy means concurrent runs happen."""
    path = _lock_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    handle = path.open("a+")
    try:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        yield
    finally:
        fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        handle.close()


def _read_unlocked() -> dict[str, Claim]:
    path = claims_path()
    if not path.exists():
        return {}
    try:
        raw = json.loads(path.read_text() or "{}")
    except json.JSONDecodeError:
        # A truncated claims file is a crash artefact. Refusing is right: the
        # safe move is a human looking, not this process guessing and posting.
        raise ClaimError(
            f"{path} is not valid JSON — likely a crash mid-write. Inspect it "
            f"before running again; do not delete it blind, it may be the only "
            f"record of an in-flight post."
        ) from None
    known = {f.name for f in Claim.__dataclass_fields__.values()}
    return {k: Claim(**{f: v for f, v in c.items() if f in known}) for k, c in raw.items()}


def _write_unlocked(claims: dict[str, Claim]) -> None:
    path = claims_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps({k: asdict(c) for k, c in claims.items()}, indent=2)
    # Atomic: a crash mid-write must not leave a half-file that reads as "no
    # claims" and licenses a repost.
    temp = path.with_suffix(".json.tmp")
    with temp.open("w") as handle:
        handle.write(payload)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(temp, path)


def all_claims() -> dict[str, Claim]:
    with _locked():
        return _read_unlocked()


# --- The two-phase protocol -------------------------------------------------


def is_taken(campaign: str, clip_filename: str, platform: str) -> tuple[bool, str]:
    """Consult BOTH the tracker and the claims file. Never ask just one."""
    posted = check_clip(campaign, clip_filename, platform)
    if not posted["ok"]:
        return True, posted["reason"]

    with _locked():
        claim = _read_unlocked().get(claim_key(campaign, clip_filename, platform))
    if claim:
        return True, (
            f"{clip_filename} is claimed for {campaign}/{platform} "
            f"(state={claim.state}, {claim.age_minutes():.0f}m old, pid {claim.pid})"
        )
    return False, posted["reason"]


def claim(
    campaign: str,
    clip_filename: str,
    platform: str,
    *,
    account_used: str = "",
    caption: str = "",
    source_video: str = "",
    title: str = "",
    run_id: str = "",
) -> Claim:
    """Reserve a clip+platform BEFORE any bytes leave the machine.

    Enforces the same rules the tracker would enforce at append time, so a
    doomed post is refused before it is made rather than after.
    """
    with _locked():
        claims = _read_unlocked()
        key = claim_key(campaign, clip_filename, platform)

        if key in claims:
            existing = claims[key]
            raise ClaimError(
                f"{campaign}/{clip_filename}/{platform} is already claimed "
                f"(state={existing.state}, {existing.age_minutes():.0f}m old). "
                f"Run `reconcile` — never retry over a live claim."
            )

        posted = check_clip(campaign, clip_filename, platform)
        if not posted["ok"]:
            raise ClaimError(posted["reason"])

        if caption:
            # Caption uniqueness IS global — delegate. But a planned row for this
            # exact job already holds this caption, so exclude it from the check.
            own = find_row(campaign, clip_filename, platform)
            own_caption = _norm(own["caption"]) if own else ""
            if _norm(caption) != own_caption:
                caption_check = cr_tracker.check_caption(caption)
                if not caption_check["ok"]:
                    raise ClaimError(caption_check["reason"])
            for other in claims.values():
                if other.caption and _norm(other.caption) == _norm(caption):
                    raise ClaimError(
                        f"caption is already claimed by in-flight "
                        f"{other.campaign}/{other.clip_filename}/{other.platform}"
                    )

        if account_used:
            quota = cr_tracker.quota(account_used)
            in_flight = sum(
                1 for c in claims.values()
                if cr_tracker.canonical_account(c.account_used)
                == cr_tracker.canonical_account(account_used)
            )
            if quota["remaining"] - in_flight <= 0:
                raise ClaimError(
                    f"{quota['reason']} ({in_flight} more in flight) — "
                    f"cap reached, do not force more"
                )

        record = Claim(
            clip_filename=clip_filename,
            platform=platform,
            campaign=campaign,
            account_used=account_used,
            caption=caption,
            source_video=source_video,
            title=title,
            claimed_at=datetime.now().isoformat(timespec="seconds"),
            run_id=run_id,
        )
        claims[key] = record
        _write_unlocked(claims)
        return record


def set_state(campaign: str, clip_filename: str, platform: str, state: str,
              **fields) -> Claim:
    """Advance a claim's state. `uploading` is the point of no return."""
    with _locked():
        claims = _read_unlocked()
        key = claim_key(campaign, clip_filename, platform)
        if key not in claims:
            raise ClaimError(f"No claim for {campaign}/{clip_filename}/{platform}")
        record = claims[key]
        record.state = state
        if state == UPLOADING and not record.upload_started_at:
            record.upload_started_at = datetime.now().isoformat(timespec="seconds")
        for name, value in fields.items():
            if hasattr(record, name):
                setattr(record, name, value)
        _write_unlocked(claims)
        return record


def commit(campaign: str, clip_filename: str, platform: str, *,
           live_link: str = "", upload_status: str = "live") -> dict:
    """Promote a confirmed claim into a tracker row, then drop the claim.

    Row first, claim second, under one lock. If the process dies between them
    the claim survives with a row already written — `reconcile` sees the row and
    releases the claim. The reverse order could lose the post entirely.
    """
    with _locked():
        claims = _read_unlocked()
        key = claim_key(campaign, clip_filename, platform)
        record = claims.get(key)
        if record is None:
            raise ClaimError(
                f"No claim for {campaign}/{clip_filename}/{platform} — refusing to "
                f"write a tracker row for a post that was never claimed."
            )

        row = _upsert_row_unlocked(record, live_link=live_link, upload_status=upload_status)
        claims.pop(key, None)
        _write_unlocked(claims)

    return row


def release(campaign: str, clip_filename: str, platform: str, *,
            force: bool = False) -> bool:
    """Drop a claim for an attempt that provably never reached the platform.

    Refuses once the claim has reached `uploading` unless forced, because at
    that point "nothing was posted" is a guess. Guessing here is how a batch
    double-posts.
    """
    with _locked():
        claims = _read_unlocked()
        key = claim_key(campaign, clip_filename, platform)
        record = claims.get(key)
        if record is None:
            return False
        if record.state in (UPLOADING, UNCONFIRMED) and not force:
            raise ClaimError(
                f"{campaign}/{clip_filename}/{platform} reached state {record.state!r} "
                f"— bytes may have landed. Check the account, then use --force to "
                f"release or `commit` if it went live. Do not guess."
            )
        claims.pop(key)
        _write_unlocked(claims)
        return True


# --- Reconcile --------------------------------------------------------------


def stale_claims(limit_minutes: int = STALE_CLAIM_MINUTES) -> list[Claim]:
    return [c for c in all_claims().values() if c.is_stale(limit_minutes)]


def reconcile(limit_minutes: int = STALE_CLAIM_MINUTES) -> dict:
    """Classify stale claims into what can be resolved automatically and what cannot.

    Only one case is safe to auto-resolve: a claim whose tracker row already
    records a real post, which means `commit` wrote the row and died before
    dropping the claim. Everything else needs eyes on the actual account — this
    reports, it does not decide.
    """
    resolved, needs_eyes = [], []

    for record in stale_claims(limit_minutes):
        row = find_row(record.campaign, record.clip_filename, record.platform)
        if row is not None and is_posted_row(row):
            release(record.campaign, record.clip_filename, record.platform, force=True)
            resolved.append({
                "campaign": record.campaign,
                "clip": record.clip_filename,
                "platform": record.platform,
                "action": "released — tracker row already records a real post",
                "detail": row.get("live_link") or row.get("upload_status"),
            })
            continue

        needs_eyes.append({
            "campaign": record.campaign,
            "clip": record.clip_filename,
            "platform": record.platform,
            "account": record.account_used,
            "state": record.state,
            "age_minutes": round(record.age_minutes(), 1),
            "question": (
                "did this ever reach the platform? Open the account and look."
                if record.state in (UPLOADING, UNCONFIRMED)
                else "claimed but upload never started — safe to release if the "
                     "account shows nothing"
            ),
        })

    return {
        "stale_limit_minutes": limit_minutes,
        "auto_resolved": resolved,
        "needs_eyes": needs_eyes,
        "clean": not needs_eyes,
    }
