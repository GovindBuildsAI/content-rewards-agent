"""Steps 2 and 6: join a campaign, then extract its full brief.

Joining is a real action on the user's account, so it is a dry run unless the
caller explicitly asks for `live=True` — the same posture as `autoupload post`.
The directive's rule is enforced here rather than trusted: *only join campaigns
that already cleared screening*, because joining is not a way to reserve a
borderline candidate.

Brief extraction runs AFTER joining because the full brief is usually gated
behind membership, and it deliberately captures Resources **file names** as
well as body text — a watermark requirement has hidden in an asset filename
with nothing in the requirement bullets.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from playwright.sync_api import Page

from .browser import assert_session_alive
from .selectors import TABLE
from .settings import BRIEF_DIR


class NotScreened(RuntimeError):
    """Refusing to join a campaign that has no passing cr_filter verdict."""


@dataclass
class JoinResult:
    campaign: str
    url: str
    status: str            # joined | pending | already | needs_application | dry_run
    live: bool
    detail: str = ""


@dataclass
class Brief:
    campaign: str
    url: str
    body: str = ""
    resource_links: list[str] = field(default_factory=list)
    resource_names: list[str] = field(default_factory=list)

    def as_text(self) -> str:
        parts = [f"# {self.campaign}", f"url: {self.url}", "", self.body.strip()]
        if self.resource_links or self.resource_names:
            parts += ["", "## Resources"]
            parts += [f"- {name}" for name in self.resource_names]
            parts += [f"- {link}" for link in self.resource_links]
        return "\n".join(parts).strip() + "\n"

    def save(self, campaign: str | None = None):
        BRIEF_DIR.mkdir(parents=True, exist_ok=True)
        safe = re.sub(r"[^\w\-. ]+", "_", campaign or self.campaign).strip()
        path = BRIEF_DIR / f"{safe}.txt"
        path.write_text(self.as_text())
        return path


def _assert_screened(verdict: dict | None, campaign: str) -> None:
    """The directive's step-4-before-step-5 rule, made mechanical."""
    if verdict is None:
        raise NotScreened(
            f"{campaign!r} has no cr_filter verdict. Screen it before joining — "
            f"joining is a real action on the user's account, not a way to "
            f"reserve a borderline candidate."
        )
    if not verdict.get("qualified"):
        failures = "; ".join(verdict.get("failures", [])) or "(no reason recorded)"
        raise NotScreened(
            f"{campaign!r} did not pass screening: {failures}. A campaign that "
            f"fails is disqualified — do not join it."
        )


def join(page: Page, *, url: str, campaign: str, verdict: dict | None,
         live: bool = False) -> JoinResult:
    """Join one campaign. Dry run unless `live`."""
    _assert_screened(verdict, campaign)

    page.goto(url, wait_until="domcontentloaded")
    assert_session_alive(page)

    # Already a member? Then there is nothing to click and nothing to report as
    # a change. Checked first so a re-run is idempotent.
    if TABLE.find(page, "campaign", "joined_indicator", timeout_ms=4000, required=False):
        return JoinResult(campaign, url, "already", live, "already a member")

    if TABLE.find(page, "campaign", "pending_indicator", timeout_ms=2500, required=False):
        return JoinResult(campaign, url, "pending", live, "application already under review")

    button = TABLE.find(page, "campaign", "join_button", timeout_ms=8000, required=False)
    if button is None:
        return JoinResult(
            campaign, url, "needs_application", live,
            "no join button found — this campaign may need an application filled "
            "in by hand, which stays a human decision",
        )

    if not live:
        return JoinResult(campaign, url, "dry_run", live, "join button present; not clicked")

    button.click()
    TABLE.maybe_click(page, "campaign", "join_confirm", timeout_ms=5000)
    page.wait_for_timeout(1500)

    if TABLE.find(page, "campaign", "joined_indicator", timeout_ms=8000, required=False):
        return JoinResult(campaign, url, "joined", live, "join confirmed on page")
    if TABLE.find(page, "campaign", "pending_indicator", timeout_ms=4000, required=False):
        return JoinResult(campaign, url, "pending", live, "queued for manual review")

    # Never report success we did not see. The directive's posting rule —
    # "never claim a post is scheduled without seeing it" — applies equally here.
    return JoinResult(
        campaign, url, "unconfirmed", live,
        "clicked join but saw neither a joined nor a pending indicator; check by hand",
    )


def extract_brief(page: Page, *, url: str, campaign: str) -> Brief:
    """Pull the full brief, including Resources file names."""
    page.goto(url, wait_until="domcontentloaded")
    assert_session_alive(page)

    brief = Brief(campaign=campaign, url=url)
    brief.body = TABLE.text_of(page, "campaign", "brief_body", timeout_ms=10000)

    # Every resource link, plus its visible label — the label is often the
    # asset's filename, which is where a watermark requirement has hidden.
    for selector in TABLE.candidates("campaign", "resource_link"):
        links = page.locator(selector)
        for index in range(links.count()):
            node = links.nth(index)
            try:
                href = node.get_attribute("href") or ""
                label = (node.inner_text() or "").strip()
            except Exception:
                continue
            if href and href not in brief.resource_links:
                brief.resource_links.append(href)
            if label and label not in brief.resource_names:
                brief.resource_names.append(label)

    return brief


def rescreen_with_brief(candidate: dict, brief: Brief) -> dict:
    """Re-run cr_filter with the full brief text and the asset filenames.

    The card-only screen is a cheap first pass. This is the one whose verdict
    decides whether the campaign is actually clippable.
    """
    import cr_filter

    enriched = dict(candidate)
    enriched["brief_text"] = brief.body
    enriched["asset_filenames"] = list(brief.resource_names)
    return cr_filter.screen(enriched)
