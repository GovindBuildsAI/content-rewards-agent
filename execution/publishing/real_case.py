"""Run cr_stage against the real tracker and the real clips on disk.

Not a fixture: this reads ~/Downloads/Content Rewards/tracker.csv, resolves each
row to the actual .mp4, and reports what staging would do to a real posting run.

`plan` writes nothing. `build` hardlinks (no bytes copied) into _staging/ and is
undone by `clean`.

    python real_case.py plan  --platform YouTube
    python real_case.py build --platform YouTube
    python real_case.py clean
"""

import argparse
import csv
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "execution"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from config import get  # noqa: E402
import cr_stage  # noqa: E402


def root() -> Path:
    return Path(get("CR_OUTPUT_DIR", "~/Downloads/Content Rewards")).expanduser()


def campaign_folders() -> dict[str, Path]:
    """Map a tracker `campaign` value to the folder that actually holds its clips.

    They are not the same string — the tracker says "Podcast Clipping - CAPTABLE
    AVI" while the folder is "CAPTABLE AVI Podcast Clipping". Match on the
    distinctive words rather than assuming, and say so when nothing matches.
    """
    folders = [p for p in root().iterdir() if p.is_dir() and not p.name.startswith("_")]
    return {p.name: p for p in folders}


def resolve_folder(campaign: str, folders: dict[str, Path]) -> Path | None:
    if campaign in folders:
        return folders[campaign]
    stop = {"clipping", "podcast", "x", "-", "the"}
    wanted = {w.lower().strip("-") for w in campaign.split()} - stop
    best, best_score = None, 0
    for name, path in folders.items():
        have = {w.lower().strip("-") for w in name.split()} - stop
        score = len(wanted & have)
        if score > best_score:
            best, best_score = path, score
    return best if best_score else None


def load_rows(platform: str) -> tuple[list[dict], list[str]]:
    """Tracker rows for one platform, resolved to real files on disk."""
    tracker = root() / "tracker.csv"
    if not tracker.exists():
        raise FileNotFoundError(f"no tracker at {tracker}")

    folders = campaign_folders()
    jobs, unresolved = [], []
    with tracker.open(newline="") as handle:
        for row in csv.DictReader(handle):
            if not row.get("campaign") or not row.get("clip_filename"):
                continue
            if platform and row["platform"].strip().lower() != platform.lower():
                continue
            folder = resolve_folder(row["campaign"], folders)
            if folder is None:
                unresolved.append(f"{row['campaign']} (no matching folder)")
                continue
            clip = folder / row["clip_filename"]
            if not clip.exists():
                unresolved.append(f"{folder.name}/{row['clip_filename']} (file gone)")
                continue
            jobs.append({
                "clip_filename": row["clip_filename"],
                "clip_path": str(clip),
                "campaign": row["campaign"],
                "account": row["account_used"],
                "platform": row["platform"].strip().lower(),
            })
    return jobs, unresolved


def report(jobs: list[dict], unresolved: list[str]) -> None:
    print(f"resolved {len(jobs)} tracker rows to real files on disk")
    if unresolved:
        print(f"{len(unresolved)} could not be resolved (already cleaned up, most likely):")
        for item in sorted(set(unresolved))[:10]:
            print(f"    {item}")
    print()

    by_account: dict[str, set[str]] = {}
    for job in jobs:
        by_account.setdefault(job["account"], set()).add(Path(job["clip_path"]).parent.name)
    print("what the picker faces today, per channel:")
    for account, folders in sorted(by_account.items()):
        marker = "  <-- spans folders" if len(folders) > 1 else ""
        print(f"  {account:<38} {len(folders)} folder(s){marker}")
        for folder in sorted(folders):
            print(f"      {folder}")
    print()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="cmd", required=True)
    for name in ("plan", "build"):
        p = sub.add_parser(name); p.add_argument("--platform", default="YouTube")
    sub.add_parser("clean")

    args = parser.parse_args()
    if args.cmd == "clean":
        print(json.dumps(cr_stage.clean(), indent=2))
        sys.exit(0)

    jobs, unresolved = load_rows(args.platform)
    report(jobs, unresolved)
    result = cr_stage.plan(jobs) if args.cmd == "plan" else cr_stage.build(jobs)
    print(json.dumps(result, indent=2))
