"""Framing QA for rendered clips — the check that Step 8 requires before review.

Two failures this exists to catch, both of which reached the user before:

  1. A dead zone where no face is detected at all (real ones have been 0.25s
     long, which is why sampling runs at 4 fps — 1 fps steps right over them).
  2. A face that IS detected but sits jammed against the frame edge while the
     crop holds empty background. A detector-only pass calls that clip fine.
     Ten broken clips shipped that way on 2026-07-28, so the middle-60%-of-width
     test is not optional here.

It reports windows to LOOK AT, and writes a contact sheet for each one. It does
not pass or fail a clip on its own — SKILL.md is explicit that a legitimate wide
room shot flags and is fine. Read the sheet.

Runs under ClipForge's venv (mediapipe + cv2); re-executes itself there if the
current interpreter lacks them.

CLI:
    python execution/cr_qa.py clip.mp4
    python execution/cr_qa.py "~/Downloads/Content Rewards/Campaign"/*.mp4
    python execution/cr_qa.py clip.mp4 --fps 4 --json
"""

import argparse
import json
import os
import sys
from pathlib import Path

from config import get, tmp_path

# A detection must be this far inside the frame to count as "the crop is on the
# subject". Faces outside this band mean the crop drifted off them.
CENTER_BAND = 0.60
MIN_FACE_H_FRAC = 0.03   # matches app/facetrack.py — same junk-box filtering
MAX_FACE_H_FRAC = 0.40
CONTACT_SHEET_COLUMNS = 5


def _reexec_in_clipforge_venv() -> None:
    """mediapipe lives in the clipping project's venv, not this one."""
    if os.environ.get("CR_QA_REEXEC"):
        sys.exit(
            "cv2/mediapipe are unavailable even in ClipForge's venv. Install them "
            "there, or the framing QA cannot run — do not skip it and ship the batch."
        )
    root = Path(get("CLIPPING_ROOT", "~/Desktop/cliping")).expanduser()
    python = root / "clipping-tool-main" / ".venv" / "bin" / "python"
    if not python.exists():
        sys.exit(f"Need ClipForge's venv for face detection; not found at {python}")
    os.environ["CR_QA_REEXEC"] = "1"
    os.execv(str(python), [str(python), str(Path(__file__).resolve()), *sys.argv[1:]])


try:
    import cv2
except ImportError:
    _reexec_in_clipforge_venv()


def _detector():
    sys.path.insert(0, str(
        Path(get("CLIPPING_ROOT", "~/Desktop/cliping")).expanduser() / "clipping-tool-main"
    ))
    from app.facetrack import _detector as build  # reuse ClipForge's own model setup
    return build()


def scan(video: Path, fps: float = 4.0) -> dict:
    """Sample at `fps` and return the windows worth looking at."""
    capture = cv2.VideoCapture(str(video))
    if not capture.isOpened():
        raise RuntimeError(f"Cannot open {video}")

    source_fps = capture.get(cv2.CAP_PROP_FPS) or 30.0
    frame_count = int(capture.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
    width = int(capture.get(cv2.CAP_PROP_FRAME_WIDTH) or 0)
    height = int(capture.get(cv2.CAP_PROP_FRAME_HEIGHT) or 0)
    duration = frame_count / source_fps if source_fps else 0.0

    detector, mp = _detector()
    low, high = (1 - CENTER_BAND) / 2, 1 - (1 - CENTER_BAND) / 2

    samples = []
    step = 1.0 / fps
    timestamp = 0.0
    while timestamp < duration:
        capture.set(cv2.CAP_PROP_POS_MSEC, timestamp * 1000.0)
        ok, frame = capture.read()
        if not ok:
            break
        rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
        result = detector.detect(mp.Image(image_format=mp.ImageFormat.SRGB, data=rgb))

        centered = False
        best = None
        for detection in result.detections:
            box = detection.bounding_box
            if not (MIN_FACE_H_FRAC <= box.height / height <= MAX_FACE_H_FRAC):
                continue  # junk box, not a face
            cx = (box.origin_x + box.width / 2.0) / width
            if best is None or abs(cx - 0.5) < abs(best - 0.5):
                best = cx
            if low <= cx <= high:
                centered = True
        samples.append({"t": round(timestamp, 2), "ok": centered, "cx": best})
        timestamp += step

    capture.release()

    # Group consecutive bad samples into windows.
    windows, current = [], None
    for sample in samples:
        if sample["ok"]:
            if current:
                windows.append(current)
                current = None
            continue
        if current is None:
            current = {"start": sample["t"], "end": sample["t"], "reason": "", "cx": []}
        current["end"] = sample["t"]
        if sample["cx"] is not None:
            current["cx"].append(sample["cx"])
    if current:
        windows.append(current)

    for window in windows:
        window["duration"] = round(window["end"] - window["start"] + 1 / fps, 2)
        if window["cx"]:
            edge = sum(window["cx"]) / len(window["cx"])
            window["reason"] = (
                f"face detected but off-centre (mean x={edge:.0%} of width) — the crop "
                f"is likely sitting on background"
            )
        else:
            window["reason"] = "no plausible face detected — dead zone"
        window["cx"] = [round(c, 3) for c in window["cx"]]

    return {
        "clip": str(video),
        "duration": round(duration, 2),
        "resolution": f"{width}x{height}",
        "vertical": height > width,
        "sampled_fps": fps,
        "samples": len(samples),
        "clean_fraction": round(sum(s["ok"] for s in samples) / len(samples), 3) if samples else 0.0,
        "flagged_windows": windows,
        "needs_eyes": bool(windows),
    }


def contact_sheet(video: Path, window: dict, out_dir: Path, columns: int = CONTACT_SHEET_COLUMNS) -> Path:
    """Tile frames across a flagged window into one image to actually look at."""
    capture = cv2.VideoCapture(str(video))
    span = max(window["end"] - window["start"], 0.01)
    count = max(columns, min(columns * 3, int(span * 4) + 1))
    frames = []
    for index in range(count):
        capture.set(cv2.CAP_PROP_POS_MSEC, (window["start"] + span * index / max(count - 1, 1)) * 1000.0)
        ok, frame = capture.read()
        if ok:
            frames.append(cv2.resize(frame, (216, 384)))
    capture.release()
    if not frames:
        raise RuntimeError(f"No frames readable in window {window['start']}-{window['end']}s")

    while len(frames) % columns:
        frames.append(frames[-1] * 0)
    import numpy as np
    grid = np.vstack([np.hstack(frames[r:r + columns]) for r in range(0, len(frames), columns)])

    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / f"{video.stem}__{window['start']:.2f}-{window['end']:.2f}s.jpg"
    cv2.imwrite(str(path), grid)
    return path


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("clips", nargs="+")
    parser.add_argument("--fps", type=float, default=4.0)
    parser.add_argument("--no-sheets", action="store_true")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()

    sheet_dir = tmp_path("qa", "sheets")
    reports, flagged_total = [], 0

    for raw in args.clips:
        video = Path(raw).expanduser()
        if not video.exists():
            print(f"SKIP  {video} (not found)", file=sys.stderr)
            continue
        report = scan(video, args.fps)
        if not args.no_sheets:
            report["contact_sheets"] = [
                str(contact_sheet(video, w, sheet_dir)) for w in report["flagged_windows"]
            ]
        reports.append(report)
        flagged_total += len(report["flagged_windows"])

        if not args.json:
            state = "LOOK" if report["needs_eyes"] else "clean"
            print(f"[{state:5}] {video.name}  {report['resolution']}  "
                  f"{report['duration']}s  clean={report['clean_fraction']:.0%}")
            for index, window in enumerate(report["flagged_windows"]):
                print(f"         {window['start']:.2f}-{window['end']:.2f}s "
                      f"({window['duration']}s): {window['reason']}")
                if report.get("contact_sheets"):
                    print(f"           sheet: {report['contact_sheets'][index]}")

    if args.json:
        print(json.dumps(reports, indent=2))
    elif flagged_total:
        print(f"\n{flagged_total} window(s) flagged across {len(reports)} clip(s). "
              f"Open the contact sheets — expect false positives (a wide room shot "
              f"with small visible people is fine). Do not skip this and ship.")
    else:
        print(f"\nNo windows flagged across {len(reports)} clip(s).")

    return 3 if flagged_total else 0


if __name__ == "__main__":
    sys.exit(main())
