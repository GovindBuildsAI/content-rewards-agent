"""The upload interface. The tracker decides, the driver acts.

A driver never consults a rule and never decides whether a post is allowed. It
receives an already-claimed job and reports what the platform said. That keeps
the three hard rules in exactly one place (cr_tracker.py + tracker.py) no matter
how many transports exist, which is the whole point of the layering.

A driver also never retries. Retry policy belongs to the runner, which owns the
claim and is the only layer that can tell a safe retry from a double-post.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Protocol

from playwright.sync_api import Page


@dataclass(frozen=True)
class UploadJob:
    """One clip, one platform, one account. Already tracker-cleared."""

    clip: Path
    platform: str                 # "instagram" | "youtube"
    account: str                  # the niches.md handle/channel, never positional
    caption: str
    campaign: str = ""
    niche: int = 0
    title: str = ""               # YouTube only
    source_video: str = ""
    publish_at: datetime | None = None   # None means publish immediately

    def __post_init__(self):
        if self.platform not in ("instagram", "youtube"):
            raise ValueError(f"Unknown platform {self.platform!r}")
        if not self.caption.strip():
            raise ValueError(f"{self.clip.name}: empty caption — never ship one")
        if self.platform == "youtube" and not self.title.strip():
            raise ValueError(f"{self.clip.name}: YouTube job needs a title")
        if not self.campaign.strip():
            raise ValueError(f"{self.clip.name}: campaign is part of clip identity")

    @property
    def key(self) -> str:
        # Campaign included: every campaign folder numbers its clips 1.mp4,
        # 2.mp4, ... so the filename alone does not identify a clip.
        return f"{self.campaign}/{self.clip.name}::{self.platform}"


@dataclass
class UploadResult:
    ok: bool
    live_link: str = ""
    scheduled: bool = False
    reached_platform: bool = False   # did bytes leave? decides claim handling
    detail: str = ""
    warnings: list[str] = field(default_factory=list)


class Driver(Protocol):
    platform: str

    def preflight(self, page: Page, job: UploadJob) -> None:
        """Fail before a batch starts, not mid-run. Raises; never returns a bool."""
        ...

    def upload(self, page: Page, job: UploadJob, run_id: str) -> UploadResult:
        """Exactly one upload. No internal retries."""
        ...
