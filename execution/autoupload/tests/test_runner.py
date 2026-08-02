"""Worksheet parsing, scheduling, and the preflight gate.

The worksheet is the artefact the user approved at the Step 8 gate. Anything
this layer accepts, it will post. So the tests here are mostly about what it
refuses to accept.
"""

from __future__ import annotations

import json
import sys
from datetime import date, datetime
from pathlib import Path

import pytest

EXECUTION = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(EXECUTION))

from autoupload import runner  # noqa: E402


@pytest.fixture()
def clip(tmp_path):
    path = tmp_path / "1.mp4"
    path.write_bytes(b"\x00" * 128)
    return path


def worksheet(tmp_path, clip, **overrides):
    entry = {
        "clip": str(clip),
        "niche": 4,
        "campaign": "Test Campaign",
        "source_video": "https://example.com/source.mp4",
        "platforms": {
            "instagram": {"caption": "an instagram caption"},
            "youtube": {"title": "A Title", "caption": "a youtube description"},
        },
    }
    entry.update(overrides)
    path = tmp_path / "worksheet.json"
    path.write_text(json.dumps({"jobs": [entry]}))
    return path


# --- Job construction -------------------------------------------------------


def test_a_clip_expands_to_one_job_per_platform(tmp_path, clip):
    jobs = runner.load_worksheet(worksheet(tmp_path, clip), schedule=False)

    assert len(jobs) == 2
    assert {j.platform for j in jobs} == {"instagram", "youtube"}
    assert {j.clip for j in jobs} == {clip}


def test_accounts_come_from_niches_md_not_the_worksheet(tmp_path, clip):
    """The worksheet says which niche; niches.md says which account. Only one
    of those is the source of truth, and it is not the worksheet."""
    jobs = runner.load_worksheet(worksheet(tmp_path, clip), schedule=False)
    instagram = next(j for j in jobs if j.platform == "instagram")

    assert instagram.account == "trad.ingfinance"
    assert instagram.niche == 4


def test_empty_caption_is_refused(tmp_path, clip):
    path = worksheet(tmp_path, clip, platforms={"instagram": {"caption": "  "}})
    with pytest.raises(ValueError, match="empty caption"):
        runner.load_worksheet(path, schedule=False)


def test_youtube_job_without_a_title_is_refused(tmp_path, clip):
    path = worksheet(tmp_path, clip, platforms={"youtube": {"caption": "desc"}})
    with pytest.raises(ValueError, match="needs a title"):
        runner.load_worksheet(path, schedule=False)


def test_missing_clip_file_is_refused(tmp_path):
    path = worksheet(tmp_path, Path(tmp_path / "nope.mp4"))
    with pytest.raises(runner.WorksheetError, match="does not exist"):
        runner.load_worksheet(path, schedule=False)


def test_unknown_platform_is_refused(tmp_path, clip):
    path = worksheet(tmp_path, clip, platforms={"tiktok": {"caption": "x"}})
    with pytest.raises(runner.WorksheetError, match="unknown platform"):
        runner.load_worksheet(path, schedule=False)


def test_non_integer_niche_is_refused(tmp_path, clip):
    path = worksheet(tmp_path, clip, niche="finance")
    with pytest.raises(runner.WorksheetError, match="must be the integer niche"):
        runner.load_worksheet(path, schedule=False)


def test_worksheet_without_jobs_is_refused(tmp_path):
    path = tmp_path / "empty.json"
    path.write_text(json.dumps({"jobs": []}))
    with pytest.raises(runner.WorksheetError, match="no 'jobs' list"):
        runner.load_worksheet(path, schedule=False)


# --- Scheduling -------------------------------------------------------------


def test_posts_spread_across_the_window_rather_than_clustering():
    """SKILL.md Step 9: spread across the hour, not all at one instant."""
    times = runner.schedule_times(10, day=date(2026, 8, 3))

    assert len(times) == 10
    assert times[0].hour == 1 and times[0].minute == 0
    assert times[-1].hour == 2 and times[-1].minute == 0
    assert times == sorted(times), "monotonic"
    gaps = {round((b - a).total_seconds()) for a, b in zip(times, times[1:])}
    assert len(gaps) == 1, "evenly spaced"


def test_single_post_lands_at_the_window_start():
    times = runner.schedule_times(1, day=date(2026, 8, 3))
    assert times[0] == datetime(2026, 8, 3, 1, 0)


def test_no_posts_means_no_times():
    assert runner.schedule_times(0) == []


def test_scheduling_can_be_turned_off(tmp_path, clip):
    jobs = runner.load_worksheet(worksheet(tmp_path, clip), schedule=False)
    assert all(j.publish_at is None for j in jobs)

    scheduled = runner.load_worksheet(worksheet(tmp_path, clip), schedule=True)
    assert all(j.publish_at is not None for j in scheduled)


# --- Preflight --------------------------------------------------------------


def test_preflight_blocks_a_clip_already_claimed(tmp_path, clip, monkeypatch):
    monkeypatch.setenv("CR_OUTPUT_DIR", str(tmp_path / "out"))
    from autoupload import tracker

    jobs = runner.load_worksheet(worksheet(tmp_path, clip), schedule=False)
    tracker.claim("Test Campaign", "1.mp4", "instagram", account_used="trad.ingfinance",
                  caption="an instagram caption")

    problems = runner.preflight(jobs)
    assert any("claimed" in p for p in problems)


def test_preflight_blocks_youtube_when_the_location_setup_is_not_done(
    tmp_path, clip, monkeypatch
):
    """niches.md's 'YT location set?' column, enforced before a batch starts."""
    monkeypatch.setenv("CR_OUTPUT_DIR", str(tmp_path / "out"))
    from autoupload import profiles

    real = profiles.resolve_all()
    patched = [
        p.__class__(
            niche=p.niche.__class__(**{**p.niche.__dict__, "yt_location_set": False}),
            profile_dir=p.profile_dir,
            profile_name=p.profile_name,
            exact_name_match=p.exact_name_match,
        )
        for p in real
    ]
    monkeypatch.setattr(runner, "resolve_all", lambda: patched)

    jobs = runner.load_worksheet(worksheet(tmp_path, clip), schedule=False)
    problems = runner.preflight([j for j in jobs if j.platform == "youtube"])

    assert any("YT location set" in p for p in problems)


def test_preflight_is_clean_for_a_fresh_valid_batch(tmp_path, clip, monkeypatch):
    monkeypatch.setenv("CR_OUTPUT_DIR", str(tmp_path / "out"))
    jobs = runner.load_worksheet(worksheet(tmp_path, clip), schedule=False)
    assert runner.preflight(jobs) == []


# --- Dry run ----------------------------------------------------------------


def test_dry_run_claims_nothing_and_posts_nothing(tmp_path, clip, monkeypatch):
    monkeypatch.setenv("CR_OUTPUT_DIR", str(tmp_path / "out"))
    from autoupload import tracker

    jobs = runner.load_worksheet(worksheet(tmp_path, clip), schedule=False)
    report = runner.run(jobs, dry_run=True)

    assert report.summary()["posted"] == 0
    assert report.summary()["skipped"] == 2
    assert tracker.all_claims() == {}, "a dry run must not reserve anything"


def test_run_refuses_the_whole_batch_when_preflight_fails(tmp_path, clip, monkeypatch):
    """All-or-nothing: a half-startable batch does not start."""
    monkeypatch.setenv("CR_OUTPUT_DIR", str(tmp_path / "out"))
    from autoupload import tracker

    jobs = runner.load_worksheet(worksheet(tmp_path, clip), schedule=False)
    tracker.claim("Test Campaign", "1.mp4", "youtube", account_used="trading and finance clips",
                  caption="a youtube description")

    report = runner.run(jobs, dry_run=False)
    assert report.errors
    assert report.outcomes == []
