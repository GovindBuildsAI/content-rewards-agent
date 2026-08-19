"""Publish a Reel via the Instagram Content Publishing API. No browser, no crop
dialog, no identity checkpoint.

Replaces the Instagram half of SKILL.md Step 9. It also deletes a whole class of
bug: the API takes the file as rendered, so the "open the aspect-ratio control and
choose Original" step — the one that silently chops a 9:16 clip when forgotten —
stops existing.

Three facts that decide the design:

  1. Limit is 100 API-published posts per rolling 24h PER ACCOUNT (Meta's own
     docs; the 25/50 figures on blogs are stale). The pipeline posts 10 per
     account per day, so this is 10% of the ceiling. Not a constraint.
  2. Because the accounts are owned by the user, Standard Access is enough —
     no Meta App Review, no 2-6 week wait. That only applies to apps serving
     accounts they do not own.
  3. Meta FETCHES the video from a public URL. It does not accept an upload from
     disk. That is the one piece of new infrastructure this needs: a temporary
     public host (see host_clip()).

There is no scheduled publishing in this API. The 1-2 AM IST window is honoured
by the queue holding the job until then, not by Instagram.

CLI:
    python cr_instagram.py preflight
    python cr_instagram.py publish --niche 4 --video-url https://... --caption-file c.txt
    python cr_instagram.py limit --niche 4
"""

import argparse
import json
import sys
import time
from pathlib import Path

import requests

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "execution"))
from config import get  # noqa: E402

GRAPH = "https://graph.instagram.com"
API_VERSION = get("IG_API_VERSION", "v21.0")

CAPTION_MAX = 2200
HASHTAG_MAX = 30
# Meta recommends polling once a minute; a 30s clip finishes well inside this.
CONTAINER_POLL_SECONDS = 20
CONTAINER_TIMEOUT_SECONDS = 300


def account(niche: int) -> dict:
    """Per-account credentials from the environment.

        IG_USER_ID_4=17841400000000000
        IG_ACCESS_TOKEN_4=IGQVJ...      (long-lived, 60 days — refresh before expiry)
    """
    user_id, token = get(f"IG_USER_ID_{niche}"), get(f"IG_ACCESS_TOKEN_{niche}")
    missing = [n for n, v in [(f"IG_USER_ID_{niche}", user_id),
                              (f"IG_ACCESS_TOKEN_{niche}", token)] if not v]
    if missing:
        raise RuntimeError(
            f"niche {niche} cannot publish — missing {', '.join(missing)}. The account "
            f"must also be a Business or Creator account; personal accounts have no "
            f"Content Publishing API at all."
        )
    return {"user_id": user_id, "token": token}


def _call(method: str, path: str, token: str, **params) -> dict:
    response = requests.request(
        method, f"{GRAPH}/{API_VERSION}/{path}",
        params={"access_token": token, **params}, timeout=60,
    )
    body = response.json() if response.content else {}
    if response.status_code >= 400:
        error = body.get("error", {})
        raise RuntimeError(
            f"IG {method} {path} -> {response.status_code}: "
            f"{error.get('message', response.text[:300])} "
            f"(code {error.get('code')}, subcode {error.get('error_subcode')})"
        )
    return body


def validate_caption(caption: str) -> dict:
    """Refuse a caption the API would truncate or reject."""
    problems = []
    if not caption.strip():
        problems.append("caption is empty")
    if len(caption) > CAPTION_MAX:
        problems.append(f"caption is {len(caption)} chars, max {CAPTION_MAX}")
    hashtags = [w for w in caption.split() if w.startswith("#")]
    if len(hashtags) > HASHTAG_MAX:
        problems.append(f"{len(hashtags)} hashtags, max {HASHTAG_MAX}")
    if problems:
        raise ValueError("Refusing to publish:\n  - " + "\n  - ".join(problems))
    return {"ok": True, "length": len(caption), "hashtags": len(hashtags)}


def publish(niche: int, video_url: str, caption: str, share_to_feed: bool = True,
            cover_url: str = "") -> dict:
    """Container -> poll -> publish. Returns the permalink submission needs.

    The container step is where a bad video URL, an unreachable host, or a codec
    Instagram will not take shows up — before anything is public. Only
    media_publish is irreversible, and it is one call at the very end.
    """
    validate_caption(caption)
    credentials = account(niche)
    token, user_id = credentials["token"], credentials["user_id"]

    container = _call("POST", f"{user_id}/media", token,
                      media_type="REELS", video_url=video_url, caption=caption,
                      share_to_feed=str(share_to_feed).lower(),
                      **({"cover_url": cover_url} if cover_url else {}))
    container_id = container["id"]

    deadline = time.time() + CONTAINER_TIMEOUT_SECONDS
    while time.time() < deadline:
        snapshot = _call("GET", container_id, token, fields="status_code,status")
        code = snapshot.get("status_code")
        if code == "FINISHED":
            break
        if code == "ERROR":
            raise RuntimeError(
                f"Instagram could not process the video: {snapshot.get('status')}. "
                f"Check the URL is publicly reachable and the file is H.264/AAC MP4."
            )
        time.sleep(CONTAINER_POLL_SECONDS)
    else:
        raise TimeoutError(
            f"container {container_id} was not FINISHED within "
            f"{CONTAINER_TIMEOUT_SECONDS}s — do NOT retry blindly, check its status first"
        )

    published = _call("POST", f"{user_id}/media_publish", token, creation_id=container_id)
    media_id = published["id"]
    permalink = _call("GET", media_id, token, fields="permalink").get("permalink", "")
    return {"media_id": media_id, "container_id": container_id, "permalink": permalink}


def limit(niche: int) -> dict:
    """How many of the 100/24h this account has spent. Cheap; call before a batch."""
    credentials = account(niche)
    body = _call("GET", f"{credentials['user_id']}/content_publishing_limit",
                 credentials["token"], fields="config,quota_usage")
    data = (body.get("data") or [{}])[0]
    used = data.get("quota_usage", 0)
    cap = (data.get("config") or {}).get("quota_total", 100)
    return {"niche": niche, "used": used, "cap": cap, "remaining": cap - used}


def host_clip(clip: Path) -> str:
    """The one piece of infrastructure this design adds.

    Instagram fetches the video from a public URL; it will not take an upload
    from disk. So each clip needs a short-lived public URL before publishing and
    ideally nothing after.

    Deliberately not implemented here — it is a bucket decision, not a code one.
    Whatever backs it must: serve a stable https URL Meta can GET unauthenticated,
    hold the file for the few minutes between container creation and publish, and
    expire afterwards so 100 clips/day do not accumulate publicly. Cloudflare R2
    with a short-TTL object, or an S3 bucket with a lifecycle rule, both fit.
    """
    raise NotImplementedError(
        "Pick a host before running the Instagram half — see this docstring. "
        f"Would need to serve: {clip}"
    )


def preflight(niche: int | None = None) -> dict:
    """What is missing, without an API call."""
    niches = [niche] if niche else list(range(1, 11))
    ready, blocked = [], {}
    for number in niches:
        try:
            account(number)
            ready.append(number)
        except RuntimeError as error:
            blocked[number] = str(error)
    return {
        "api_version": API_VERSION,
        "accounts_ready": ready,
        "accounts_blocked": blocked,
        "media_host_configured": False,
        "notes": [
            "Each account must be Business or Creator, not personal.",
            "Standard Access is sufficient — the accounts are the user's own, "
            "so no Meta App Review is required.",
            "Long-lived tokens expire after 60 days; refresh on a schedule or a "
            "niche silently stops publishing.",
            "100 published posts per rolling 24h per account; the pipeline uses 10.",
        ],
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("preflight"); p.add_argument("--niche", type=int)
    p = sub.add_parser("publish")
    p.add_argument("--niche", type=int, required=True)
    p.add_argument("--video-url", required=True)
    p.add_argument("--caption-file", required=True)
    p.add_argument("--no-feed", action="store_true")
    p = sub.add_parser("limit"); p.add_argument("--niche", type=int, required=True)

    args = parser.parse_args()
    try:
        if args.cmd == "preflight":
            print(json.dumps(preflight(args.niche), indent=2))
        elif args.cmd == "publish":
            print(json.dumps(publish(
                args.niche, args.video_url,
                Path(args.caption_file).read_text().strip(), not args.no_feed,
            ), indent=2))
        elif args.cmd == "limit":
            print(json.dumps(limit(args.niche), indent=2))
    except (RuntimeError, ValueError, TimeoutError) as error:
        sys.exit(f"{type(error).__name__}: {error}")
