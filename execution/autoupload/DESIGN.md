# Why browser automation, and what it has to get right

Why `execution/autoupload/` is shaped the way it is. Verified 2026-08-02.
The repo README and `directives/cr_autonomous_upload.md` cover how to run it.

## The problem

The pipeline is deterministic everywhere except Step 9, which is ~200 hand-driven
UI interactions across 10 profiles: 100 Instagram Reels one at a time (each
needing the aspect ratio flipped to "Original" or the 9:16 gets chopped), 100
YouTube uploads grouped by *folder* not by channel, every post scheduled by hand,
a profile switch and an identity glance between each niche.

"Autonomous upload" means: **after the human approves the batch, nothing else
needs a human.** It does not mean removing the approval gate.

## What the platforms allow

Checked against primary docs, because two widely repeated numbers are stale.

**YouTube — quota is a non-issue; the audit is everything.**

`videos.insert` dropped from ~1600 units to ~100 on 2025-12-04, and since
2026-06-01 it has its own bucket: **100 uploads/day per project, 1 quota each**.
Any guide citing "6 uploads/day" predates that. 100/day is exactly the daily
target — comfortable, and also zero headroom, so one retry puts you over.

The real blocker is different:

> All videos uploaded via `videos.insert` from an **unverified API project** are
> restricted to private. **There is no appeal** — the fix is to re-upload via an
> audited client or the YouTube app/site.

A naive API integration doesn't fail loudly. It silently publishes 100 private
videos while Content Rewards pays on views. Lifting it needs a compliance audit:
free, weeks long, rejectable. **That is why YouTube is on the browser.**

**Instagram — the API is viable and is the better long-term answer.**

The Instagram Platform API (Instagram Login) publishes Reels without a Facebook
Page. App Review gates publishing to accounts you *don't* own; these are all the
user's own. Limit is 100 API posts/24h per account against a need of 10.

Two real conditions: accounts must be **Professional**, and Meta fetches the
video from a **public HTTPS URL** (the repo already deploys to Modal, so serve it
from there behind a short-lived token). No native scheduling — the window becomes
our scheduler's job.

So the honest end state is a hybrid: Instagram on the API, YouTube on the browser
until an audit clears. This build does both platforms on the browser because that
is what ships today with no account changes and no waiting, and the `Driver`
interface in `drivers/base.py` is what makes swapping Instagram later a
one-file change rather than a rewrite.

## Transport comparison

| | YouTube | Instagram |
|---|---|---|
| **Official API** | Blocked until audit. Silent failure mode makes "try it and see" dangerous | Best long-term: sanctioned, 10× headroom, no bot-detection surface |
| **Browser automation** | Best available now. No audit, native scheduling, existing sessions | Works, but IG detects automation and niche 7 has already hit a checkpoint |
| **Third-party** | Works day one, costs, adds a vendor + ToS surface | Same |

## Two findings from this machine

### Profile binding without `deviceId` — the good one

`niches.md` calls its `deviceId` column provisional and says positional names
drift. Neither is safe to automate against. But Brave's `Local State` maps each
profile *directory* to the name it was created under, and those match
`niches.md`'s profile column **exactly, all ten**:

```
niche 4 → "5- finance and trading" → Profile 5 → @trad.ingfinance
```

No deviceId, no identity glance. This removes the most fragile step in the
posting stage and is worth landing regardless of transport. `Default` is the
personal `anime` profile, claimed by no niche, and refused by name.

### The Proton VPN discrepancy — needs a decision

SKILL.md Step 9 describes a per-profile Proton extension, one fixed country per
niche, scoped so it "doesn't touch Content Rewards (Chrome) or ClipForge at all…
that's the point of doing it this way." `cr_post_and_submit.md` tells the operator
to verify it before every session.

**It is not installed.** Every niche profile has exactly one extension — Claude
(`fcoeoabgfenejglbffodgkkbkcdhcgfn`). What exists is
`/Applications/ProtonVPN.app`: system-wide, one country at a time, and it *does*
touch Content Rewards and ClipForge.

So the per-niche IP isolation the docs describe is not in effect; all 10 accounts
share one IP. Not something this build changed — but it means the "browser
automation preserves the per-profile VPN" argument is moot, there being no
per-profile VPN. If per-niche egress is wanted, Playwright takes a `proxy=` per
context, which makes the country a `niches.md` column that code reads instead of
a setting in ten browsers a human re-verifies.

## What the build has to get right

**1. Crash safety, or none of the rest matters.** `cr_tracker.append()` writes
its row after the post goes out. Unattended, a crash in that window makes
`check_clip` blind and the next run double-posts. Hence the claim protocol in
`autoupload/tracker.py`: claim before bytes leave, commit after the platform
confirms, and never blind-retry a claim that reached `uploading`. See README.

**2. The tracker decides, drivers act.** A driver never consults a rule and never
retries. The three hard rules stay in one place no matter how many transports
exist — which is what lets the Instagram driver be swapped for the API later
without re-auditing the safety properties.

**3. Selector drift is the running cost.** It is the price of not needing an
audit. Every selector is in `selectors.json` with ordered fallbacks, and
`resolve.py` reports when a run falls through to a backup — drift shows up as a
warning before it shows up as a broken batch.

**4. Never touch a credential.** Sessions come from the existing profiles. A
login wall or checkpoint aborts that profile and says so.

## Risks worth weighing

- **Audit rejection is plausible.** Bulk-uploading clipped third-party footage is
  not the central case audits wave through, even though the campaigns authorise
  the reposting. If rejected, the browser path is permanent, not transitional.
- **Volume is the detection surface, not the transport.** 10 posts/account/day is
  aggressive whether a human or a script does it. Automating doesn't create that
  exposure, but it makes the number easy to raise without thinking.
- **The approval gate must survive.** Unattended-*after*-approval is the goal.
  Unattended-*without*-approval would leave nothing between a bad batch and 200
  live posts; `post` requires a worksheet and will not generate one.

---

## Addendum, 2026-08-02: two bugs in the existing `cr_tracker.py`

Found by running the real `Coinbase Clipping` folder against a copy of the live
86-row tracker. Both affect the **current** pipeline, not just this build.

### Bug 1 — `clip_filename` is not a clip identity

`cr_clip_campaign.md` step 9 renames every campaign's clips numerically *in its
own folder*, so the live tracker contains `1.mp4` in **7 different campaigns**
(`2.mp4` in 7, `3.mp4` in 7, `4.mp4` in 6, `5.mp4` in 5…). `cr_tracker` keys on
the bare filename:

- **`check_clip("1.mp4", "instagram")` blocks every campaign after the first.**
  Clip #1 of every later campaign is locked out permanently. This is what
  refused the whole Coinbase batch — the collision was with `CoCo Jones x
  Clipfarm` from 2026-07-24.
- **`mark()` updates every matching row.** Measured: one
  `mark("1.mp4","instagram", live_link=…)` call wrote the same link into **7
  campaigns' rows**. Six of them would then carry a live link pointing at a
  different campaign's post.
- **`cleanup_ready()` groups by filename**, so it can report a clip as safe to
  delete on the strength of a different campaign's submissions.

Fix in this build: the natural key is `(campaign, clip_filename, platform)`
throughout, and row writes are campaign-scoped. `cr_tracker.append`/`mark` are
deliberately not used for row writes — `append` runs the filename-scoped
`check_clip` and would reject a legitimate row.

**Fixed upstream on merge.** `cr_tracker.check_clip` and `mark` now take a
campaign, `mark` refuses an ambiguous call instead of updating every matching
row, and `cleanup_ready` groups by (campaign, clip). `autoupload/tracker.py`
delegates to them rather than keeping a second implementation.

### Bug 2 — a tracker row is a plan, not a post

All 86 rows in the live tracker are `upload_status=not_posted` with no
`live_link`. The pipeline writes rows at caption/assignment time (Steps 6–7) and
marks them live afterwards, so **a row's existence does not mean a post
happened.** Any dedup check that treats "row exists" as "already posted" both
blocks legitimate work and hides real duplicates.

Fix in this build: a row blocks only if it carries a live link or a posted
status. A planned row is *adopted* — updated in place on commit rather than
duplicated — so the count stays at 86 rather than growing to 94.
