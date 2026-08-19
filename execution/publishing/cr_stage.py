"""Collapse a niche's upload set into ONE folder, so the picker stops fighting.

The 2026-08-01 incident: "the multi-select speed-up is per *folder*, not per
channel — that batch needed 8 selections across 5 channels, not 5." The cause is
in cr_post_and_submit.md Step 8: the macOS picker selects within one directory,
and a niche's clips routinely span two campaign folders.

That is a filesystem problem, not an input-automation problem. If every clip for
one account already sits in one directory, the picker does what it was always
able to do — Cmd+A, one selection, done. 8 selections become 5; 84 clicks become
one keystroke per account. No Accessibility permission, no synthetic keystrokes,
nothing to time correctly.

Hardlinks, not copies: instant, no extra disk, and indistinguishable from a real
file to the picker and to Chrome's uploader. Falls back to symlink across
volumes, then to a copy.

The staged name carries post order (`01_`, `02_`) so "use them in that order when
assigning to accounts" survives, while `manifest.json` maps every staged file
back to its true `clip_filename` — the tracker must keep recording `3.mp4`, not
`01_3.mp4`, or Rule 2 stops matching.

CLI:
    python cr_stage.py plan  --manifest jobs.json
    python cr_stage.py build --manifest jobs.json
    python cr_stage.py build --from-queue --date 2026-08-02
    python cr_stage.py verify
    python cr_stage.py clean
"""

import argparse
import json
import os
import shutil
import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "execution"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from config import get  # noqa: E402


def output_dir() -> Path:
    return Path(get("CR_OUTPUT_DIR", "~/Downloads/Content Rewards")).expanduser()


def staging_root(day: str = "") -> Path:
    return output_dir() / "_staging" / (day or date.today().isoformat())


def group_key(job: dict) -> str:
    """One folder per (account, platform) — the unit the picker actually opens."""
    account = str(job["account"]).strip().lstrip("@")
    return f"{account}-{job['platform']}"


def _link(source: Path, target: Path) -> str:
    """Hardlink, else symlink, else copy. Returns which one was used."""
    if target.exists() or target.is_symlink():
        target.unlink()
    try:
        os.link(source, target)
        return "hardlink"
    except OSError:
        try:
            target.symlink_to(source)
            return "symlink"
        except OSError:
            shutil.copy2(source, target)
            return "copy"


def load_jobs(manifest: Path | None, from_queue: bool, day: str) -> list[dict]:
    """Jobs from a manifest file, or from the publish queue if one is in use.

    Manifest is a list of {clip_path, clip_filename, account, platform, order?}.
    """
    if from_queue:
        import cr_publish_queue as queue
        with queue.connect() as conn:
            rows = conn.execute(
                "SELECT clip_filename, clip_path, account, platform, campaign "
                "FROM jobs WHERE state IN ('queued','in_flight') ORDER BY publish_after, id"
            ).fetchall()
        return [dict(r) for r in rows]

    if manifest is None:
        raise ValueError("Pass --manifest <file.json> or --from-queue.")
    jobs = json.loads(manifest.read_text())
    return jobs if isinstance(jobs, list) else [jobs]


def plan(jobs: list[dict], day: str = "") -> dict:
    """What build() would do, and what is wrong with the inputs. No writes."""
    groups: dict[str, list[dict]] = {}
    missing, spanning = [], {}

    for job in jobs:
        source = Path(str(job["clip_path"])).expanduser()
        if not source.exists():
            missing.append(str(source))
        groups.setdefault(group_key(job), []).append(job)

    for key, members in groups.items():
        folders = {str(Path(str(m["clip_path"])).expanduser().parent) for m in members}
        if len(folders) > 1:
            spanning[key] = sorted(folders)

    return {
        "staging_root": str(staging_root(day)),
        "groups": {k: len(v) for k, v in sorted(groups.items())},
        "selections_before": sum(
            len({str(Path(str(m["clip_path"])).expanduser().parent) for m in members})
            for members in groups.values()
        ),
        "selections_after": len(groups),
        "spanning_multiple_folders": spanning,
        "missing_sources": missing,
        "ok": not missing,
    }


def build(jobs: list[dict], day: str = "") -> dict:
    """Materialise one folder per (account, platform). Idempotent."""
    preview = plan(jobs, day)
    if preview["missing_sources"]:
        raise FileNotFoundError(
            "Refusing to stage — these clips do not exist:\n  - "
            + "\n  - ".join(preview["missing_sources"])
            + "\nStage nothing rather than a partial set: a half-staged folder "
              "looks complete in the picker and posts short."
        )

    root = staging_root(day)
    groups: dict[str, list[dict]] = {}
    for job in jobs:
        groups.setdefault(group_key(job), []).append(job)

    manifest, methods = [], set()
    for key, members in sorted(groups.items()):
        folder = root / key
        folder.mkdir(parents=True, exist_ok=True)
        for index, job in enumerate(members, start=1):
            source = Path(str(job["clip_path"])).expanduser()
            staged = folder / f"{index:02d}_{source.name}"
            methods.add(_link(source, staged))
            manifest.append({
                "staged_path": str(staged),
                "staged_name": staged.name,
                "clip_filename": job.get("clip_filename", source.name),
                "source_path": str(source),
                "account": job["account"],
                "platform": job["platform"],
                "campaign": job.get("campaign", ""),
                "order": index,
            })

    root.mkdir(parents=True, exist_ok=True)
    (root / "manifest.json").write_text(json.dumps(manifest, indent=2))

    return {
        "staging_root": str(root),
        "folders": {k: len(v) for k, v in sorted(groups.items())},
        "files_staged": len(manifest),
        "link_method": sorted(methods),
        "selections_before": preview["selections_before"],
        "selections_after": preview["selections_after"],
        "manifest": str(root / "manifest.json"),
    }


def verify(day: str = "") -> dict:
    """Every staged file still resolves to real bytes. Run before posting.

    A hardlink survives the source being deleted; a symlink does not. Cleanup
    running early is exactly the 2026-07-31 shape of mistake, so this checks
    rather than assumes.
    """
    root = staging_root(day)
    manifest_path = root / "manifest.json"
    if not manifest_path.exists():
        return {"ok": False, "reason": f"nothing staged at {root}"}

    entries = json.loads(manifest_path.read_text())
    broken = [e for e in entries
              if not Path(e["staged_path"]).exists()
              or Path(e["staged_path"]).stat().st_size == 0]
    by_folder: dict[str, int] = {}
    for entry in entries:
        by_folder[Path(entry["staged_path"]).parent.name] = \
            by_folder.get(Path(entry["staged_path"]).parent.name, 0) + 1

    return {
        "ok": not broken,
        "staging_root": str(root),
        "files": len(entries),
        "folders": dict(sorted(by_folder.items())),
        "broken": [e["staged_path"] for e in broken],
    }


def clean(day: str = "") -> dict:
    """Remove the staged tree. Safe: hardlinks, so originals are untouched.

    Only ever deletes inside _staging/. The originals are what cleanup-ready in
    cr_tracker.py governs, and that decision does not belong here.
    """
    root = staging_root(day)
    if not root.exists():
        return {"removed": False, "reason": f"nothing at {root}"}
    if "_staging" not in root.parts:
        raise RuntimeError(f"refusing to delete {root} — not inside _staging/")
    count = sum(1 for _ in root.rglob("*") if _.is_file())
    shutil.rmtree(root)
    # Leave nothing behind in the user's Downloads folder: drop the _staging
    # parent too, but only while it is empty (another day's run may still be
    # staged under it).
    parent = root.parent
    if parent.name == "_staging" and not any(parent.iterdir()):
        parent.rmdir()
    return {"removed": True, "path": str(root), "files_removed": count}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="cmd", required=True)
    for name in ("plan", "build"):
        p = sub.add_parser(name)
        p.add_argument("--manifest", type=Path)
        p.add_argument("--from-queue", action="store_true")
        p.add_argument("--date", default="")
    p = sub.add_parser("verify"); p.add_argument("--date", default="")
    p = sub.add_parser("clean"); p.add_argument("--date", default="")

    args = parser.parse_args()
    try:
        if args.cmd in ("plan", "build"):
            jobs = load_jobs(args.manifest, args.from_queue, args.date)
            fn = plan if args.cmd == "plan" else build
            print(json.dumps(fn(jobs, args.date), indent=2))
        elif args.cmd == "verify":
            result = verify(args.date)
            print(json.dumps(result, indent=2))
            sys.exit(0 if result["ok"] else 2)
        elif args.cmd == "clean":
            print(json.dumps(clean(args.date), indent=2))
    except (ValueError, FileNotFoundError, RuntimeError) as error:
        sys.exit(f"{type(error).__name__}: {error}")
