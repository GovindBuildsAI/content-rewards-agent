"""Instagram Reels via the web create flow.

The two things this gets right that the manual flow keeps getting wrong:

  * **Aspect ratio "Original".** The create flow's default crop chops a 9:16
    clip. SKILL.md records this as a standing user instruction from 2026-08-01,
    applying to every Reel in every niche. Here it is a step that raises if it
    cannot be performed, not a thing to remember.
  * **No native picker.** `set_input_files` writes the path into the hidden
    `<input type=file>` directly, so the macOS-picker/one-folder-at-a-time
    constraint that shaped the manual worksheet does not apply at all.

Instagram's web create flow has no scheduling control, so `publish_at` is
honoured by the runner holding the job until the window rather than by the UI.
"""

from __future__ import annotations

from playwright.sync_api import Page

from .. import resolve
from ..browser import assert_logged_in, capture, verify_identity
from ..settings import UPLOAD_TIMEOUT_MS
from .base import UploadJob, UploadResult

PLATFORM = "instagram"


class InstagramDriver:
    platform = PLATFORM

    def preflight(self, page: Page, job: UploadJob) -> None:
        page.goto(resolve.table()[PLATFORM]["home_url"], wait_until="domcontentloaded")
        assert_logged_in(page, platform="Instagram", expected=job.account)
        if not verify_identity(page, expected=job.account):
            # Soft: IG does not always render the handle on the home feed. The
            # hard guarantee is the profile binding, which came from niches.md.
            pass

    def upload(self, page: Page, job: UploadJob, run_id: str) -> UploadResult:
        warnings: list[str] = []
        reached = False

        try:
            page.goto(resolve.table()[PLATFORM]["home_url"], wait_until="domcontentloaded")
            assert_logged_in(page, platform="Instagram", expected=job.account)

            # 1. Open the create dialog.
            resolve.click(page, PLATFORM, "create_button")
            resolve.maybe_click(page, PLATFORM, "create_post_menu_item")

            # 2. Hand over the file. No picker opens.
            resolve.maybe_click(page, PLATFORM, "select_from_computer", timeout_ms=3000)
            resolve.set_file(page, PLATFORM, "file_input", job.clip)
            reached = True   # bytes are now in the browser's hands

            # 3. Aspect ratio -> Original. Hard requirement, not best-effort.
            resolve.click(page, PLATFORM, "crop_control")
            resolve.click(page, PLATFORM, "crop_original")

            # 4. Crop -> filters -> caption. Two Nexts.
            resolve.click(page, PLATFORM, "next_button")
            resolve.click(page, PLATFORM, "next_button")

            # 5. Caption. Typed, not filled — see resolve.fill_rich_text.
            resolve.fill_rich_text(page, PLATFORM, "caption_box", job.caption)

            # 6. Share, then wait for the platform to actually say so.
            resolve.click(page, PLATFORM, "share_button")

            confirmed = resolve.find(
                page, PLATFORM, "share_confirmation",
                timeout_ms=UPLOAD_TIMEOUT_MS, required=False,
            )
            if confirmed is None:
                # Ambiguous: no confirmation, but the share was clicked. This is
                # exactly the case that must NOT be auto-retried.
                capture(page, run_id, f"ig_unconfirmed_{job.clip.stem}")
                return UploadResult(
                    ok=False,
                    reached_platform=True,
                    detail=(
                        "Share was clicked but no confirmation appeared within "
                        f"{UPLOAD_TIMEOUT_MS // 1000}s. The Reel may or may not be "
                        "live. Claim is left in place for reconcile — check the "
                        "account before doing anything else."
                    ),
                    warnings=warnings,
                )

            return UploadResult(
                ok=True,
                reached_platform=True,
                live_link="",   # IG does not surface the permalink in this flow
                detail="shared",
                warnings=warnings + [
                    "Instagram's create flow returns no permalink — live_link is "
                    "empty and must be filled from the profile grid before Step 10 "
                    "submission."
                ],
            )

        except Exception as error:
            capture(page, run_id, f"ig_error_{job.clip.stem}")
            return UploadResult(
                ok=False,
                reached_platform=reached,
                detail=f"{type(error).__name__}: {error}",
                warnings=warnings,
            )
