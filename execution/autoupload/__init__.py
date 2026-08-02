"""Autonomous upload for the Content Rewards clipping pipeline.

Playwright over the ten already-authenticated Brave profiles. The native file
picker is never opened — `page.set_input_files()` writes the path straight into
the hidden `<input type=file>` — so the one-folder-at-a-time constraint that
shaped the manual flow does not apply.

Layering, matching the rest of the repo: the tracker decides, drivers act, the
runner owns the claim and therefore the retries.
"""

__all__ = ["settings", "profiles", "tracker", "browser", "resolve", "runner", "drivers"]
