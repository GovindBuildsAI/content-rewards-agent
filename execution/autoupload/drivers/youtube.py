"""YouTube Shorts via Studio's upload dialog.

Why the browser and not the API: an unverified API project's uploads are locked
private with **no appeal**, and `videos.insert` still returns success. That is a
silent, unrecoverable failure across a whole batch. Until a compliance audit
passes, Studio is the only path that reliably publishes publicly. See
DESIGN.md §3.

Two things SKILL.md Step 9 is explicit about, both encoded here:

  * Desktop Studio has **no separate Shorts entry point** — "Upload videos" is
    the only file-upload path, and Shorts classification is earned by the media
    (vertical, <=3 min). So this uploads normally and then *verifies* the Shorts
    badge rather than assuming it.
  * The channel's one-time US location setup must already be done. That is a
    column in niches.md, checked at preflight, not something to discover halfway
    through a batch.
"""

from __future__ import annotations

import re
from datetime import datetime

from playwright.sync_api import Page

from .. import resolve
from ..browser import assert_logged_in, capture, verify_identity
from ..settings import UPLOAD_TIMEOUT_MS
from .base import UploadJob, UploadResult

PLATFORM = "youtube"


class YouTubeDriver:
    platform = PLATFORM

    def __init__(self, *, yt_location_set: bool = True):
        self.yt_location_set = yt_location_set

    def preflight(self, page: Page, job: UploadJob) -> None:
        if not self.yt_location_set:
            raise RuntimeError(
                f"Channel {job.account!r} has no tick in niches.md's 'YT location "
                f"set?' column. SKILL.md Step 7: set the account location to United "
                f"States on the regular YouTube home page FIRST, then Studio — never "
                f"the other way round. Do that by hand, tick the column, re-run."
            )
        page.goto(resolve.table()[PLATFORM]["studio_url"], wait_until="domcontentloaded")
        assert_logged_in(page, platform="YouTube Studio", expected=job.account)
        if not verify_identity(page, expected=job.account):
            raise RuntimeError(
                f"Studio does not show {job.account!r}. All ten channels sign in as "
                f"the same Google account via brand channels, so the wrong channel "
                f"is a real and silent failure mode. Refusing to upload."
            )

    def upload(self, page: Page, job: UploadJob, run_id: str) -> UploadResult:
        warnings: list[str] = []
        reached = False

        try:
            page.goto(resolve.table()[PLATFORM]["studio_url"], wait_until="domcontentloaded")
            assert_logged_in(page, platform="YouTube Studio", expected=job.account)

            # 1. Create -> Upload videos. The only file path on desktop.
            resolve.click(page, PLATFORM, "create_button")
            resolve.click(page, PLATFORM, "upload_videos_item")

            # 2. Hand over the file.
            resolve.set_file(page, PLATFORM, "file_input", job.clip)
            reached = True

            # 3. Details. Typed into contenteditables, not filled.
            resolve.fill_rich_text(page, PLATFORM, "title_box", job.title[:100])
            resolve.fill_rich_text(page, PLATFORM, "description_box", job.caption[:4900])

            # 4. Audience. Required; Studio will not advance without it.
            resolve.click(page, PLATFORM, "not_for_kids_radio")

            # 5. Details -> Video elements -> Checks -> Visibility.
            for _ in range(3):
                resolve.click(page, PLATFORM, "next_button")

            # 6. Visibility, native scheduling where asked for.
            scheduled = False
            if job.publish_at is not None:
                scheduled = self._schedule(page, job.publish_at, warnings)
                if not scheduled:
                    warnings.append(
                        "Native scheduling failed; fell back to publishing now. "
                        "The 1-2 AM IST window was NOT honoured for this clip."
                    )
            if not scheduled:
                resolve.click(page, PLATFORM, "visibility_public")

            # 7. Grab the permalink before the dialog closes — it is not
            #    recoverable afterwards without a Content-page search.
            link = ""
            locator = resolve.find(page, PLATFORM, "video_url_link",
                                   timeout_ms=15000, required=False)
            if locator is not None:
                link = (locator.get_attribute("href") or locator.inner_text() or "").strip()

            # 8. Wait for the processing bar to stop blocking Done.
            self._wait_for_upload(page, warnings)

            resolve.click(page, PLATFORM, "done_button")
            resolve.maybe_click(page, PLATFORM, "close_dialog", timeout_ms=8000)

            if not link:
                warnings.append(
                    "No permalink captured from the upload dialog — fill live_link "
                    "from the Content page before Step 10 submission."
                )

            return UploadResult(
                ok=True,
                reached_platform=True,
                live_link=link,
                scheduled=scheduled,
                detail="scheduled" if scheduled else "published",
                warnings=warnings + [
                    "Shorts badge not yet confirmed — run `verify-shorts` against "
                    "the Content page. SKILL.md: verify, do not assume."
                ],
            )

        except Exception as error:
            capture(page, run_id, f"yt_error_{job.clip.stem}")
            return UploadResult(
                ok=False,
                reached_platform=reached,
                detail=f"{type(error).__name__}: {error}",
                warnings=warnings,
            )

    # --- helpers ------------------------------------------------------------

    def _schedule(self, page: Page, when: datetime, warnings: list[str]) -> bool:
        """Studio's native scheduler. The clock is already IST — no conversion."""
        try:
            resolve.click(page, PLATFORM, "visibility_schedule")

            date_input = resolve.find(page, PLATFORM, "schedule_date_input",
                                      timeout_ms=10000, required=False)
            if date_input is None:
                return False
            date_input.click()
            date_input.press("ControlOrMeta+a")
            date_input.type(when.strftime("%b %d, %Y"), delay=20)
            date_input.press("Enter")

            time_input = resolve.find(page, PLATFORM, "schedule_time_input",
                                      timeout_ms=10000, required=False)
            if time_input is None:
                return False
            time_input.click()
            time_input.press("ControlOrMeta+a")
            time_input.type(when.strftime("%I:%M %p").lstrip("0"), delay=20)
            time_input.press("Enter")
            return True
        except Exception as error:
            warnings.append(f"scheduling failed: {type(error).__name__}: {error}")
            return False

    def _wait_for_upload(self, page: Page, warnings: list[str]) -> None:
        """Block until Studio stops reporting upload progress."""
        locator = resolve.find(page, PLATFORM, "upload_progress",
                               timeout_ms=10000, required=False)
        if locator is None:
            return
        try:
            page.wait_for_function(
                """() => {
                    const el = document.querySelector('span.progress-label');
                    if (!el) return true;
                    const t = (el.textContent || '').toLowerCase();
                    return !t.includes('uploading') && !t.includes('%');
                }""",
                timeout=UPLOAD_TIMEOUT_MS,
            )
        except Exception:
            warnings.append(
                "Upload progress never reported complete; proceeding to Done. "
                "Confirm on the Content page."
            )

    @staticmethod
    def normalise_link(raw: str) -> str:
        match = re.search(r"(https?://\S+)", raw or "")
        return match.group(1) if match else (raw or "").strip()
