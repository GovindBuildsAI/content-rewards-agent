# Solving the autonomous upload problem

Proposal + working prototype. Nothing here is wired into the live pipeline.

Two deliverables, on different timescales:

- **[BRIDGE.md](BRIDGE.md)** — the picker fix. Ships tonight, no credentials, no
  permissions. Answers proposal B.
- **This document** — the destination. Replaces browser posting with the
  platforms' own APIs.

## The problem, stated precisely

Every stage of the Content Rewards run is already deterministic except one.
Discovery, filtering, clipping and QA are scripts. Submission is cheap. But
**Step 9 — posting — is 200 hand-driven browser actions a day**, and it is the
reason [cr_daily_run.md](../../directives/cr_daily_run.md) says the pipeline
"does not run as a Modal webhook."

100 clips × 2 platforms, each needing: a Brave profile switch by `deviceId`, a
logged-in identity check, a Proton VPN country confirmation, a file-picker
selection grouped by folder, an Instagram crop dialog set to **Original**, a
YouTube Studio upload, and a native scheduler set to the 1–2 AM IST window.

That shape produces a specific failure set, all of it recorded in the directives:
silent VPN drops, Instagram identity checkpoints (niche 7), positional browser
names drifting off the intended profile, the multi-select speed-up that turned
out to be per-folder not per-channel, and the default crop quietly chopping a
9:16 clip. None of these are avoidable by being more careful. They are the cost
of driving a UI built for one human posting one video.

## The finding that changes the answer

**The constraint that forced browser posting no longer exists.** SKILL.md was
written on 2026-07-21, against these facts:

| | When SKILL.md was written | Now |
|---|---|---|
| YouTube `videos.insert` | 1,600 quota units, from the shared 10,000/day pool → **6 uploads/day** | **1 unit, own bucket of 100 calls/day** |
| Instagram publish limit | widely reported as 25/24h/account | **100/24h/account** (Meta's own docs) |
| Instagram app review | assumed required | **not required** — Standard Access covers accounts you own |

`videos.insert` dropped to its own 100/day bucket in the December 2025 change.
At 6 uploads/day the API was useless for a 100-clip pipeline and a browser was
the only option. At 100/day it exactly meets the target.

On the Instagram side the blocker everyone assumes — a 2–6 week Meta App Review
for `instagram_content_publish` — **does not apply here**, because Advanced
Access is only needed for apps serving accounts the developer does not own.
These are the user's own ten accounts. Standard Access, no review, no wait.

So: the posting step can move from browser automation to the platforms' own
first-party APIs. That is not a workaround. It is the sanctioned path, and it is
a *compliance improvement* over driving ten fingerprinted browser profiles —
which is the thing both platforms' automation policies actually frown on.

## Architecture

Same 3 layers. Posting moves from Layer 2's hands into Layer 3.

```
approval gate (unchanged, still human)
        │
        ▼
  cr_publish_queue.py     one row per (clip, platform), written BEFORE any API call
        │
        ├── cr_youtube.py    resumable upload, privacyStatus=private + publishAt
        └── cr_instagram.py  container → poll → publish (needs a public media URL)
        │
        ▼
  tracker.csv + Content Rewards submission
```

### Why a queue and not a loop

The browser pipeline's resume point is `tracker.csv`, which records a post
*after* it happens. That works when a human is watching — they can see the
half-finished upload on screen. Unattended, the failure that must be survived is
dying **between "the platform accepted this" and "we wrote that down"**, and a
blind retry there double-posts to a real audience.

So [cr_publish_queue.py](cr_publish_queue.py) writes intent first, and makes
`UNIQUE (clip_filename, platform)` a database constraint rather than a
convention. That is the tracker's Rule 2 — one clip posts once per platform —
moved from prose into the storage engine, where a retry cannot argue with it.

Jobs left `in_flight` by a crash are **never auto-retried**. `recover()` surfaces
them, because from inside the process there is no way to know whether the
platform already acted, and guessing wrong is a double post.

18 safety properties are asserted in [test_queue.py](test_queue.py); all pass:

```
$ python3 test_queue.py
sqlite 3.50.2
ok    same clip cannot be queued twice for one platform (tracker Rule 2, enforced)
ok    a concurrent second runner claims nothing — no double upload
ok    after 3 attempts the job is abandoned, not retried forever
ok    a job left in_flight by a crash is surfaced, not silently retried
...
all queue safety properties hold
```

### A clip's identity is (campaign, filename) — found by running on real data

Every campaign numbers its clips `1.mp4, 2.mp4, …`. The live tracker therefore
holds a `1.mp4` on YouTube for **seven different campaigns** — seven unrelated
videos sharing a name. 18 (filename, platform) pairs are shared across campaigns
in the current 86-row tracker.

The queue originally keyed on `UNIQUE (clip_filename, platform)`, mirroring
[cr_tracker.py](../../execution/cr_tracker.py)'s Rule 2. Against real data that
is wrong in the worst possible direction for an unattended run: `enqueue` would
report "already queued" and **silently skip six campaigns' worth of posts**. The
constraint is now `UNIQUE (campaign, clip_filename, platform)`, with a
regression test built from the real collision.

**The same flaw is live in `cr_tracker.py` today** and is not mine to fix
silently — see "Bug found in existing code" below.

### Scheduling

YouTube schedules natively: `privacyStatus: private` + `publishAt`. Instagram
has **no** scheduled publishing, so the queue holds the job and a runner fires
`media_publish` at the right moment. `publish_after` is per-job, so the 1–2 AM
IST spread is data, not a manual action repeated 200 times.

One bug this design refuses rather than documents: a naive `publish_at` sent to
Google is read as UTC, a 5h30m error that silently misses the window on a
machine already set to IST. `cr_youtube.validate()` rejects a timestamp with no
offset.

### What each script refuses

Matching this repo's existing habit — an error, not a warning, for anything that
already shipped broken work:

| Refusal | Why |
|---|---|
| `publish_at` with no timezone | the 5h30m IST→UTC silent miss |
| `publish_at` in the past | publishes immediately, unreviewed |
| title >100 chars, or containing `<`/`>` | a 400 *after* the bytes uploaded, costing 1 of 100 daily calls |
| caption >2,200 chars or >30 hashtags | Instagram truncates or rejects |
| empty caption | publishes a bare post |
| duplicate (clip, platform) | double post |
| empty permalink on `mark_live` | submission would be junk |

## What this does not solve

Being straight about the boundary, because "autonomous" oversells it:

1. **Content Rewards submission still needs a browser.** There is no public
   submission API — it is a Whop-based platform and the documented flow is
   pasting the link into the web UI. But the shape changes a lot: one Chrome tab
   working from a list of live links the queue already recorded, instead of ten
   Brave profiles. It is also the one manual step where a mistake is cheap and
   correctable.
2. **The approval gate stays, and matters more.** After it, 200 irreversible
   public actions fire with nobody watching. The gate is what makes that
   acceptable. It should not be automated away — and QA has to be genuinely done
   before it, since there is no longer a human watching each upload.
3. **A one-time setup cost per account.** Ten OAuth consents for YouTube, ten
   Business/Creator conversions + token grants for Instagram. Browser work, once.
4. **A media host is new infrastructure.** Instagram *fetches* the video from a
   public URL; it will not take an upload from disk. Each clip needs a
   short-lived public URL. `host_clip()` is deliberately unimplemented — it is a
   bucket decision (R2 with a short TTL, or S3 with a lifecycle rule), not a
   code one.

## Risks, ranked

1. **YouTube's 100/day is per Cloud project, and the target is exactly 100.**
   Zero headroom; one retry pushes you over. Mitigate by requesting a quota
   increase, or running 90 and holding 10 back.
   **Do not create a second Cloud project to double the quota** — using multiple
   projects to circumvent a quota is a Terms violation, and the penalty would
   land on all ten channels at once. This is the single most tempting wrong move
   in the whole design.
2. **Instagram long-lived tokens expire after 60 days.** A lapsed token silently
   stops one niche. Needs a scheduled refresh plus a preflight that fails loudly
   — which is what `cr_instagram.py preflight` is for.
3. **Losing the browser loses the visual confirmation.** Compensate by making
   `cr_qa.py` genuinely blocking upstream, and by verifying after the fact:
   `cr_youtube.py verify` checks `uploadStatus == processed` and Shorts
   eligibility from duration, which is a better answer than eyeballing the
   Shorts badge.
4. **Accounts may be personal, not Business/Creator.** Free and instant to
   convert, but it must happen before any of this works. Unknown until checked.

## Bug found in existing code

Not part of this proposal, but it surfaced while testing against the real
tracker and it blocks the current browser pipeline too.

[cr_tracker.py](../../execution/cr_tracker.py) `check_clip()` matches on
`(clip_filename, platform)` and ignores `campaign`. Run against the real tracker:

```
Ouinex Podcast Clipping    1.mp4  ->  ok=False
    1.mp4 already went to YouTube via @niche10-Pop Cult entertainment on 2026-07-24
Big Bodegas Clipping       2.mp4  ->  ok=False
    2.mp4 already went to YouTube via @niche10-Pop Cult entertainment on 2026-07-24
```

Both are false. Those clips have never been posted for those campaigns; the row
it matched belongs to a different campaign, a different account, and a different
video. Because `append()` calls `check_clip()` and raises when it blocks,
`cr_tracker.py add` refuses legitimate rows for **every campaign after the first
one that used a given number** — which is every campaign on a multi-campaign day.

`cleanup_ready()` has the same shape: it groups by `clip_filename` alone, so
"both platforms submitted" can be satisfied by two rows from two different
campaigns, and the wrong file gets offered for deletion.

Suggested fix, matching what the queue now does:

```python
# check_clip(campaign, clip_filename, platform), and in cleanup_ready:
done.setdefault((row["campaign"], row["clip_filename"]), set())
```

Worth doing regardless of which upload design wins — it is a live blocker on the
existing flow, and the 86 rows currently in the tracker were written despite it.

## Migration path

Incremental, with the browser as the fallback at every stage.

- **Phase 0** — run both preflights; convert IG accounts; one YouTube OAuth
  consent. Nothing posts. *Answers: is this viable at all?*
- **Phase 1** — one niche, YouTube only, one clip, scheduled. Verify it lands as
  a Short. Everything else stays on the browser path.
- **Phase 2** — same niche, add Instagram. This is where the media host gets
  built and where the real unknowns are.
- **Phase 3** — all ten niches, full batch. Browser path retired for posting,
  kept documented for recovery.

Only after Phase 3 does the non-browser slice become webhook-able: the queue
runner is a Modal cron away from firing scheduled Instagram publishes without a
laptop open, which is the thing the current architecture explicitly cannot do.

`cr_stage.py` from the bridge is not thrown away at Phase 3 — one folder per
account is exactly the manifest the queue enqueues from, which is why it already
reads `--from-queue`.

## Files here

| File | Status |
|---|---|
| [cr_publish_queue.py](cr_publish_queue.py) | working, tested, no credentials needed |
| [test_queue.py](test_queue.py) | 18 assertions, all passing |
| [cr_youtube.py](cr_youtube.py) | complete; `preflight` and `validate` run now, upload needs OAuth |
| [cr_instagram.py](cr_instagram.py) | complete except `host_clip()`; `preflight` runs now |
| [cr_stage.py](cr_stage.py) | working, tested; the tonight fix, no permissions needed |
| [test_stage.py](test_stage.py) | 16 assertions against the real 2026-08-01 batch shape |
| [cr_picker.applescript](cr_picker.applescript) | hardened picker automation; compiles, guards tested |

## Open questions

1. Are the ten Instagram accounts already Business/Creator?
2. Is 90 posts/day acceptable, or should the YouTube quota increase be filed
   first? (The increase requires an audit form and takes time.)
3. Where should the media host live — Cloudflare R2, S3, or Modal?
4. Keep the per-profile VPN discipline for API posting? It is far less relevant
   when the identity is a token rather than a browser session, and dropping it
   removes a whole failure mode.

## Sources

- [YouTube Data API — quota costs](https://developers.google.com/youtube/v3/determine_quota_cost)
- [YouTube Data API — getting started](https://developers.google.com/youtube/v3/getting-started)
- [Instagram Platform — Content Publishing](https://developers.facebook.com/docs/instagram-platform/content-publishing)
- [Instagram API — Overview / access levels](https://developers.facebook.com/docs/instagram-platform/overview/)
- [Meta Advanced Access: which permissions need App Review](https://singhamandeep.com/what-is-meta-advanced-access/)
- [YouTube API limits 2026](https://www.getphyllo.com/post/youtube-api-limits-how-to-calculate-api-usage-cost-and-fix-exceeded-api-quota)
- [Whop clipping / Content Rewards submission flow](https://www.whopreviews.com/guides/whop-clipping)
