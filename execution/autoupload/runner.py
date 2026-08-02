"""Batch orchestration: the layer that owns the claim and therefore the retries.

The order below is the whole safety argument, so it is worth stating plainly:

    claim  ->  set_state(uploading)  ->  driver.upload  ->  commit

A crash anywhere leaves a claim, never a silent gap. `check_clip` alone would
have approved a repeat; `is_taken()` consults the claim too. Nothing is retried
automatically once a claim reaches `uploading`, because at that point "nothing
was posted" is a guess, and guessing is how a batch double-posts.

One profile is opened at a time — Chromium will not share a user-data-dir, and
the skill docs impose the same rule on human use for the same reason.
"""

from __future__ import annotations

import json
import time
import uuid
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path

from . import resolve, tracker
from .browser import BrowserError, LoginRequired, blank_page, profile_context
from .drivers.base import UploadJob, UploadResult
from .drivers.instagram import InstagramDriver
from .drivers.youtube import YouTubeDriver
from .profiles import ProfileBinding, ProfileError, by_number, resolve_all
from .settings import (
    ARTIFACT_DIR,
    INTER_POST_DELAY_S,
    SCHEDULE_WINDOW_END,
    SCHEDULE_WINDOW_START,
)


class WorksheetError(RuntimeError):
    """The batch description is wrong. Refused before anything is claimed."""


@dataclass
class JobOutcome:
    job: UploadJob
    result: UploadResult | None = None
    skipped_reason: str = ""
    claim_left_behind: bool = False

    @property
    def ok(self) -> bool:
        return self.result is not None and self.result.ok


@dataclass
class RunReport:
    run_id: str
    dry_run: bool
    outcomes: list[JobOutcome] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)

    def summary(self) -> dict:
        posted = [o for o in self.outcomes if o.ok]
        failed = [o for o in self.outcomes if o.result is not None and not o.result.ok]
        skipped = [o for o in self.outcomes if o.result is None]
        stranded = [o for o in self.outcomes if o.claim_left_behind]
        return {
            "run_id": self.run_id,
            "dry_run": self.dry_run,
            "total": len(self.outcomes),
            "posted": len(posted),
            "failed": len(failed),
            "skipped": len(skipped),
            "claims_left_for_reconcile": len(stranded),
            "errors": self.errors,
            "selector_drift": resolve.drift_report(),
        }


# --- Worksheet --------------------------------------------------------------


def _parse_window(day: date, start: str, end: str) -> tuple[datetime, datetime]:
    def at(clock: str) -> datetime:
        hour, minute = (int(part) for part in clock.split(":"))
        return datetime.combine(day, datetime.min.time()).replace(hour=hour, minute=minute)

    begin, finish = at(start), at(end)
    if finish <= begin:
        finish += timedelta(days=1)
    return begin, finish


def schedule_times(count: int, *, day: date | None = None) -> list[datetime]:
    """Spread `count` posts across the 1:00-2:00 AM IST window.

    SKILL.md Step 9 asks for the day's posts spread across the hour rather than
    clustered at one instant. The system clock is already IST, so no conversion.
    If the window has already passed today, the next one is used.
    """
    if count <= 0:
        return []
    target = day or date.today()
    begin, finish = _parse_window(target, SCHEDULE_WINDOW_START, SCHEDULE_WINDOW_END)
    if begin <= datetime.now() and day is None:
        begin, finish = _parse_window(target + timedelta(days=1),
                                      SCHEDULE_WINDOW_START, SCHEDULE_WINDOW_END)
    if count == 1:
        return [begin]
    step = (finish - begin) / (count - 1)
    return [begin + step * index for index in range(count)]


def load_worksheet(path: Path, *, schedule: bool = True) -> list[UploadJob]:
    """Expand the approved batch into one job per clip per platform.

    The worksheet is what comes out of the Step 8 approval gate — the exact thing
    the user said yes to. It is not generated here on purpose: this layer must
    never invent a post that nobody approved.
    """
    try:
        payload = json.loads(path.read_text())
    except (OSError, json.JSONDecodeError) as error:
        raise WorksheetError(f"Cannot read worksheet {path}: {error}") from None

    entries = payload.get("jobs")
    if not isinstance(entries, list) or not entries:
        raise WorksheetError(f"{path} has no 'jobs' list.")

    jobs: list[UploadJob] = []
    for index, entry in enumerate(entries):
        where = f"jobs[{index}]"
        clip = Path(str(entry.get("clip", ""))).expanduser()
        if not str(clip):
            raise WorksheetError(f"{where}: missing 'clip'")
        if not clip.exists():
            raise WorksheetError(f"{where}: clip does not exist: {clip}")

        niche = entry.get("niche")
        if not isinstance(niche, int):
            raise WorksheetError(f"{where}: 'niche' must be the integer niche number")

        campaign = str(entry.get("campaign", "")).strip()
        if not campaign:
            # Campaign is half the clip's identity: every campaign folder numbers
            # its clips 1.mp4, 2.mp4, ... so the filename alone is ambiguous.
            raise WorksheetError(
                f"{where}: 'campaign' is required — clip filenames repeat across "
                f"campaigns, so it is part of the clip's identity"
            )

        binding = by_number(niche)
        platforms = entry.get("platforms") or {}
        if not platforms:
            raise WorksheetError(f"{where}: no 'platforms' block")

        for platform, spec in platforms.items():
            if platform not in ("instagram", "youtube"):
                raise WorksheetError(f"{where}: unknown platform {platform!r}")
            jobs.append(
                UploadJob(
                    clip=clip,
                    platform=platform,
                    account=binding.account_for(platform),
                    caption=str(spec.get("caption", "")),
                    title=str(spec.get("title", "")),
                    campaign=campaign,
                    niche=niche,
                    source_video=str(entry.get("source_video", "")),
                )
            )

    if schedule:
        times = schedule_times(len(jobs))
        jobs = [
            UploadJob(**{**job.__dict__, "publish_at": when})
            for job, when in zip(jobs, times)
        ]
    return jobs


# --- Preflight --------------------------------------------------------------


def preflight(jobs: list[UploadJob]) -> list[str]:
    """Every cheap check, before anything is claimed. Returns blocking problems."""
    problems: list[str] = []

    try:
        bindings = {b.niche.number: b for b in resolve_all()}
    except ProfileError as error:
        return [f"profile resolution failed: {error}"]

    for job in jobs:
        binding = bindings.get(job.niche)
        if binding is None:
            problems.append(f"{job.key}: niche {job.niche} does not resolve to a profile")
            continue
        if not job.clip.exists():
            problems.append(f"{job.key}: clip missing at {job.clip}")
        expected = binding.account_for(job.platform)
        if expected != job.account:
            problems.append(
                f"{job.key}: account {job.account!r} does not match niches.md's "
                f"{expected!r} for niche {job.niche}"
            )
        if job.platform == "youtube" and not binding.niche.yt_location_set:
            problems.append(
                f"{job.key}: niche {job.niche}'s channel has no 'YT location set?' "
                f"tick in niches.md — do the one-time US location setup by hand first"
            )
        taken, reason = tracker.is_taken(job.campaign, job.clip.name, job.platform)
        if taken:
            problems.append(f"{job.key}: {reason}")

    return problems


# --- Run --------------------------------------------------------------------


def _driver_for(job: UploadJob, binding: ProfileBinding):
    if job.platform == "instagram":
        return InstagramDriver()
    return YouTubeDriver(yt_location_set=binding.niche.yt_location_set)


def run(
    jobs: list[UploadJob],
    *,
    dry_run: bool = True,
    run_id: str = "",
    stop_on_error: bool = True,
) -> RunReport:
    """Execute a batch. Dry run by default — posting must be asked for."""
    run_id = run_id or f"{date.today().isoformat()}-{uuid.uuid4().hex[:6]}"
    report = RunReport(run_id=run_id, dry_run=dry_run)

    problems = preflight(jobs)
    if problems:
        report.errors = problems
        return report

    if dry_run:
        for job in jobs:
            report.outcomes.append(JobOutcome(job=job, skipped_reason="dry run"))
        return report

    bindings = {b.niche.number: b for b in resolve_all()}

    # Group by niche so one profile opens once, not once per clip. Within a
    # niche, YouTube first: Studio processes in the background while Instagram
    # is worked one clip at a time (SKILL.md Step 9).
    by_niche: dict[int, list[UploadJob]] = {}
    for job in jobs:
        by_niche.setdefault(job.niche, []).append(job)
    for niche_jobs in by_niche.values():
        niche_jobs.sort(key=lambda j: (j.platform != "youtube", j.clip.name))

    for niche in sorted(by_niche):
        binding = bindings[niche]
        try:
            with profile_context(binding) as context:
                page = blank_page(context)
                for job in by_niche[niche]:
                    outcome = _run_one(page, job, binding, run_id)
                    report.outcomes.append(outcome)
                    if outcome.ok:
                        time.sleep(INTER_POST_DELAY_S)
        except (BrowserError, LoginRequired) as error:
            report.errors.append(f"niche {niche}: {error}")
            for job in by_niche[niche]:
                if not any(o.job.key == job.key for o in report.outcomes):
                    report.outcomes.append(
                        JobOutcome(job=job, skipped_reason=str(error))
                    )
            if stop_on_error:
                break

    _write_report(report)
    return report


def _run_one(page, job: UploadJob, binding: ProfileBinding, run_id: str) -> JobOutcome:
    """One job, with the claim protocol around it."""
    driver = _driver_for(job, binding)

    try:
        tracker.claim(
            job.campaign, job.clip.name, job.platform,
            account_used=job.account,
            caption=job.caption,
            source_video=job.source_video,
            title=job.title,
            run_id=run_id,
        )
    except tracker.ClaimError as error:
        return JobOutcome(job=job, skipped_reason=str(error))

    try:
        driver.preflight(page, job)
    except Exception as error:
        # Nothing left the machine — the claim is provably safe to drop.
        tracker.release(job.campaign, job.clip.name, job.platform)
        return JobOutcome(job=job, skipped_reason=f"preflight: {error}")

    tracker.set_state(job.campaign, job.clip.name, job.platform, tracker.UPLOADING)
    result = driver.upload(page, job, run_id)

    if result.ok:
        tracker.commit(
            job.campaign, job.clip.name, job.platform,
            live_link=result.live_link,
            upload_status="scheduled" if result.scheduled else "live",
        )
        return JobOutcome(job=job, result=result)

    if not result.reached_platform:
        tracker.release(job.campaign, job.clip.name, job.platform)
        return JobOutcome(job=job, result=result)

    # Ambiguous: bytes may have landed. Leave the claim for reconcile. This is
    # the case the whole design exists for — do not touch it automatically.
    tracker.set_state(job.campaign, job.clip.name, job.platform, tracker.UNCONFIRMED,
                      live_link=result.live_link)
    return JobOutcome(job=job, result=result, claim_left_behind=True)


def _write_report(report: RunReport) -> Path:
    directory = ARTIFACT_DIR / report.run_id
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / "report.json"
    path.write_text(json.dumps({
        "summary": report.summary(),
        "outcomes": [
            {
                "clip": o.job.clip.name,
                "platform": o.job.platform,
                "account": o.job.account,
                "niche": o.job.niche,
                "ok": o.ok,
                "skipped": o.skipped_reason,
                "detail": o.result.detail if o.result else "",
                "live_link": o.result.live_link if o.result else "",
                "scheduled": o.result.scheduled if o.result else False,
                "claim_left_behind": o.claim_left_behind,
                "warnings": o.result.warnings if o.result else [],
            }
            for o in report.outcomes
        ],
    }, indent=2))
    return path
