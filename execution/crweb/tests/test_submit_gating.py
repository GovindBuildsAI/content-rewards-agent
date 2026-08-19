"""The rules that decide what gets submitted, tested without a browser.

The harness proves the page interaction. These prove the gating around it — the
part that decides whether a row is eligible at all, which is where a bug means
either a double submission or a silently skipped payout.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

EXECUTION = Path(__file__).resolve().parents[2]
if str(EXECUTION) not in sys.path:
    sys.path.insert(0, str(EXECUTION))

from crweb import submit as submit_mod  # noqa: E402


def make_row(**over):
    row = {
        "clip_filename": "1.mp4",
        "campaign": "Some Campaign",
        "platform": "Instagram",
        "live_link": "https://instagram.com/reel/abc/",
        "submitted_to_CR": "false",
        "upload_status": "posted",
    }
    row.update(over)
    return row


@pytest.fixture
def rows(monkeypatch):
    """Patch cr_tracker.rows() so no test reads the user's real tracker."""
    store: list[dict] = []
    monkeypatch.setattr(submit_mod.cr_tracker, "rows", lambda: list(store))
    return store


def test_a_row_with_a_live_link_is_submittable(rows):
    rows.append(make_row())
    assert len(submit_mod.submittable_rows()) == 1


def test_a_row_with_no_live_link_is_never_submittable(rows):
    """There is nothing to submit; a blank paste creates junk to undo by hand."""
    rows.append(make_row(live_link=""))
    rows.append(make_row(live_link="   "))
    assert submit_mod.submittable_rows() == []


@pytest.mark.parametrize("flag", ["yes", "true", "1", "TRUE", "Yes"])
def test_an_already_submitted_row_is_skipped_in_every_spelling(rows, flag):
    """The tracker has carried all of these; matching only 'true' double-submits."""
    rows.append(make_row(submitted_to_CR=flag))
    assert submit_mod.submittable_rows() == []


def test_a_planned_row_is_not_submittable(rows):
    """A tracker row is a PLAN, not a post — no live link means it never went up."""
    rows.append(make_row(live_link="", upload_status="not_posted"))
    assert submit_mod.submittable_rows() == []


def test_submit_refuses_a_campaign_with_no_known_url():
    """Guessing a submission URL risks pasting into the wrong campaign's form."""
    with pytest.raises(KeyError) as error:
        submit_mod._campaign_submit_url({}, "Unmapped Campaign")
    assert "Unmapped Campaign" in str(error.value)


def test_submit_uses_the_mapped_url_when_present():
    urls = {"Mapped": "https://contentrewards.com/campaign/7"}
    assert submit_mod._campaign_submit_url(urls, "Mapped") == urls["Mapped"]


def test_run_skips_unmapped_campaigns_instead_of_guessing(rows, monkeypatch):
    """One unmapped campaign must not abort the rest of the batch."""
    rows.append(make_row(campaign="Mapped"))
    rows.append(make_row(campaign="Unmapped", clip_filename="2.mp4"))

    monkeypatch.setattr(
        submit_mod, "submit_one",
        lambda page, row, url, live: submit_mod.SubmitOutcome(
            row["campaign"], row["clip_filename"], row["platform"],
            row["live_link"], "submitted",
        ),
    )

    report = submit_mod.run(
        page=None,
        campaign_urls={"Mapped": "https://contentrewards.com/campaign/7"},
        live=False,
    )
    counts = report.counts()
    assert counts.get("submitted") == 1
    assert counts.get("skipped") == 1
