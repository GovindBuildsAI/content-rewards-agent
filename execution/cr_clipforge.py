"""Drive ClipForge, with the render settings that keep getting missed enforced.

ClipForge is a local FastAPI app (clipping-tool-main/, served on 127.0.0.1). The
UI makes it easy to leave a setting at its default; this wraps the same API and
refuses to submit a job whose settings would reproduce a known rejection:

  * caption_style must be a `trending: True` preset, chosen explicitly. Shipping
    bold_white (the default) got a whole batch rejected on 2026-07-25, so an
    unset or non-trending style is an error here, not a warning.
  * aspect_ratio must be 9:16 — everything posts to Reels and Shorts.
  * clip_length defaults to 30s.
  * num_clips is computed from the source duration (minutes / 1.5), not guessed.
  * center-anchored presets are flagged, because on letterboxed footage they land
    on the subject (2026-07-24). Confirm against a frame or pick a bottom preset.

CLI:
    python execution/cr_clipforge.py health
    python execution/cr_clipforge.py styles
    python execution/cr_clipforge.py plan --duration 1200
    python execution/cr_clipforge.py fetch "https://youtube.com/watch?v=..."
    python execution/cr_clipforge.py generate --download-id X --style hormozi_green --duration 1200
"""

import argparse
import json
import subprocess
import sys
import time
from pathlib import Path

import requests

from config import get
from cr_niches import clipping_root

TIMEOUT = 30
# Presets whose captions sit dead-centre. Fine on a tight face-tracked crop
# (captions.py anchors those below the chin), wrong on letterboxed footage.
CENTER_RISK_NOTE = (
    "center-anchored preset: verify against a real frame that it does not sit on "
    "the subject, or pick a bottom preset (raj_clean, serif_elegant, bebas_clean, "
    "oswald_news, green_word, boxed_tiktok, comic_bangers, marker_note, word_reveal)"
)


def base_url() -> str:
    return get("CLIPFORGE_URL", "http://127.0.0.1:8000").rstrip("/")


def _get(path: str) -> dict | list:
    response = requests.get(f"{base_url()}{path}", timeout=TIMEOUT)
    response.raise_for_status()
    return response.json()


def _post(path: str, payload: dict) -> dict:
    response = requests.post(f"{base_url()}{path}", json=payload, timeout=TIMEOUT)
    if response.status_code >= 400:
        raise RuntimeError(f"POST {path} -> {response.status_code}: {response.text[:400]}")
    return response.json()


def health() -> dict:
    try:
        return {"ok": True, "url": base_url(), **_get("/health")}
    except requests.RequestException as error:
        raise RuntimeError(
            f"ClipForge is not answering at {base_url()} ({error.__class__.__name__}). "
            f"Start it first: cd {clipping_root() / 'clipping-tool-main'} && "
            f"source .venv/bin/activate && python -m uvicorn app.main:app"
        ) from None


def styles() -> list[dict]:
    return _get("/api/caption-styles")


def trending_styles() -> list[dict]:
    return [s for s in styles() if s.get("trending")]


def validate_style(style_id: str) -> dict:
    """Reject a style that is unset, unknown, or not a trending preset."""
    if not style_id:
        raise ValueError(
            "caption_style must be passed explicitly. Never let it be chosen by "
            "omission — the default (bold_white) is what got a batch rejected. "
            f"Trending options: {', '.join(s['id'] for s in trending_styles())}"
        )
    all_styles = {s["id"]: s for s in styles()}
    if style_id not in all_styles:
        raise ValueError(
            f"Unknown caption style {style_id!r}. Known: {', '.join(sorted(all_styles))}"
        )
    chosen = all_styles[style_id]
    if not chosen.get("trending"):
        raise ValueError(
            f"{style_id!r} is not a trending preset — subtitles are never in a default "
            f"style (SKILL.md Step 4, hard rule). Pick one of: "
            f"{', '.join(s['id'] for s in trending_styles())}"
        )
    return chosen


def plan_clip_count(duration_seconds: float) -> int:
    """num_clips = video minutes / 1.5, rounded, clamped to the API's 1..100."""
    count = round((duration_seconds / 60.0) / 1.5)
    return max(1, min(100, int(count)))


def probe_duration(path: str | Path) -> float:
    """Read a media file's duration with ClipForge's bundled ffprobe."""
    bundled = clipping_root() / "clipping-tool-main" / ".bin" / "ffprobe"
    binary = str(bundled) if bundled.exists() else "ffprobe"
    result = subprocess.run(
        [binary, "-v", "error", "-show_entries", "format=duration",
         "-of", "default=noprint_wrappers=1:nokey=1", str(path)],
        capture_output=True, text=True,
    )
    if result.returncode != 0:
        raise RuntimeError(f"ffprobe failed on {path}: {result.stderr.strip()[:300]}")
    return float(result.stdout.strip())


def fetch(video_url: str, poll_seconds: float = 3.0, timeout_seconds: float = 1800) -> dict:
    """Prefetch a source URL and block until it has a download_id."""
    started = _post("/api/prefetch", {"video_url": video_url})
    prefetch_id = started.get("prefetch_id")
    deadline = time.time() + timeout_seconds

    while time.time() < deadline:
        snapshot = _get(f"/api/prefetch/{prefetch_id}")
        status = str(snapshot.get("status", "")).lower()
        if snapshot.get("error"):
            raise RuntimeError(f"prefetch failed: {snapshot['error']}")
        if snapshot.get("download_id") and status in ("done", "ready", "complete", "finished"):
            return {"download_id": snapshot["download_id"], **snapshot}
        time.sleep(poll_seconds)
    raise TimeoutError(f"prefetch {prefetch_id} did not finish in {timeout_seconds}s")


def generate(
    *,
    caption_style: str,
    download_id: str = "",
    upload_id: str = "",
    video_url: str = "",
    duration_seconds: float | None = None,
    num_clips: int | None = None,
    clip_length: float = 30.0,
    fit_mode: str = "crop",
    language: str | None = None,
    extra: dict | None = None,
    wait: bool = True,
    poll_seconds: float = 5.0,
    timeout_seconds: float = 7200,
) -> dict:
    """Submit a validated generate job. Returns the finished job snapshot."""
    chosen = validate_style(caption_style)

    if not (download_id or upload_id or video_url):
        raise ValueError("Need one of download_id, upload_id, or video_url.")
    if num_clips is None:
        if duration_seconds is None:
            raise ValueError("Pass duration_seconds so num_clips can be computed, "
                             "or pass num_clips explicitly.")
        num_clips = plan_clip_count(duration_seconds)

    payload = {
        "aspect_ratio": "9:16",          # every clip is a Reel and a Short
        "fit_mode": fit_mode,
        "num_clips": num_clips,
        "clip_length": clip_length,
        "caption_style": caption_style,
        **({"download_id": download_id} if download_id else {}),
        **({"upload_id": upload_id} if upload_id else {}),
        **({"video_url": video_url} if video_url else {}),
        **({"language": language} if language else {}),
        **(extra or {}),
    }

    warnings = []
    if chosen.get("position") == "center":
        warnings.append(f"{caption_style}: {CENTER_RISK_NOTE}")

    job_id = _post("/api/generate", payload)["job_id"]
    if not wait:
        return {"job_id": job_id, "payload": payload, "warnings": warnings}

    deadline = time.time() + timeout_seconds
    last_stage = ""
    while time.time() < deadline:
        snapshot = _get(f"/api/result/{job_id}")
        status = str(snapshot.get("status", "")).lower()
        stage = f"{snapshot.get('stage')} {snapshot.get('progress')}"
        if stage != last_stage:
            print(f"  [{job_id[:8]}] {snapshot.get('stage')} "
                  f"{float(snapshot.get('progress') or 0) * 100:.0f}% "
                  f"{snapshot.get('message') or ''}", file=sys.stderr)
            last_stage = stage
        if snapshot.get("error") or status in ("error", "failed"):
            raise RuntimeError(f"job {job_id} failed: {snapshot.get('error')}")
        if status in ("done", "complete", "completed", "finished"):
            return {"job_id": job_id, "payload": payload, "warnings": warnings, **snapshot}
        time.sleep(poll_seconds)
    raise TimeoutError(f"job {job_id} did not finish in {timeout_seconds}s")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="cmd", required=True)

    sub.add_parser("health")
    p = sub.add_parser("styles"); p.add_argument("--trending-only", action="store_true")
    p = sub.add_parser("plan")
    p.add_argument("--duration", type=float); p.add_argument("--file")
    p = sub.add_parser("fetch"); p.add_argument("url")
    p = sub.add_parser("generate")
    p.add_argument("--style", required=True)
    p.add_argument("--download-id", default=""); p.add_argument("--upload-id", default="")
    p.add_argument("--video-url", default="")
    p.add_argument("--duration", type=float); p.add_argument("--num-clips", type=int)
    p.add_argument("--clip-length", type=float, default=30.0)
    p.add_argument("--fit", default="crop", choices=["crop", "square", "split", "retention"])
    p.add_argument("--language", default=None)
    p.add_argument("--no-wait", action="store_true")

    args = parser.parse_args()
    try:
        if args.cmd == "health":
            print(json.dumps(health(), indent=2))
        elif args.cmd == "styles":
            print(json.dumps(trending_styles() if args.trending_only else styles(), indent=2))
        elif args.cmd == "plan":
            duration = args.duration if args.duration else probe_duration(args.file)
            print(json.dumps({
                "duration_seconds": round(duration, 1),
                "duration_minutes": round(duration / 60, 1),
                "num_clips": plan_clip_count(duration),
                "clip_length": 30,
            }, indent=2))
        elif args.cmd == "fetch":
            print(json.dumps(fetch(args.url), indent=2))
        elif args.cmd == "generate":
            result = generate(
                caption_style=args.style, download_id=args.download_id,
                upload_id=args.upload_id, video_url=args.video_url,
                duration_seconds=args.duration, num_clips=args.num_clips,
                clip_length=args.clip_length, fit_mode=args.fit,
                language=args.language, wait=not args.no_wait,
            )
            for warning in result.get("warnings", []):
                print(f"WARNING  {warning}", file=sys.stderr)
            print(json.dumps(result, indent=2))
    except (RuntimeError, ValueError, TimeoutError) as error:
        sys.exit(f"{type(error).__name__}: {error}")
