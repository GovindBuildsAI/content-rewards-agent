"""Reconstruct the 2026-08-01 batch and measure what staging actually saves.

The recorded incident: "the multi-select speed-up is per *folder*, not per
channel — that batch needed 8 selections across 5 channels, not 5."

So the fixture is 5 channels whose clips span two campaign folders in exactly
that ratio, and the test asserts the count drops to 5 — one selection per
channel, which is what the run expected in the first place.
"""

import os
import sys
import tempfile
from pathlib import Path

WORKSPACE = tempfile.mkdtemp(prefix="cr-stage-test-")
os.environ["CR_OUTPUT_DIR"] = WORKSPACE  # must win before config loads .env

sys.path.insert(0, str(Path(__file__).resolve().parent))
import cr_stage  # noqa: E402

FAILURES: list[str] = []


def check(condition: bool, label: str) -> None:
    print(f"{'ok  ' if condition else 'FAIL'}  {label}")
    if not condition:
        FAILURES.append(label)


def build_fixture() -> list[dict]:
    """5 channels, 2 campaign folders, 8 (channel, folder) pairs — the real shape."""
    root = Path(WORKSPACE)
    campaigns = {"Coco Jones": root / "Coco Jones", "Kill Streak": root / "Kill Streak"}
    for folder in campaigns.values():
        folder.mkdir(parents=True, exist_ok=True)

    # (account, [(campaign, clip numbers)]) — three accounts span both folders.
    layout = [
        ("niche1", [("Coco Jones", [1, 2]), ("Kill Streak", [3])]),
        ("niche3", [("Coco Jones", [4]), ("Kill Streak", [5, 6])]),
        ("niche4", [("Coco Jones", [7]), ("Kill Streak", [8])]),
        ("niche8", [("Coco Jones", [9, 10])]),
        ("niche10", [("Kill Streak", [11, 12])]),
    ]

    jobs = []
    for account, chunks in layout:
        for campaign, numbers in chunks:
            for number in numbers:
                clip = campaigns[campaign] / f"{number}.mp4"
                clip.write_bytes(b"\x00" * 2048)  # stand-in for a rendered clip
                jobs.append({
                    "clip_filename": clip.name, "clip_path": str(clip),
                    "campaign": campaign, "account": account, "platform": "youtube",
                })
    return jobs


def main() -> int:
    jobs = build_fixture()
    print(f"fixture: {len(jobs)} clips, 5 channels, 2 campaign folders\n")

    preview = cr_stage.plan(jobs)
    check(preview["selections_before"] == 8,
          f"fixture reproduces the incident: {preview['selections_before']} selections across 5 channels")
    check(preview["selections_after"] == 5,
          f"staging would cut it to {preview['selections_after']} — one per channel")
    check(len(preview["spanning_multiple_folders"]) == 3,
          "the 3 channels that span two campaign folders are named explicitly")
    check(preview["ok"], "all sources present")

    result = cr_stage.build(jobs)
    check(result["files_staged"] == len(jobs),
          f"all {len(jobs)} clips staged")
    check(result["link_method"] == ["hardlink"],
          f"hardlinks used, not copies ({result['link_method']}) — no disk cost, no wait")
    check(len(result["folders"]) == 5, "one folder per channel")

    staged_root = Path(result["staging_root"])
    one = sorted((staged_root / "niche1-youtube").glob("*.mp4"))
    check([p.name for p in one] == ["01_1.mp4", "02_2.mp4", "03_3.mp4"],
          "post order is preserved in the staged filenames")
    check(len({p.parent for p in one}) == 1,
          "clips that were in two campaign folders now sit in one — Cmd+A works")

    manifest = __import__("json").loads((staged_root / "manifest.json").read_text())
    tracked = {e["clip_filename"] for e in manifest}
    check("1.mp4" in tracked and "01_1.mp4" not in tracked,
          "manifest maps back to the true clip_filename — tracker Rule 2 still matches")

    check(cr_stage.build(jobs)["files_staged"] == len(jobs),
          "re-running is idempotent, not a duplicate pile")

    check(cr_stage.verify()["ok"], "verify passes on a complete staging tree")

    # The 2026-07-31 shape: something removes a source mid-batch.
    Path(jobs[0]["clip_path"]).unlink()
    check(cr_stage.verify()["ok"],
          "a deleted SOURCE does not break the staged copy — hardlinks hold the bytes")

    missing = [*jobs, {"clip_filename": "99.mp4", "clip_path": f"{WORKSPACE}/gone/99.mp4",
                       "campaign": "X", "account": "niche2", "platform": "youtube"}]
    try:
        cr_stage.build(missing)
        check(False, "a missing clip must refuse the whole staging run")
    except FileNotFoundError:
        check(True, "one missing clip refuses the whole run — no half-staged folder that "
                    "looks complete in the picker")

    removed = cr_stage.clean()
    check(removed["removed"] and not staged_root.exists(), "clean removes the staging tree")
    check(Path(jobs[-1]["clip_path"]).exists(),
          "cleaning staging leaves the real clips untouched")

    print()
    if FAILURES:
        print(f"{len(FAILURES)} failing: " + "; ".join(FAILURES))
        return 1
    print("staging holds: 8 picker selections -> 5, with tracker identity intact")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    finally:
        __import__("shutil").rmtree(WORKSPACE, ignore_errors=True)
