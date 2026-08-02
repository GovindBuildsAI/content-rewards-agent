"""The crash-safety properties. These are the tests that matter most.

Everything here is about one question: after an unclean stop, can the system be
talked into posting the same clip twice? The answer has to be no at every point
in the sequence, which is what each test pins down.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

EXECUTION = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(EXECUTION))


@pytest.fixture()
def store(tmp_path, monkeypatch):
    """Point the tracker at a throwaway directory, never the user's real one."""
    monkeypatch.setenv("CR_OUTPUT_DIR", str(tmp_path))
    monkeypatch.setenv("CR_CLIPS_PER_ACCOUNT_PER_DAY", "10")

    from autoupload import tracker as module

    import cr_tracker
    cr_tracker.init()
    # Nothing may leak between tests through the CSV or the claims sidecar.
    assert cr_tracker.rows() == []
    yield module


def _claim(store, clip="1.mp4", platform="instagram", **kwargs):
    return store.claim(
        kwargs.pop("campaign", "Test Campaign"), clip, platform,
        account_used=kwargs.pop("account_used", "trad.ingfinance"),
        caption=kwargs.pop("caption", f"a caption for {clip} on {platform}"),
        **kwargs,
    )


# --- The core property ------------------------------------------------------


def test_claim_makes_clip_taken_before_any_tracker_row_exists(store):
    """THE bug this design exists to prevent.

    A row-only check sees nothing and approves a repeat. is_taken must consult
    the claim as well, or an unattended crash double-posts.
    """
    _claim(store)

    assert store.check_clip("Test Campaign", "1.mp4", "instagram")["ok"] is True, (
        "precondition: the CSV genuinely has no row yet"
    )
    taken, reason = store.is_taken("Test Campaign", "1.mp4", "instagram")
    assert taken is True
    assert "claimed" in reason


def test_second_claim_on_same_clip_and_platform_is_refused(store):
    _claim(store)
    with pytest.raises(store.ClaimError, match="already claimed"):
        _claim(store)


def test_other_platform_is_still_free(store):
    _claim(store, platform="instagram")
    taken, _ = store.is_taken("Test Campaign", "1.mp4", "youtube")
    assert taken is False


# --- Commit -----------------------------------------------------------------


def test_commit_writes_the_row_and_drops_the_claim(store):
    import cr_tracker

    _claim(store)
    store.commit("Test Campaign", "1.mp4", "instagram", live_link="https://example.com/p/abc")

    rows = cr_tracker.rows()
    assert len(rows) == 1
    assert rows[0]["clip_filename"] == "1.mp4"
    assert rows[0]["live_link"] == "https://example.com/p/abc"
    assert store.all_claims() == {}

    taken, _ = store.is_taken("Test Campaign", "1.mp4", "instagram")
    assert taken is True, "still taken — now by the row rather than the claim"


def test_commit_without_a_claim_is_refused(store):
    with pytest.raises(store.ClaimError, match="never claimed"):
        store.commit("Test Campaign", "9.mp4", "instagram")


# --- Release ----------------------------------------------------------------


def test_release_frees_a_claim_that_never_started_uploading(store):
    _claim(store)
    assert store.release("Test Campaign", "1.mp4", "instagram") is True
    taken, _ = store.is_taken("Test Campaign", "1.mp4", "instagram")
    assert taken is False


def test_release_refuses_once_bytes_may_have_left(store):
    """The single most important refusal in the system."""
    _claim(store)
    store.set_state("Test Campaign", "1.mp4", "instagram", store.UPLOADING)

    with pytest.raises(store.ClaimError, match="bytes may have landed"):
        store.release("Test Campaign", "1.mp4", "instagram")

    # Still claimed, so nothing can re-post it in the meantime.
    taken, _ = store.is_taken("Test Campaign", "1.mp4", "instagram")
    assert taken is True

    assert store.release("Test Campaign", "1.mp4", "instagram", force=True) is True


# --- Rules enforced at claim time, not after the post -----------------------


def test_caption_reuse_is_refused_against_an_in_flight_claim(store):
    """A duplicate caption held only by another claim is not in the CSV yet."""
    _claim(store, clip="1.mp4", caption="the exact same words")
    with pytest.raises(store.ClaimError, match="already claimed"):
        _claim(store, clip="2.mp4", caption="the exact same words")


def test_caption_reuse_is_refused_against_a_committed_row(store):
    _claim(store, clip="1.mp4", caption="a distinctive sentence about markets")
    store.commit("Test Campaign", "1.mp4", "instagram")
    with pytest.raises(store.ClaimError):
        _claim(store, clip="2.mp4", caption="a distinctive sentence about markets")


def test_quota_counts_in_flight_claims(store, monkeypatch):
    monkeypatch.setenv("CR_CLIPS_PER_ACCOUNT_PER_DAY", "2")
    _claim(store, clip="1.mp4", caption="alpha caption one")
    _claim(store, clip="2.mp4", caption="beta caption two")

    with pytest.raises(store.ClaimError, match="cap reached"):
        _claim(store, clip="3.mp4", caption="gamma caption three")


# --- Reconcile --------------------------------------------------------------


def test_reconcile_auto_resolves_a_claim_whose_row_already_exists(store, monkeypatch):
    """Crash between writing the row and dropping the claim — the one safe case."""
    import cr_tracker

    _claim(store)
    store.set_state("Test Campaign", "1.mp4", "instagram", store.UPLOADING)
    cr_tracker.append({
        "clip_filename": "1.mp4", "campaign": "Test Campaign",
        "platform": "instagram", "account_used": "trad.ingfinance",
        "caption": "a caption for 1.mp4 on instagram", "upload_status": "live",
    })

    report = store.reconcile(limit_minutes=0)
    assert report["clean"] is True
    assert len(report["auto_resolved"]) == 1
    assert store.all_claims() == {}


def test_reconcile_never_auto_resolves_an_unconfirmed_upload(store):
    """No tracker row + bytes may have landed = a human looks. No guessing."""
    _claim(store)
    store.set_state("Test Campaign", "1.mp4", "instagram", store.UNCONFIRMED)

    report = store.reconcile(limit_minutes=0)
    assert report["clean"] is False
    assert len(report["needs_eyes"]) == 1
    assert "open the account" in report["needs_eyes"][0]["question"].lower()
    assert store.all_claims(), "the claim must survive so nothing reposts"


def test_fresh_claims_are_not_treated_as_stale(store):
    _claim(store)
    assert store.stale_claims(limit_minutes=30) == []


# --- Durability -------------------------------------------------------------


def test_claims_survive_a_process_restart(store):
    """The claims file is the record; in-memory state is not."""
    _claim(store)
    from importlib import reload

    reloaded = reload(store)
    taken, _ = reloaded.is_taken("Test Campaign", "1.mp4", "instagram")
    assert taken is True


def test_truncated_claims_file_refuses_rather_than_reading_as_empty(store):
    _claim(store)
    store.claims_path().write_text('{"1.mp4::instagram": {"clip_filenam')

    with pytest.raises(store.ClaimError, match="not valid JSON"):
        store.all_claims()


# --- Campaign-scoped clip identity ------------------------------------------
# Every campaign folder numbers its clips 1.mp4, 2.mp4, ... so the bare filename
# is not a clip identity. Measured against the live tracker on 2026-08-02:
# "1.mp4" appears in 7 different campaigns.


def test_same_filename_in_a_different_campaign_is_a_different_clip(store):
    """The bug that blocked the Coinbase batch: 1.mp4 exists in 7 campaigns."""
    _claim(store, campaign="CoCo Jones x Clipfarm", caption="coco caption")
    store.commit("CoCo Jones x Clipfarm", "1.mp4", "instagram",
                 live_link="https://instagram.com/reel/coco")

    taken, _ = store.is_taken("Coinbase Clipping", "1.mp4", "instagram")
    assert taken is False, "a different campaign's 1.mp4 must not be blocked"

    _claim(store, campaign="Coinbase Clipping", caption="coinbase caption")


def test_commit_updates_only_its_own_campaign_row(store):
    """cr_tracker.mark() writes into every campaign's matching row. This must not."""
    import cr_tracker

    for campaign in ("CoCo Jones x Clipfarm", "Coinbase Clipping", "Big Bodegas Clipping"):
        _claim(store, campaign=campaign, caption=f"a caption for {campaign}")
        store.commit(campaign, "1.mp4", "instagram",
                     live_link=f"https://example.com/{campaign[:4].lower()}")

    links = {r["campaign"]: r["live_link"] for r in cr_tracker.rows()}
    assert len(set(links.values())) == 3, f"each campaign kept its own link: {links}"


# --- Planned rows vs posted rows --------------------------------------------
# Every row in the live tracker is upload_status=not_posted with no live_link:
# the pipeline writes rows at caption/assignment time and marks them live later.


def test_a_planned_row_does_not_block_and_is_adopted(store):
    """A row written at caption time is intent, not a post."""
    import cr_tracker

    cr_tracker.append({
        "clip_filename": "1.mp4", "campaign": "Coinbase Clipping",
        "platform": "instagram", "account_used": "niche8-aihustlvault",
        "caption": "planned caption", "upload_status": "not_posted",
    })
    assert len(cr_tracker.rows()) == 1

    taken, reason = store.is_taken("Coinbase Clipping", "1.mp4", "instagram")
    assert taken is False
    assert "planned row" in reason

    store.claim("Coinbase Clipping", "1.mp4", "instagram",
                account_used="niche8-aihustlvault", caption="planned caption")
    store.commit("Coinbase Clipping", "1.mp4", "instagram",
                 live_link="https://instagram.com/reel/real")

    rows = cr_tracker.rows()
    assert len(rows) == 1, "the planned row was updated, not duplicated"
    assert rows[0]["live_link"] == "https://instagram.com/reel/real"
    assert rows[0]["upload_status"] == "live"


def test_a_posted_row_still_blocks(store):
    import cr_tracker

    cr_tracker.append({
        "clip_filename": "1.mp4", "campaign": "Coinbase Clipping",
        "platform": "instagram", "account_used": "niche8-aihustlvault",
        "caption": "already live", "upload_status": "live",
        "live_link": "https://instagram.com/reel/xyz",
    })
    taken, reason = store.is_taken("Coinbase Clipping", "1.mp4", "instagram")
    assert taken is True
    assert "already went to" in reason


def test_a_planned_rows_own_caption_does_not_collide_with_itself(store):
    """Re-claiming a planned row must not trip the never-reuse-a-caption rule."""
    import cr_tracker

    cr_tracker.append({
        "clip_filename": "1.mp4", "campaign": "Coinbase Clipping",
        "platform": "instagram", "account_used": "niche8-aihustlvault",
        "caption": "a very distinctive planned caption", "upload_status": "not_posted",
    })
    store.claim("Coinbase Clipping", "1.mp4", "instagram",
                account_used="niche8-aihustlvault",
                caption="a very distinctive planned caption")
