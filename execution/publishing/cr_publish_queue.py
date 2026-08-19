"""The durable publish queue — what makes unattended posting safe to crash.

The browser pipeline's resume point is the tracker CSV, which only records a post
*after* it happened. That is fine when a human is watching: they can see the half
-finished upload on screen. An unattended run has no such witness, so the failure
mode it must survive is dying between "the platform accepted this" and "we wrote
that down". Retrying blindly there double-posts.

So intent is written down BEFORE the API call, and the (clip, platform) pair is a
UNIQUE constraint rather than a convention. That is the same rule as the tracker's
Rule 2 — one clip posts once per platform — moved from prose into the storage
engine, where a retry cannot talk its way past it.

State machine:

    queued ──claim()──> in_flight ──schedule()──> scheduled ──mark_live()──> live
                            │                                                  │
                            └──fail()──> queued (retry) ─┐              submitted
                                         abandoned <─────┘ (attempts exhausted)

`in_flight` rows found at startup are the dangerous ones: the process died mid-
call and we do not know whether the platform acted. They are never auto-retried.
`recover()` lists them for a human (or a reconciliation call against the platform
by idempotency_key) to resolve.

CLI:
    python cr_publish_queue.py init
    python cr_publish_queue.py enqueue job.json
    python cr_publish_queue.py due --platform youtube
    python cr_publish_queue.py status
    python cr_publish_queue.py recover
"""

import argparse
import json
import sqlite3
import sys
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "execution"))
from config import get  # noqa: E402

PLATFORMS = ("instagram", "youtube")
MAX_ATTEMPTS = 3

SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    clip_filename   TEXT NOT NULL,
    clip_path       TEXT NOT NULL,
    campaign        TEXT NOT NULL,
    niche           INTEGER NOT NULL,
    platform        TEXT NOT NULL CHECK (platform IN ('instagram','youtube')),
    account         TEXT NOT NULL,
    caption         TEXT NOT NULL,
    publish_after   TEXT NOT NULL,
    state           TEXT NOT NULL DEFAULT 'queued',
    attempts        INTEGER NOT NULL DEFAULT 0,
    last_error      TEXT NOT NULL DEFAULT '',
    external_id     TEXT NOT NULL DEFAULT '',
    live_link       TEXT NOT NULL DEFAULT '',
    created_at      TEXT NOT NULL,
    updated_at      TEXT NOT NULL,
    -- Campaign is part of the identity, NOT decoration. Every campaign numbers
    -- its clips 1.mp4, 2.mp4, ... so the real tracker has one `1.mp4` on
    -- youtube for each of 7 campaigns — seven unrelated videos. Keying on
    -- (clip_filename, platform) alone would collapse them into one job and
    -- silently drop six campaigns' worth of posts. See the note on check_clip
    -- in cr_tracker.py, which has this bug today.
    UNIQUE (campaign, clip_filename, platform)
);
CREATE INDEX IF NOT EXISTS jobs_due ON jobs (state, platform, publish_after);
"""


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def db_path() -> Path:
    root = Path(get("CR_OUTPUT_DIR", "~/Downloads/Content Rewards")).expanduser()
    return root / "publish_queue.db"


@contextmanager
def connect(path: Path | None = None):
    path = path or db_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, isolation_level=None, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    try:
        yield conn
    finally:
        conn.close()


def init(path: Path | None = None) -> Path:
    path = path or db_path()
    with connect(path) as conn:
        conn.executescript(SCHEMA)
    return path


REQUIRED = ("clip_filename", "clip_path", "campaign", "niche", "platform",
            "account", "caption", "publish_after")


def enqueue(job: dict, path: Path | None = None) -> dict:
    """Record the intent to publish. Refuses a duplicate (clip, platform).

    Called once per clip per platform, after the human approval gate and before
    anything irreversible. A second call for the same pair is not an error worth
    crashing a 200-job batch over — it is reported as a skip.
    """
    missing = [k for k in REQUIRED if not str(job.get(k, "")).strip()]
    if missing:
        raise ValueError(f"job is missing required fields: {', '.join(missing)}")
    if job["platform"] not in PLATFORMS:
        raise ValueError(f"platform must be one of {PLATFORMS}, got {job['platform']!r}")

    # A caption that is empty after stripping would publish a bare post. The
    # tracker's caption rules run upstream; this is only the last gate.
    if not str(job["caption"]).strip():
        raise ValueError("caption is empty — publishing a bare post is never intended")

    init(path)
    with connect(path) as conn:
        try:
            cursor = conn.execute(
                """INSERT INTO jobs (clip_filename, clip_path, campaign, niche, platform,
                                     account, caption, publish_after, created_at, updated_at)
                   VALUES (:clip_filename, :clip_path, :campaign, :niche, :platform,
                           :account, :caption, :publish_after, :ts, :ts)""",
                {**{k: job[k] for k in REQUIRED}, "ts": now()},
            )
        except sqlite3.IntegrityError:
            existing = conn.execute(
                "SELECT id, state, live_link FROM jobs "
                "WHERE campaign=? AND clip_filename=? AND platform=?",
                (job["campaign"], job["clip_filename"], job["platform"]),
            ).fetchone()
            return {"enqueued": False,
                    "reason": "already queued for this campaign and platform",
                    "id": existing["id"], "state": existing["state"]}
        return {"enqueued": True, "id": cursor.lastrowid}


def claim(platform: str, limit: int = 1, path: Path | None = None) -> list[dict]:
    """Atomically take due jobs for one platform: queued -> in_flight.

    The UPDATE ... RETURNING is one statement, so two runners cannot claim the
    same row. Nothing before its publish_after is handed out.
    """
    with connect(path) as conn:
        rows = conn.execute(
            """UPDATE jobs SET state='in_flight', attempts=attempts+1, updated_at=?
               WHERE id IN (
                   SELECT id FROM jobs
                   WHERE state='queued' AND platform=? AND publish_after<=?
                   ORDER BY publish_after, id LIMIT ?
               )
               RETURNING *""",
            (now(), platform, now(), limit),
        ).fetchall()
        return [dict(r) for r in rows]


def schedule(job_id: int, external_id: str, path: Path | None = None) -> dict:
    """The platform accepted it and will publish later (YouTube publishAt)."""
    return _transition(job_id, "scheduled", path, external_id=external_id)


def mark_live(job_id: int, live_link: str, external_id: str = "", path: Path | None = None) -> dict:
    """It is publicly visible at live_link. The only state that feeds submission."""
    if not live_link.strip():
        raise ValueError("mark_live needs the real permalink — that URL is what gets submitted")
    return _transition(job_id, "live", path, live_link=live_link, external_id=external_id)


def fail(job_id: int, error: str, path: Path | None = None) -> dict:
    """Record a failed attempt. Returns to queued until attempts run out."""
    with connect(path) as conn:
        row = conn.execute("SELECT attempts FROM jobs WHERE id=?", (job_id,)).fetchone()
        if row is None:
            raise KeyError(f"no job {job_id}")
        state = "queued" if row["attempts"] < MAX_ATTEMPTS else "abandoned"
        conn.execute(
            "UPDATE jobs SET state=?, last_error=?, updated_at=? WHERE id=?",
            (state, error[:500], now(), job_id),
        )
        return dict(conn.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone())


def _transition(job_id: int, state: str, path: Path | None, **fields) -> dict:
    sets = ", ".join(f"{k}=?" for k, v in fields.items() if v)
    values = [v for v in fields.values() if v]
    with connect(path) as conn:
        conn.execute(
            f"UPDATE jobs SET state=?{', ' + sets if sets else ''}, last_error='', updated_at=? "
            f"WHERE id=?",
            [state, *values, now(), job_id],
        )
        row = conn.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
        if row is None:
            raise KeyError(f"no job {job_id}")
        return dict(row)


def recover(path: Path | None = None) -> list[dict]:
    """Jobs left in_flight by a crash. Never auto-retried — we cannot tell from
    here whether the platform already acted, and guessing wrong double-posts.
    Reconcile each against the platform by external_id or by listing recent
    uploads on that account, then mark_live or fail it explicitly.
    """
    with connect(path) as conn:
        rows = conn.execute(
            "SELECT * FROM jobs WHERE state='in_flight' ORDER BY updated_at"
        ).fetchall()
        return [dict(r) for r in rows]


def status(path: Path | None = None) -> dict:
    with connect(path) as conn:
        by_state = {r["state"]: r["n"] for r in conn.execute(
            "SELECT state, COUNT(*) n FROM jobs GROUP BY state")}
        by_platform = {r["platform"]: r["n"] for r in conn.execute(
            "SELECT platform, COUNT(*) n FROM jobs WHERE state='live' GROUP BY platform")}
        return {
            "database": str(path or db_path()),
            "by_state": by_state,
            "live_by_platform": by_platform,
            "total": sum(by_state.values()),
            "needs_human": len(recover(path)),
        }


def due(platform: str = "", path: Path | None = None) -> list[dict]:
    """Read-only preview of what claim() would hand out. Safe to call anytime."""
    with connect(path) as conn:
        sql = "SELECT * FROM jobs WHERE state='queued' AND publish_after<=?"
        args = [now()]
        if platform:
            sql += " AND platform=?"
            args.append(platform)
        return [dict(r) for r in conn.execute(sql + " ORDER BY publish_after, id", args)]


def _emit(result) -> None:
    print(json.dumps(result, indent=2, default=str))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("init")
    p = sub.add_parser("enqueue"); p.add_argument("json_file")
    p = sub.add_parser("due"); p.add_argument("--platform", default="")
    sub.add_parser("status")
    sub.add_parser("recover")

    args = parser.parse_args()
    try:
        if args.cmd == "init":
            print(f"queue at {init()}")
        elif args.cmd == "enqueue":
            payload = json.loads(Path(args.json_file).read_text())
            jobs = payload if isinstance(payload, list) else [payload]
            _emit([enqueue(j) for j in jobs])
        elif args.cmd == "due":
            _emit(due(args.platform))
        elif args.cmd == "status":
            _emit(status())
        elif args.cmd == "recover":
            found = recover()
            _emit(found)
            if found:
                sys.exit(2)  # a run must not proceed past unresolved in_flight rows
    except (ValueError, KeyError) as error:
        sys.exit(f"{type(error).__name__}: {error}")
