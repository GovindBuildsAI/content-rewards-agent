# Directive: Autonomous Upload

Post an approved batch to all 10 niches without a human driving the browser.
Replaces the hand-driven half of `cr_post_and_submit.md` Step 9. Everything
before the approval gate, and Step 10 submission after it, are unchanged.

## Goal

Every clip in the approved worksheet is live (or natively scheduled) on its
niche's Instagram page and YouTube channel, with a tracker row per post, and
zero clips posted twice. A run that dies halfway leaves claims, never silent
gaps — so the next run resumes instead of double-posting.

## Inputs

- `worksheet` (required) — the JSON the user approved at the Step 8 gate. One
  entry per clip: `clip`, `niche`, `campaign`, `source_video`, and a `platforms`
  block carrying the caption (and, for YouTube, the title).
  **Accounts are not in the worksheet.** They come from `niches.md` via the
  niche number, so a worksheet cannot address the wrong account.
- `--live` (required to post) — without it, `post` is a dry run.

## Tools

Run from `execution/` so the package is importable:

- `python -m autoupload.cli doctor` — every precondition, checked cheaply
- `python -m autoupload.cli plan <worksheet>` — expand + preflight, post nothing
- `python -m autoupload.cli post <worksheet> --live` — the real thing
- `python -m autoupload.cli claims | reconcile | release` — run state
- `python execution/cr_qa.py` — unchanged, still required before the gate

## Steps

1. **The approval gate happens first and is not part of this directive.** Show
   the batch per `cr_post_and_submit.md` Step 8 and wait for explicit approval.
   Nothing below runs before that.
2. `doctor`. Every check must pass. The one that fails most often is "Brave is
   closed" — Chromium's SingletonLock covers the whole user-data-dir, so a single
   open Brave window blocks all ten profiles.
3. `plan <worksheet>`. Read the account column out loud against the niche. This
   is the last cheap moment to catch a clip pointed at the wrong niche.
4. `post <worksheet> --live`. It opens one profile at a time, YouTube first per
   niche so Studio processes in the background while Instagram is worked.
5. Read the run report at `.tmp/autoupload/runs/<run_id>/report.json`. Three things to check:
   - `claims_left_for_reconcile` — must be 0. Anything else means an upload's
     outcome is genuinely unknown; go to step 6.
   - `selector_drift.fell_through` — non-empty means a platform UI moved and a
     backup selector is carrying the run. Fix `selectors.json` before it becomes
     a broken batch.
   - per-job `warnings` — Instagram never returns a permalink, so `live_link` is
     empty and must be filled from the profile grid before Step 10.
6. If anything was left for reconcile: `reconcile`, then **open the account and
   look**. Never re-run the batch to "fix" it — that is the double-post.
7. Verify Shorts classification on each channel's Content page. SKILL.md is
   explicit that this is verified, not assumed.
8. Hand back to `cr_post_and_submit.md` Step 10 for Content Rewards submission.

## Output

Live/scheduled posts, one tracker row per post, and a run report under
`.tmp/autoupload/runs/` with screenshots and page HTML for anything that failed.

## Edge cases

- **A login wall or an IG checkpoint** — the run aborts that profile and says so.
  It will never enter a credential. Clear it by hand in Brave; niche 7 has hit a
  "Confirm you're human" checkpoint before, see `browser-recovery.md`.
- **`YT location set?` unticked** — preflight blocks that niche's YouTube jobs.
  Do the one-time US location setup on the YouTube home page first, *then*
  Studio, then tick the column.
- **A selector times out** — the error names the file and every candidate tried.
  Fix `execution/autoupload/selectors.json`; it is externalised so this is a
  one-line edit.
- **The whole batch fails preflight** — nothing is claimed and nothing posts.
  That is intended: a half-startable batch does not start.
- **A claim is stuck in `uploading`/`unconfirmed`** — that is the design working.
  `release --force` only after looking at the account.

## What this does NOT change

The approval gate, the three dedup rules, the QA screen, the niche-match rule,
and Step 10 submission. It replaces the clicking, not the judgment.

## Learnings

- 2026-08-02: `page.locator(sel).first` picks in DOM order, not visibility. A
  multi-step dialog that keeps its earlier "Next" in the DOM resolves to the
  hidden one and times out. All lookups now filter `>> visible=true` first.
  Caught by the offline harness before it could reach a live run.
- 2026-08-02: `clip_filename` alone is not a clip identity — every campaign
  folder numbers clips `1.mp4`, `2.mp4`, … and the live tracker has `1.mp4` in 7
  campaigns. `cr_tracker.check_clip` blocked the entire Coinbase batch on a
  collision with CoCo Jones, and one `cr_tracker.mark()` call writes the same
  live link into all 7 campaigns' rows. This directive's tooling keys on
  `(campaign, clip, platform)`, and `cr_tracker.py` was fixed to match on merge:
  `check_clip`/`mark` take a campaign, and `mark` refuses an ambiguous call
  rather than updating every campaign's row.
- 2026-08-02: tracker rows are written at caption time and are `not_posted`
  until marked. A row is a plan, not a post — only a live link or a posted
  status blocks, and a planned row is updated in place rather than duplicated.
- 2026-08-02: the per-profile Proton VPN extension described in SKILL.md Step 9
  is not installed on any niche profile — only `/Applications/ProtonVPN.app`,
  which is system-wide and cannot give ten niches ten countries at once. Per-niche
  egress is currently not in effect. Playwright takes a per-context `proxy=`,
  which would make the country a `niches.md` column instead of a browser setting.
