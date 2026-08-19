"""Step 10: submit live links on Content Rewards and flip the tracker.

Submission needs only a pasted URL, so unlike posting it has no upload problem —
it was manual purely because nothing drove the browser. This is the piece that
closes the loop: a clip is not done when it is posted, it is done when the
submission is recorded.

Three refusals, each one a bug this would otherwise reproduce:

  * a row with no live link is never submitted — there is nothing to submit, and
    a blank paste creates a junk submission that has to be undone by hand;
  * a row already flagged `submitted_to_CR` is skipped, not re-sent;
  * the tracker is only flipped after the page confirms. Never record a
    submission we did not see land, for the same reason the posting rules say
    never to claim a post is scheduled without seeing it.
"""

from __future__ import annotations

import sys
import time
from dataclasses import dataclass, field

from playwright.sync_api import Page

from .browser import assert_session_alive
from .selectors import TABLE
from .settings import BASE_URL, EXECUTION, INTER_ACTION_DELAY_S

if str(EXECUTION) not in sys.path:
    sys.path.insert(0, str(EXECUTION))

import cr_tracker  # noqa: E402

TRUTHY = ("yes", "true", "1")


@dataclass
class SubmitOutcome:
    campaign: str
    clip: str
    platform: str
    live_link: str
    status: str          # submitted | skipped | dry_run | failed
    detail: str = ""


@dataclass
class SubmitReport:
    outcomes: list[SubmitOutcome] = field(default_factory=list)
    live: bool = False

    def counts(self) -> dict[str, int]:
        out: dict[str, int] = {}
        for outcome in self.outcomes:
            out[outcome.status] = out.get(outcome.status, 0) + 1
        return out


def submittable_rows() -> list[dict]:
    """Rows that have a live link and are not yet submitted.

    Reads the tracker rather than a worksheet: the tracker is the source of
    truth on what actually went live, and a worksheet is only ever a plan.
    """
    out = []
    for row in cr_tracker.rows():
        if not row["live_link"].strip():
            continue
        if row["submitted_to_CR"].strip().lower() in TRUTHY:
            continue
        out.append(row)
    return out


def _campaign_submit_url(campaign_urls: dict[str, str], campaign: str) -> str:
    url = campaign_urls.get(campaign, "")
    if url:
        return url
    # Without a mapped URL the run cannot know where this campaign's form is.
    raise KeyError(
        f"No Content Rewards URL known for campaign {campaign!r}. Pass one via "
        f"--campaign-url '{campaign}=https://...' — guessing a submission URL "
        f"risks posting a link into the wrong campaign's form."
    )


def submit_one(page: Page, row: dict, *, url: str, live: bool) -> SubmitOutcome:
    """Submit a single live link. Dry run unless `live`."""
    base = SubmitOutcome(
        campaign=row["campaign"],
        clip=row["clip_filename"],
        platform=row["platform"],
        live_link=row["live_link"].strip(),
        status="dry_run",
    )

    if not base.live_link:
        base.status = "skipped"
        base.detail = "no live link on the row"
        return base

    page.goto(url, wait_until="domcontentloaded")
    assert_session_alive(page)

    TABLE.maybe_click(page, "submit", "new_submission", timeout_ms=6000)

    field_locator = TABLE.find(page, "submit", "link_input", timeout_ms=10000, required=False)
    if field_locator is None:
        base.status = "failed"
        base.detail = "no submission link field found on the page"
        return base

    if not live:
        base.detail = "form reached and link field found; nothing submitted"
        return base

    field_locator.click()
    field_locator.press("ControlOrMeta+a")
    field_locator.press("Delete")
    field_locator.type(base.live_link, delay=8)

    TABLE.click(page, "submit", "submit_button")
    page.wait_for_timeout(1500)

    error = TABLE.find(page, "submit", "submit_error", timeout_ms=3000, required=False)
    if error is not None:
        base.status = "failed"
        try:
            base.detail = (error.inner_text() or "").strip()[:200]
        except Exception:
            base.detail = "submission error shown on page"
        return base

    confirmed = TABLE.find(page, "submit", "submit_confirm", timeout_ms=10000, required=False)
    if confirmed is None:
        base.status = "failed"
        base.detail = (
            "no confirmation appeared — NOT recording this as submitted. Check "
            "by hand before re-running, so a successful submission is not sent twice."
        )
        return base

    # Only now is it true.
    cr_tracker.mark(
        row["clip_filename"],
        row["platform"],
        submitted=True,
        campaign=row["campaign"],
    )
    base.status = "submitted"
    base.detail = "confirmed on page and recorded in the tracker"
    return base


def run(page: Page, *, campaign_urls: dict[str, str], live: bool = False,
        limit: int | None = None) -> SubmitReport:
    """Submit every eligible row. Dry run unless `live`."""
    report = SubmitReport(live=live)
    rows = submittable_rows()
    if limit is not None:
        rows = rows[:limit]

    for index, row in enumerate(rows):
        try:
            url = _campaign_submit_url(campaign_urls, row["campaign"])
        except KeyError as error:
            report.outcomes.append(
                SubmitOutcome(
                    campaign=row["campaign"], clip=row["clip_filename"],
                    platform=row["platform"], live_link=row["live_link"].strip(),
                    status="skipped", detail=str(error),
                )
            )
            continue

        report.outcomes.append(submit_one(page, row, url=url, live=live))

        if live and index < len(rows) - 1:
            time.sleep(INTER_ACTION_DELAY_S)

    return report
