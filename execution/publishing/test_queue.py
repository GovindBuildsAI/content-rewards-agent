"""Prove the queue's safety properties without touching a real account.

Each test corresponds to a failure the browser pipeline has actually had, or
would have if it ran unattended.
"""

import sqlite3
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import cr_publish_queue as q

FAILURES: list[str] = []


def check(condition: bool, label: str) -> None:
    print(f"{'ok  ' if condition else 'FAIL'}  {label}")
    if not condition:
        FAILURES.append(label)


def job(clip="1.mp4", platform="youtube", offset_minutes=-1, **kw):
    when = datetime.now(timezone.utc) + timedelta(minutes=offset_minutes)
    return {
        "clip_filename": clip, "clip_path": f"/clips/{clip}", "campaign": "Coco Jones",
        "niche": 10, "platform": platform, "account": "niche10",
        "caption": f"a caption for {clip} on {platform}",
        "publish_after": when.isoformat(timespec="seconds"), **kw,
    }


def main() -> int:
    print(f"sqlite {sqlite3.sqlite_version}\n")
    with tempfile.TemporaryDirectory() as tmp:
        db = Path(tmp) / "publish_queue.db"
        q.init(db)

        # --- The rule that makes unattended posting safe -----------------------
        first = q.enqueue(job(), db)
        again = q.enqueue(job(), db)
        check(first["enqueued"] and not again["enqueued"],
              "same clip cannot be queued twice for one platform (tracker Rule 2, enforced)")
        check(again.get("id") == first["id"],
              "the duplicate reports the existing job rather than raising")

        both = q.enqueue(job(platform="instagram"), db)
        check(both["enqueued"], "the same clip CAN go to the other platform")

        # --- Found by running against the real tracker, not by imagining it ----
        # Every campaign numbers its clips 1.mp4, 2.mp4, ... The live tracker has
        # `1.mp4` on youtube for 7 different campaigns. Keying on filename alone
        # would drop six of them without a word.
        # Parked outside the due window so it does not perturb the claim/due
        # assertions below — the point here is identity, not scheduling.
        other = q.enqueue(job(campaign="Ouinex Podcast Clipping", offset_minutes=+240), db)
        check(other["enqueued"],
              "the SAME filename in a DIFFERENT campaign is a different video, and enqueues")
        check(other["id"] != first["id"],
              "it gets its own job, not a silent merge into the first campaign's")
        repeat = q.enqueue(job(campaign="Ouinex Podcast Clipping", offset_minutes=+240), db)
        check(not repeat["enqueued"],
              "but a true repeat within one campaign is still refused")

        # --- Nothing publishes before its window -------------------------------
        q.enqueue(job(clip="2.mp4", offset_minutes=+120), db)
        due_now = q.due("youtube", db)
        check([d["clip_filename"] for d in due_now] == ["1.mp4"],
              "a job scheduled 2h out is not due (the 1-2 AM IST window holds)")

        # --- Two runners cannot claim the same row -----------------------------
        claimed_a = q.claim("youtube", limit=5, path=db)
        claimed_b = q.claim("youtube", limit=5, path=db)
        check(len(claimed_a) == 1 and claimed_b == [],
              "a concurrent second runner claims nothing — no double upload")
        check(claimed_a[0]["attempts"] == 1, "claiming counts an attempt up front")

        # --- Retry, then give up rather than hammer ----------------------------
        job_id = claimed_a[0]["id"]
        state = q.fail(job_id, "HTTP 503 from googleapis", db)
        check(state["state"] == "queued", "a failed attempt returns the job to the queue")
        check("503" in state["last_error"], "the error is kept for the run report")

        for _ in range(q.MAX_ATTEMPTS):
            got = q.claim("youtube", 1, db)
            if got:
                state = q.fail(got[0]["id"], "still failing", db)
        check(state["state"] == "abandoned",
              f"after {q.MAX_ATTEMPTS} attempts the job is abandoned, not retried forever")
        check(q.claim("youtube", 5, db) == [], "an abandoned job is never handed out again")

        # --- The crash case ----------------------------------------------------
        ig = q.claim("instagram", 1, db)
        check(len(ig) == 1, "instagram job claims independently of youtube's failures")
        stranded = q.recover(db)
        check([s["id"] for s in stranded] == [ig[0]["id"]],
              "a job left in_flight by a crash is surfaced, not silently retried")

        # --- Going live --------------------------------------------------------
        live = q.mark_live(ig[0]["id"], "https://www.instagram.com/reel/ABC123/", path=db)
        check(live["state"] == "live" and live["live_link"].endswith("/ABC123/"),
              "mark_live records the permalink that submission will need")
        check(q.recover(db) == [], "resolving it clears the needs-human list")

        try:
            q.mark_live(live["id"], "   ", path=db)
            check(False, "mark_live must reject an empty permalink")
        except ValueError:
            check(True, "mark_live refuses an empty permalink (submission would be junk)")

        # --- Input the pipeline should never send ------------------------------
        for bad, label in [
            ({**job(clip="3.mp4"), "caption": "  "}, "empty caption"),
            ({**job(clip="4.mp4"), "platform": "tiktok"}, "unsupported platform"),
            ({k: v for k, v in job(clip="5.mp4").items() if k != "account"}, "missing account"),
        ]:
            try:
                q.enqueue(bad, db)
                check(False, f"{label} should be refused")
            except ValueError:
                check(True, f"{label} is refused at enqueue, before any API call")

        print()
        print(f"status: {q.status(db)['by_state']}")

    print()
    if FAILURES:
        print(f"{len(FAILURES)} failing: " + "; ".join(FAILURES))
        return 1
    print("all queue safety properties hold")
    return 0


if __name__ == "__main__":
    sys.exit(main())
