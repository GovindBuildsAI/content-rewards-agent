# Directive: Discover and Join Campaigns

Find campaigns worth clipping on contentrewards.com and join them. SKILL.md
Steps 1–2. This is the expensive, low-hit-rate part of the day — the ordering
below exists to fail cheap candidates before paying to read their briefs.

## Goal

A list of joined (or pending-approval) campaigns that passed every filter, each
with its brief text saved to `.tmp/` and a `cr_filter.py` verdict on record.

## Inputs

- `limit` (optional) — how many qualifying campaigns to find before stopping.
  Absent means keep going until the daily clip target is reachable.
- `niche_priority` (optional) — override the default order from `cr_niches.py`.

## Tools

- `cr_filter.py` — the numeric floors and the disqualifier scan
- `cr_niches.py` — which niches to prioritise and whether one matches
- `cr_tracker.py` — campaigns already worked
- `crweb/` — drives Content Rewards under Playwright. Content Rewards runs in
  **Chrome**, a separate browser from the 10 Brave niche profiles, and that
  separation is enforced by the package rather than remembered: `crweb` only
  ever launches Chrome, `autoupload` only ever launches Brave.

  **All of Chrome must be closed** — the SingletonLock covers the whole
  user-data-dir. `python -m crweb.cli doctor` checks that and everything else
  before a run starts.

## Steps

1. Read the feed and screen every card in one pass. Read-only — it joins
   nothing, so it needs no `--live`:
   ```bash
   cd execution
   python -m crweb.cli discover --screen
   ```
   Already logged in — never log in yourself, never create an account, never
   enter a password. A login wall aborts the run; it is never something to fill
   in. Output is a candidates JSON under `.tmp/crweb/candidates/`, split into
   `qualified` and `rejected` with a `cr_filter` verdict on each.
2. **Pass 0 happens inside that command**, on the card alone, before any brief
   is opened. `cr_filter` drops:
   - agencies on `cr_filter.py terms` → `blocked_agencies` (ClipHaus and
     ClipLaunch are region-blocked; Propaganda bans AI tools agency-wide)
   - budget remaining (`total − spent`) below the floor, including `$X/$X`

   Still yours to judge: an agency you have not joined before — test the join
   gate first, before spending vetting effort on the brief.
3. Order survivors by niche priority (`cr_niches.py list`). Use
   `cr_niches.py match "<campaign title + description>"` as a shortlist hint —
   it is advisory. The niche fit is a real judgment call and a keyword score
   cannot make it.
4. Read the verdicts. Two parsing rules worth knowing, because they decide what
   reaches you:
   - budgets are read as **spent-of-total**, so `$5,000/$5,000` is drained;
   - a CPM is only attributed to a platform named in the same segment. An
     unlabelled rate, or one rate naming two platforms, is recorded as **no
     tier** rather than guessed. A missing YouTube tier is the most common miss
     on this site, and an absent tier fails loudly where a guessed one does not.
5. **Join** anything still standing (SKILL.md Step 2). Dry-run first, then commit:
   ```bash
   python -m crweb.cli join --url <url> --campaign "<name>" \
       --candidates .tmp/crweb/candidates/candidates_<date>.json
   python -m crweb.cli join ... --live
   ```
   `join` **refuses** a campaign that has no passing verdict in that candidates
   file — the "only join what cleared screening" rule is enforced, not trusted,
   because joining is a real action on the user's account and not a way to
   reserve a borderline candidate. Re-read the remaining budget immediately
   before committing; popular campaigns drain fast.
   - One-click join: `--live` does it and waits for the confirmation.
   - Already joined / queued for review: reported as `already` or `pending`, so
     a re-run is idempotent. Record a pending one and move on. Do not stall.
   - `needs_application`: no join button, so the campaign wants an application.
     That stays yours — fill it out honestly about the real account that will
     post, and never inflate stats or misrepresent an account to pass a gate.
   - `unconfirmed` means it clicked but saw no confirmation. Check by hand. It
     will not claim a join it did not see.
6. **After joining**, extract the full brief and re-screen against it:
   ```bash
   python -m crweb.cli brief --url <url> --campaign "<name>" \
       --candidates .tmp/crweb/candidates/candidates_<date>.json
   ```
   Saves to `.tmp/briefs/<campaign>.txt` and re-runs `cr_filter` with the body
   text **and the Resources file names**. A watermark requirement has hidden in
   an asset filename before, with nothing in the requirement bullets, so the
   filenames are collected deliberately — not as a side effect.

   Linked Google Docs and PDFs are captured as links; open anything the brief
   leans on that the extractor could only record the URL of.
7. Answer `manual_checks` from that output explicitly — out loud, one by one.
   The scan cannot make those calls: adult/NSFW content, account-eligibility
   wording, overlay-vs-compositing, whether the sources have spoken dialogue at
   all. If the campaign is Personal-brand + a named clipping agency + a
   multi-page rules doc, read that doc's "Never Do" section before anything else.
8. A campaign that fails only after joining is still disqualified — do not clip
   for it. Log the surprise in `references/troubleshooting.md` so discovery
   catches it earlier next time.

## Output

Per qualifying campaign: name, agency, niche, per-platform CPM, remaining
budget, join status, source-asset links, and the brief at `.tmp/briefs/`.
Nothing is written to the tracker until clips exist.

## Edge cases

- **Sources are Dropbox/Drive links** — ordinary public links in the brief; open
  and download them. If one asks you to sign in or request access, stop and ask
  the user.
- **A disqualifier phrasing not on the list** — add it to
  `references/disqualifiers.md` before the run's retro is done. `cr_filter.py`
  reads that file live, so the next run gets the fix for free. This is required,
  not optional.
- **Campaign requires a topic narrower than any niche account's branding** — ask
  the user. That answer can invalidate the campaign (it killed Kill Streak).
- **Sources have no spoken dialogue** — not an automatic disqualifier, but the
  ASR caption layer goes inert, leaving crop + hook only. Flag it to the user as
  a fit problem before committing the day to it.

## Learnings

- 2026-07-26: ~28 campaigns vetted, every one failed, several only after a full
  brief read that a Pass-0 check would have preempted. Hence the ordering above.
- Per-platform rates matter more than a headline CPM. Campaigns advertise an
  attractive Instagram rate and carry no YouTube tier at all.
