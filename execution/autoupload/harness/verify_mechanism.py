"""Prove the mechanism offline, against a fake page — no account is touched.

This runs the REAL InstagramDriver against harness/fake_platform.html. It is not
a mock of the driver; it is the driver, with only the home URL pointed at a local
file. What it establishes:

  1. Brave launches under Playwright as a persistent context.
  2. `set_input_files` puts a real file into a hidden `<input type=file>` with no
     native picker — the claim the whole approach rests on. The page reads back
     the file's real name and byte count, so this is not a "we clicked something"
     assertion.
  3. The driver's step sequence works: create -> file -> crop Original -> Next
     Next -> caption -> Share -> wait for async confirmation.
  4. `fill_rich_text` actually populates a contenteditable (the failure mode that
     silently ships an empty caption).
  5. Selector fall-through and drift reporting work — the harness's caption box
     deliberately does not match the first candidate.

    python harness/verify_mechanism.py [--profile "Profile 5"] [--keep-open]

--profile launches against a REAL Brave profile directory instead of a throwaway
one, to prove profile binding and session inheritance. It still only ever visits
the local file; it does not navigate to any platform.
"""

from __future__ import annotations

import argparse
import json
import shutil
import sys
import tempfile
from pathlib import Path

EXECUTION = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(EXECUTION))

from playwright.sync_api import sync_playwright  # noqa: E402

from autoupload import resolve  # noqa: E402
from autoupload.drivers.base import UploadJob  # noqa: E402
from autoupload.drivers.instagram import InstagramDriver  # noqa: E402
from autoupload.settings import BRAVE_BINARY, BRAVE_ROOT  # noqa: E402
from autoupload.browser import LAUNCH_ARGS, brave_is_running  # noqa: E402

HARNESS = (Path(__file__).parent / "fake_platform.html").resolve()
CAPTION = "Testing the mechanism end to end — no account involved 🎬"


def make_fixture_clip(directory: Path) -> Path:
    """A small real file. Content is irrelevant; the byte count is the assertion."""
    clip = directory / "1.mp4"
    clip.write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"harness-fixture" * 64)
    return clip


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", default="", help="real Brave profile dir, e.g. 'Profile 5'")
    parser.add_argument("--keep-open", action="store_true")
    # Headless by default so the result is deterministic: a visible window sits
    # on the operator's desktop and invites stray keystrokes, which silently
    # contaminate the run (observed — a hand-typed caption and an early Share).
    # Production is always headed; this harness does not exercise that, and does
    # not need to. Use --headed to watch it.
    parser.add_argument("--headed", action="store_true")
    args = parser.parse_args()

    if not BRAVE_BINARY.exists():
        print(f"FAIL  Brave binary not found at {BRAVE_BINARY}", file=sys.stderr)
        return 1
    if brave_is_running():
        print("FAIL  Brave is running — quit it entirely first "
              "(SingletonLock covers the whole user-data-dir)", file=sys.stderr)
        return 1

    workdir = Path(tempfile.mkdtemp(prefix="autoupload-harness-"))
    clip = make_fixture_clip(workdir)

    if args.profile:
        user_data_dir = str(BRAVE_ROOT)
        launch_args = [*LAUNCH_ARGS, f"--profile-directory={args.profile}"]
        mode = f"REAL profile {args.profile!r} (local file only, no platform)"
    else:
        user_data_dir = str(workdir / "user-data")
        launch_args = list(LAUNCH_ARGS)
        mode = "throwaway user-data-dir"

    print(f"Brave    : {BRAVE_BINARY}")
    print(f"Mode     : {mode}")
    print(f"Fixture  : {clip} ({clip.stat().st_size} bytes)")
    print(f"Harness  : {HARNESS}\n")

    # Point the driver's home URL at the local harness. Everything else about
    # the driver — every selector, every step, every wait — is untouched.
    table = resolve.table()
    original = table["instagram"]["home_url"]
    table["instagram"]["home_url"] = HARNESS.as_uri()

    checks: list[tuple[str, bool, str]] = []
    try:
        with sync_playwright() as playwright:
            context = playwright.chromium.launch_persistent_context(
                user_data_dir=user_data_dir,
                executable_path=str(BRAVE_BINARY),
                headless=not args.headed,
                slow_mo=120 if args.headed else 0,
                args=launch_args,
                viewport={"width": 1280, "height": 900},
            )
            checks.append(("Brave launched as a persistent context", True, ""))
            page = context.pages[0] if context.pages else context.new_page()

            job = UploadJob(
                clip=clip,
                platform="instagram",
                account="harness.account",
                caption=CAPTION,
                campaign="Harness",
                niche=0,
            )

            result = InstagramDriver().upload(page, job, run_id="harness")
            checks.append((
                "InstagramDriver completed the flow", result.ok,
                result.detail,
            ))

            state = page.evaluate("window.__harness ? window.__harness() : null")
            state = state or {}

            received = state.get("file") or {}
            checks.append((
                "set_input_files delivered the real file (no native picker)",
                received.get("name") == clip.name
                and received.get("size") == clip.stat().st_size,
                json.dumps(received),
            ))
            checks.append((
                "aspect ratio set to Original",
                state.get("ratio") == "Original",
                repr(state.get("ratio")),
            ))
            checks.append((
                "caption typed into the contenteditable",
                (state.get("caption") or "").strip() == CAPTION,
                repr((state.get("caption") or "")[:60]),
            ))
            checks.append((
                "waited for async confirmation rather than racing",
                bool(state.get("shared")),
                "",
            ))

            drift = resolve.drift_report()
            checks.append((
                "selector fall-through detected and reported",
                bool(drift["fell_through"]),
                json.dumps(drift["fell_through"]),
            ))

            if args.keep_open:
                input("\nleaving the browser open — press Enter to close ")
            for open_page in list(context.pages):
                try:
                    open_page.close()
                except Exception:
                    pass
            context.close()
    finally:
        table["instagram"]["home_url"] = original
        if not args.keep_open:
            shutil.rmtree(workdir, ignore_errors=True)

    width = max(len(name) for name, _, _ in checks)
    ok = True
    for name, passed, detail in checks:
        ok &= passed
        print(f"[{'PASS' if passed else 'FAIL'}] {name:<{width}}  {detail}")

    print("\nMECHANISM VERIFIED" if ok else "\nMECHANISM NOT VERIFIED")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
