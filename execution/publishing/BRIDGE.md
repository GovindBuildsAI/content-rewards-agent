# The bridge: killing the picker clicks tonight

Response to proposal B (AppleScript on the file picker). Short version: B is
right that the picker is tonight's pain and right that it should be fixed in an
hour. It is aimed one layer too high, and its 20-line form is unsafe in this
specific pipeline. Both are fixable, and the fixed version is here.

## One correction first

B says it unblocks "the exact 2026-07-31 failure." It does not, because that is
not the picker incident. The repo records two separate ones:

| Date | Incident | Where |
|---|---|---|
| 2026-07-31 | sources deleted while a batch awaited approval → 9 clips unfixable when the user asked for a subtitle change | [cr_daily_run.md:87](../../directives/cr_daily_run.md#L87) |
| 2026-08-01 | "the multi-select speed-up is per *folder*, not per channel — that batch needed 8 selections across 5 channels, not 5" | [cr_post_and_submit.md:154](../../directives/cr_post_and_submit.md#L154) |

The picker problem is 2026-08-01. 2026-07-31 was premature cleanup of downloaded
footage, and no amount of keystroke automation touches it — that one is fixed by
not deleting sources until posts are live, which
[cr_daily_run.md](../../directives/cr_daily_run.md) already says in prose and
which the publish queue can enforce for real.

Worth being precise about, because it decides what "unblocks" means.

## Why the picker needs 84 clicks

From [cr_post_and_submit.md:91-93](../../directives/cr_post_and_submit.md#L91-L93):

> **Group the file list by folder before telling the user what to select** — the
> macOS picker selects within one directory, and niche sets routinely span two
> campaign folders.

That is the root cause, stated plainly in the directive. The picker is not
broken; it is being asked to select one set from two directories, which it has
never been able to do. B automates the workaround. The cheaper fix is to remove
the condition that requires a workaround.

## The fix: stage first, then automate what's left

[cr_stage.py](cr_stage.py) hardlinks each account's clips into one folder before
posting. Hardlinks, so it is instant, costs no disk, and the picker cannot tell
them from real files.

Measured against a reconstruction of the actual 2026-08-01 batch — 5 channels,
2 campaign folders, 3 of the channels spanning both:

```
$ python3 test_stage.py
fixture: 12 clips, 5 channels, 2 campaign folders

ok    fixture reproduces the incident: 8 selections across 5 channels
ok    staging would cut it to 5 — one per channel
ok    hardlinks used, not copies (['hardlink']) — no disk cost, no wait
ok    manifest maps back to the true clip_filename — tracker Rule 2 still matches
ok    one missing clip refuses the whole run — no half-staged folder that
      looks complete in the picker
...
staging holds: 8 picker selections -> 5, with tracker identity intact
```

**8 → 5 with no permissions, no keystroke injection, and nothing to time.** Then
[cr_picker.applescript](cr_picker.applescript) takes those 5 to 0. B's idea,
kept — it just has far less to do, and it does the thing AppleScript is actually
good at (one Go-to-Folder + Cmd+A per folder) instead of the thing it is bad at
(picking specific files out of a mixed directory, one at a time).

The two compose. Staging is what makes `select-all` a correct instruction; B's
script alone still has to name files individually, which is why its own writeup
concedes "still one-at-a-time."

## Confirmed against the real batch

Run on the actual `tracker.csv` and the real clips in
`~/Downloads/Content Rewards` ([real_case.py](real_case.py)), YouTube rows, 42
clips resolved to files on disk:

```
niche10-Pop Cult entertainment    2 folder(s)  <-- Big Bodegas + CoCo Jones
niche2-podcasts talkshows clips   2 folder(s)  <-- Trailblazers Geoff + Nicole
niche4-trading and finance clips  2 folder(s)  <-- Coinbase + Ouinex
niche5-Biz Hustle Vault           1 folder(s)
niche8-AI Hustle Vault            1 folder(s)

"selections_before": 8,
"selections_after": 5,
```

**8 across 5 channels — the 2026-08-01 number exactly**, arrived at from live
data rather than assumed. Staging took 0.07s for 42 clips, and total disk was
7.0G before and 7.0G after: hardlinks, no bytes copied. After `clean`, the four
Coinbase clips are byte-identical (`md5 d2a01d37…` unchanged), back to
`links=1`, same inodes.

It also handles a collision the synthetic fixture never produced. niche4's set
contains **two different videos both named `3.mp4`** — one from Coinbase, one
from Ouinex. Copying them into one folder would clobber; the order prefix keeps
them distinct and the manifest records which is which:

```
03_3.mp4     <- Ouinex Podcast Clipping  3.mp4
10_3.mp4     <- Coinbase Clipping        3.mp4
```

That same collision is what exposed the identity bug in the tracker and in the
publish queue — see "Bug found in existing code" in [DESIGN.md](DESIGN.md).

## The safety hole in the 20-line version

Synthetic keystrokes go wherever focus is. If the panel has not opened yet, or
the wrong browser is frontmost, `keystroke targetPath` types a filesystem path
into whatever does have focus.

At this exact point in the run, the windows that are open are: an Instagram
caption box, a YouTube Studio title field, and a Content Rewards submission form.
Typing `/Users/.../Coco Jones/3.mp4` into the second of those and hitting Return
publishes it. `delay 2` is the whole defence, and 2 seconds is wrong twice — a
cold panel takes longer, a warm one is ready in 200ms.

[cr_picker.applescript](cr_picker.applescript) fixes it by never typing until it
has confirmed the panel exists on the intended process:

- polls up to 15s for `sheet 1 of window 1 of process <name>` instead of `delay 2`
- takes the process name as an argument — Brave for the 10 niche profiles,
  Chrome for Content Rewards; guessing wrong is how keys land in the wrong app
- verifies the path exists first, so a typo cannot leave the panel on its
  previous directory with the previous selection intact
- fails loudly and types nothing if it cannot verify: *"no open panel appeared
  within 15s — nothing was typed. Take the keyboard."*

Compiles clean, and all three guards fire:

```
$ osacompile -o /dev/null cr_picker.applescript && echo compiles clean
compiles clean
$ osascript cr_picker.applescript "Brave Browser" "/no/such/folder" select-all
execution error: path does not exist: /no/such/folder
$ osascript cr_picker.applescript "Nonexistent App" "/tmp" select-all
execution error: process not running: Nonexistent App — check Brave vs Chrome
```

The one property that cannot be unit-tested is "nothing is typed before the panel
is confirmed" — that needs a real panel and Accessibility permission. Everything
guarding it is tested.

## What to run tonight

```bash
python3 cr_stage.py plan  --manifest jobs.json   # what it would do, no writes
python3 cr_stage.py build --manifest jobs.json   # one folder per account
python3 cr_stage.py verify                       # before posting
# ... post, using select-all per folder ...
python3 cr_stage.py clean                        # staging only; clips untouched
```

`cr_stage.py` needs no credentials, no permissions, and no new dependencies. It
is the part that is safe to merge first.

## Where this ends

Both of these are scaffolding. At Phase 3 of [DESIGN.md](DESIGN.md) there is no
picker, so `cr_picker.applescript` becomes dead code and should be deleted rather
than maintained.

`cr_stage.py` does not: one folder per account is exactly the manifest the
publish queue enqueues from, which is why it already reads `--from-queue`. It
starts as a picker workaround and ends as the batch's staging area. That is the
part worth merging on its own terms.

## Honest scorecard

| | B as proposed | This |
|---|---|---|
| Picker selections | 8 → 8 automated, one at a time | 8 → 5 → 0 |
| Accessibility permission | required | only for the last step; staging needs none |
| Can type into the wrong window | yes | no — verified target before any keystroke |
| Fixes 2026-08-01 | partially (automates the workaround) | yes (removes the cause) |
| Fixes 2026-07-31 | no (claimed) | no (not claimed) |
| Survives into the API design | no | yes — `--from-queue` |
| Effort | ~1 hour | ~2 hours, done |
