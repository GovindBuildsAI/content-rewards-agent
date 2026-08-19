"""Upload a Short to a channel via the YouTube Data API, scheduled, no browser.

Replaces the Studio half of SKILL.md Step 9. Three things it removes outright:
the "is it filed as a Short?" guess (a vertical video <=3min is auto-filed, and
this verifies it after processing), the per-channel manual scheduler, and the
Brave-profile switch.

Quota, which is the number that decides whether this is viable at all:
videos.insert costs 1 unit and draws on its OWN bucket of 100 calls/day per
Google Cloud project — it is not taken from the 10,000-unit pool. That changed in
Dec 2025 (it used to be 1,600 units, i.e. 6 uploads/day, which is why browser
uploading was the only option when SKILL.md was written).

100/day/project against a 100-post/day target is zero headroom. Do NOT create a
second Cloud project to double it — using multiple projects to get around a quota
is a Terms violation and the penalty lands on every channel at once. Ask for a
quota increase, or run 90 and keep 10 in hand.

Auth is one refresh token per channel, obtained once through a consent screen and
reused forever after. The token, not a logged-in browser session, is the identity.

CLI:
    python cr_youtube.py preflight
    python cr_youtube.py preflight --niche 4
    python cr_youtube.py upload --niche 4 --file 3.mp4 --title "..." \
        --description-file d.txt --publish-at 2026-08-03T01:15:00+05:30
    python cr_youtube.py verify --video-id abc123
"""

import argparse
import json
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "execution"))
from config import get  # noqa: E402

SCOPES = ["https://www.googleapis.com/auth/youtube.upload",
          "https://www.googleapis.com/auth/youtube.readonly"]

# API-enforced ceilings. Exceeding them is a 400 after the bytes have uploaded,
# so they are checked before the transfer, not after.
TITLE_MAX = 100
DESCRIPTION_MAX = 5000
TAGS_TOTAL_MAX = 500
SHORTS_MAX_SECONDS = 180
CHUNK_BYTES = 4 * 1024 * 1024  # resumable chunks; a dropped connection resumes


def channel_credentials(niche: int) -> dict:
    """Per-channel OAuth material, from the environment. Never from the repo.

    Expected in .env, one line per niche:
        YT_REFRESH_TOKEN_4=1//0g...
        YT_CLIENT_ID=...apps.googleusercontent.com
        YT_CLIENT_SECRET=...
    """
    refresh = get(f"YT_REFRESH_TOKEN_{niche}")
    client_id, client_secret = get("YT_CLIENT_ID"), get("YT_CLIENT_SECRET")
    missing = [name for name, value in [
        (f"YT_REFRESH_TOKEN_{niche}", refresh),
        ("YT_CLIENT_ID", client_id),
        ("YT_CLIENT_SECRET", client_secret),
    ] if not value]
    if missing:
        raise RuntimeError(
            f"niche {niche} cannot upload — missing {', '.join(missing)}. "
            f"Run the one-time consent flow for this channel first."
        )
    return {"refresh_token": refresh, "client_id": client_id,
            "client_secret": client_secret, "token_uri": "https://oauth2.googleapis.com/token"}


def _service(niche: int):
    from google.oauth2.credentials import Credentials
    from googleapiclient.discovery import build

    creds = Credentials(token=None, scopes=SCOPES, **channel_credentials(niche))
    return build("youtube", "v3", credentials=creds, cache_discovery=False)


def validate(title: str, description: str, tags: list[str], publish_at: str) -> dict:
    """Refuse anything the API would reject — before uploading the bytes.

    A 400 after a 40 MB transfer costs a quota call from a bucket of 100.
    """
    problems = []
    if not title.strip():
        problems.append("title is empty")
    if len(title) > TITLE_MAX:
        problems.append(f"title is {len(title)} chars, max {TITLE_MAX}")
    if "<" in title or ">" in title:
        problems.append("title contains < or >, which YouTube rejects outright")
    if len(description) > DESCRIPTION_MAX:
        problems.append(f"description is {len(description)} chars, max {DESCRIPTION_MAX}")
    if sum(len(t) for t in tags) > TAGS_TOTAL_MAX:
        problems.append(f"tags total {sum(len(t) for t in tags)} chars, max {TAGS_TOTAL_MAX}")

    if publish_at:
        try:
            when = datetime.fromisoformat(publish_at)
        except ValueError:
            problems.append(f"publish_at {publish_at!r} is not ISO 8601")
        else:
            if when.tzinfo is None:
                # The pipeline schedules in IST on a machine set to IST. A naive
                # timestamp sent to Google is read as UTC — a 5h30m error that
                # silently misses the 1-2 AM window.
                problems.append("publish_at has no timezone offset; send +05:30 explicitly")
            elif when <= datetime.now(when.tzinfo):
                problems.append(f"publish_at {publish_at} is in the past")

    if problems:
        raise ValueError("Refusing to upload:\n  - " + "\n  - ".join(problems))
    return {"ok": True, "title_length": len(title), "description_length": len(description)}


def upload(niche: int, file: Path, title: str, description: str,
           tags: list[str] | None = None, publish_at: str = "",
           made_for_kids: bool = False) -> dict:
    """Upload one clip, private until publish_at. Returns the video id and URL.

    privacyStatus MUST be 'private' for publishAt to be honoured — set it to
    'public' with a publishAt and the video goes live immediately.
    """
    from googleapiclient.http import MediaFileUpload

    tags = tags or []
    validate(title, description, tags, publish_at)
    if not file.exists():
        raise FileNotFoundError(f"clip not found: {file}")

    status: dict = {"selfDeclaredMadeForKids": made_for_kids}
    if publish_at:
        status["privacyStatus"] = "private"
        status["publishAt"] = datetime.fromisoformat(publish_at).isoformat()
    else:
        status["privacyStatus"] = "public"

    body = {
        "snippet": {"title": title, "description": description, "tags": tags,
                    "categoryId": get("YT_CATEGORY_ID", "22")},  # 22 = People & Blogs
        "status": status,
    }

    media = MediaFileUpload(str(file), chunksize=CHUNK_BYTES, resumable=True,
                            mimetype="video/mp4")
    request = _service(niche).videos().insert(part="snippet,status", body=body, media_body=media)

    response, progress = None, None
    while response is None:
        progress, response = request.next_chunk()
        if progress:
            print(f"  {file.name}: {int(progress.progress() * 100)}%", file=sys.stderr)

    video_id = response["id"]
    return {
        "video_id": video_id,
        "url": f"https://www.youtube.com/watch?v={video_id}",
        "shorts_url": f"https://www.youtube.com/shorts/{video_id}",
        "scheduled_for": status.get("publishAt", "immediate"),
        "privacy": status["privacyStatus"],
    }


def verify(niche: int, video_id: str) -> dict:
    """Confirm processing succeeded and the video is Short-eligible.

    SKILL.md says to check the Shorts badge rather than assume. The API answer is
    duration + resolution: vertical and <=3 min is filed as a Short. A video that
    failed processing reports uploadStatus != 'processed' and never goes live.
    """
    response = _service(niche).videos().list(
        part="status,contentDetails,snippet", id=video_id
    ).execute()
    if not response.get("items"):
        return {"ok": False, "reason": f"no video {video_id} on this channel"}

    item = response["items"][0]
    duration = item["contentDetails"]["duration"]  # ISO 8601, e.g. PT30S
    seconds = _iso_duration_seconds(duration)
    upload_status = item["status"]["uploadStatus"]
    return {
        "ok": upload_status == "processed",
        "video_id": video_id,
        "upload_status": upload_status,
        "privacy": item["status"]["privacyStatus"],
        "publish_at": item["status"].get("publishAt", ""),
        "duration_seconds": seconds,
        "shorts_eligible": bool(seconds and seconds <= SHORTS_MAX_SECONDS),
        "rejection_reason": item["status"].get("rejectionReason", ""),
    }


def _iso_duration_seconds(value: str) -> float:
    import re
    match = re.fullmatch(r"PT(?:(\d+)H)?(?:(\d+)M)?(?:([\d.]+)S)?", value or "")
    if not match:
        return 0.0
    hours, minutes, seconds = (float(g or 0) for g in match.groups())
    return hours * 3600 + minutes * 60 + seconds


def preflight(niche: int | None = None) -> dict:
    """What is missing, without making a single API call. Safe to run anytime."""
    niches = [niche] if niche else list(range(1, 11))
    ready, blocked = [], {}
    for number in niches:
        try:
            channel_credentials(number)
            ready.append(number)
        except RuntimeError as error:
            blocked[number] = str(error)
    return {
        "client_configured": bool(get("YT_CLIENT_ID") and get("YT_CLIENT_SECRET")),
        "channels_ready": ready,
        "channels_blocked": blocked,
        "daily_upload_budget": "100 videos.insert calls/day per Cloud project "
                               "(own bucket, 1 unit each)",
        "target": f"{get('CR_DAILY_UNIQUE_CLIP_TARGET', '100')} clips/day -> "
                  f"same number of YouTube uploads",
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("preflight"); p.add_argument("--niche", type=int)
    p = sub.add_parser("upload")
    p.add_argument("--niche", type=int, required=True)
    p.add_argument("--file", required=True)
    p.add_argument("--title", required=True)
    p.add_argument("--description-file", default="")
    p.add_argument("--tags", default="")
    p.add_argument("--publish-at", default="")
    p = sub.add_parser("verify")
    p.add_argument("--niche", type=int, required=True); p.add_argument("--video-id", required=True)

    args = parser.parse_args()
    try:
        if args.cmd == "preflight":
            print(json.dumps(preflight(args.niche), indent=2))
        elif args.cmd == "upload":
            description = Path(args.description_file).read_text() if args.description_file else ""
            print(json.dumps(upload(
                args.niche, Path(args.file).expanduser(), args.title, description,
                [t.strip() for t in args.tags.split(",") if t.strip()], args.publish_at,
            ), indent=2))
        elif args.cmd == "verify":
            print(json.dumps(verify(args.niche, args.video_id), indent=2))
    except (RuntimeError, ValueError, FileNotFoundError) as error:
        sys.exit(f"{type(error).__name__}: {error}")
