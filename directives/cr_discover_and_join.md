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
- Claude in Chrome — Content Rewards runs in **Chrome**, a separate browser from
  the 10 Brave niche profiles. `select_browser` to Chrome before this directive.

## Steps

1. Open `https://contentrewards.com/discover`. Already logged in — never log in
   yourself, never create an account, never enter a password.
2. **Pass 0, before opening anything.** From the card alone, drop:
   - agencies on `cr_filter.py terms` → `blocked_agencies` (ClipHaus and
     ClipLaunch are region-blocked; Propaganda bans AI tools agency-wide)
   - budget remaining (`total − spent`) below the floor, including `$X/$X`
   - an agency you have not joined before — test the join gate first, before
     spending any vetting effort on the brief
3. Order survivors by niche priority (`cr_niches.py list`). Use
   `cr_niches.py match "<campaign title + description>"` as a shortlist hint —
   it is advisory. The niche fit is a real judgment call and a keyword score
   cannot make it.
4. For each candidate, screen it on card data first:
   ```bash
   python execution/cr_filter.py screen candidate.json
   ```
   with `name`, `agency`, `rates` (per-platform CPM — check the **YouTube tier
   specifically**, a missing or low YT tier is the most common miss),
   `budget_total`, `budget_spent`, `platforms`. Exit code 2 means disqualified.
5. **Join** anything still standing (SKILL.md Step 2). Re-read the remaining
   budget immediately before clicking — popular campaigns drain fast.
   - One-click join: just do it.
   - An application: fill it out honestly about the real account that will post.
     Never inflate stats or misrepresent an account to pass a gate.
   - Queued for manual review: record it as pending and move on. Do not stall.
   - Only join campaigns that already cleared step 4. Joining is a real action
     on the user's account, not a way to reserve a borderline candidate.
6. **After joining**, extract the full brief — every linked Google Doc, PDF,
   pinned instruction, example caption, and the Resources section's **file
   names**. Save to `.tmp/briefs/<campaign>.txt`. Re-screen with the full text:
   ```bash
   python execution/cr_filter.py screen candidate_with_brief.json
   ```
   A watermark requirement has hidden in an asset filename before, with nothing
   in the requirement bullets.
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
