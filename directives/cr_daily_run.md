# Directive: Content Rewards Daily Run

The spine of a clipping day. Routes between the three stage directives, holds the
run's state, and enforces the one place the run must stop for a human.

Triggered when the user asks — "run today's clipping batch," "do the Content
Rewards run." There is no standing schedule unless the user sets one up
explicitly via the `schedule` skill.

## Goal

By end of run: up to 100 unique 30-second vertical clips generated, captioned,
assigned to niche-matched accounts, approved by the user in one pass, posted to
both Instagram and YouTube, and submitted to Content Rewards twice per clip. The
tracker has a row per post with a live link and a submission flag.

## Inputs

- `date` (optional) — defaults to today. Only matters for the tracker.
- `campaigns` (optional) — specific campaigns to work. Absent means discover.
- `resume` (optional) — a campaign name to pick back up. On resume, read the
  tracker first and continue from what it already records, not from step 1.

## Craft detail lives in SKILL.md, not here

`$CLIPPING_ROOT/.claude/skills/content-rewards-clipper/SKILL.md` remains the
authority on the judgment-heavy parts: hook formulas, caption safe zones, tone
and Fit selection, the sentence-boundary rule, VPN and Brave-profile mechanics.
These directives own the **routing and the checkable rules**; they deliberately
do not copy SKILL.md's prose, because two copies of a living document drift and
the wrong one gets read.

Read SKILL.md and `references/troubleshooting.md` at the start of every run.

## Tools

Layer 3 scripts, all under `execution/`:

- `cr_niches.py` — the account map (niche → IG, YT, Brave profile, deviceId, VPN)
- `cr_filter.py` — campaign qualification
- `cr_tracker.py` — the three dedup rules, quotas, run state
- `cr_clipforge.py` — clip generation with validated settings
- `cr_qa.py` — framing QA before review
- `cr_worksheet.py` — tracker + posting CSV → the `worksheet.json` `autoupload`
  consumes. Run it at the approval gate; nothing else bridges the two formats.
- `autoupload/` — unattended posting to the ten profiles (Step 9)
- `crweb/` — Content Rewards under Playwright: discover, join, brief, submit

Both browser packages run under Playwright, and the browser split is enforced by
the code rather than remembered: `crweb` only ever launches **Chrome**, where
Content Rewards lives; `autoupload` only ever launches **Brave**, where the ten
niche profiles live. Each needs its own browser fully closed before a run — the
SingletonLock covers a whole user-data-dir. Neither can run as a Modal webhook;
there is no browser there.

## Steps

1. `python execution/cr_tracker.py init`, then `today` for where the run stands.
   A resumed run starts here, not at discovery.
2. `python execution/cr_clipforge.py health` — fail fast if ClipForge is down.
3. Run **`cr_discover_and_join.md`** until you have qualifying, joined campaigns.
4. For each joined campaign, run **`cr_clip_campaign.md`**. Fully exhaust one
   campaign before discovering the next — the hit rate on discovery is low
   enough that a campaign which cleared vetting is worth mining out.
5. Check `cr_tracker.py today` against the 100-unique-clip target. Loop back to
   step 3 while under target and campaign supply remains.
6. Run **`cr_post_and_submit.md`** — which contains the approval gate. Posting
   itself runs through **`cr_autonomous_upload.md`** once the batch is approved;
   that directive is unattended by design, so the gate above it is the last
   human checkpoint in the day.
7. End-of-run cleanup, only once everything is posted and submitted:
   - `cr_tracker.py cleanup-ready` → delete those clip files. It returns
     `{campaign, clip_filename}` pairs, not bare filenames — delete from the
     named campaign's folder only.
   - empty `clipping-tool-main/downloads/` and `clipping-tool-main/clips/`
8. **Retro — a gate, not a good intention:**
   ```bash
   python execution/cr_retro.py audit
   ```
   Exit 4 means the loop is open and **the run is not done**. It checks three
   things: clips that never went live with no incident logged against them, a
   run that wrote tracker rows but updated no reference file, and whether the
   parsers still read the skill files. Record what it names, then re-run it
   until it exits 0:
   ```bash
   python execution/cr_retro.py add-disqualifier "<phrasing>" --why "<context>"
   python execution/cr_retro.py log-incident --title "..." --what "..." --error "..."
   ```
   `add-disqualifier` re-parses after writing and fails if `cr_filter` still
   cannot see the term — a note that lands where nothing reads it is not a
   learning. Anything solved mid-run still goes in `troubleshooting.md` by hand;
   the audit checks that file was touched, not what it says.

## Output

Posts live on 20 accounts, submissions on Content Rewards, and a tracker with a
complete row per post. Clips and ClipForge scratch folders are emptied.

## Edge cases

- **ClipForge down** — stop and say so. Everything downstream depends on it.
- **Under target with no campaigns left** — that is a fine outcome. Report the
  real number. Do not force off-niche content to fill a quota.
- **User does not approve the batch** — nothing posts. Re-render what they flag
  and show the batch again. Keep `downloads/` until they have actually posted;
  captions are burned into pixels, so a note about style needs the source back.
- **A step fails mid-run** — the tracker is the resume point. Record what
  happened before halting.

## Learnings

- Only 2 of ~28 campaigns vetted on a full discovery day cleared. Budget the day
  around discovery being the expensive part, not clipping.
- Never delete sources while a batch is awaiting approval. On 2026-07-31 that
  made 9 clips unfixable when the user asked for a subtitle-style change; the
  cached transcripts were not enough on their own.
- 2026-08-03: an approved batch stalled 10 days — 84 rows, 42 clips, never
  posted. Not a crash: Step 9 was handed to a manual prompt nobody ran, and
  nothing escalated the silence. Two fixes, both now in place. `autoupload/`
  removes the manual step it was waiting on, and `cr_retro.py audit` fails on
  clips left unposted with no incident logged, so the next stall surfaces on
  the same day rather than on the next person to read the tracker. **A batch is
  not done when it is approved — it is done when the rows carry live links.**
- Check a stalled batch for defects before re-queueing it; approval can predate
  a QA finding. The Coinbase clips were approved on 07-31 and only failed
  framing QA on 08-02, so "already approved" is not a reason to skip inspection.
