# Directive: Clip One Campaign

Turn one joined campaign's source footage into finished vertical clips. SKILL.md
Steps 3–5. Run this per campaign, and exhaust the campaign before moving on.

## Goal

Numbered clips in `~/Downloads/Content Rewards/<Campaign Name>/`, each 9:16,
~30s, carrying two text layers (a hook overlay and real ASR subtitles in a
trending preset), each one framing-checked, each source recorded in the tracker.

## Inputs

- `campaign` (required) — name, matching the tracker and folder name
- `brief_path` (required) — `.tmp/briefs/<campaign>.txt`, or the PDF itself
- `sources` (required) — the campaign's source video links/files
- `niche` (required) — the niche this campaign's content belongs to

## Tools

- `cr_tracker.py check-source` — the no-re-clip rule
- `cr_clipforge.py` — plan, fetch, generate, with settings validated
- `cr_qa.py` — framing screen

SKILL.md Step 4 holds the detail this directive does not repeat: Fit and Tone
selection, the hook formulas from `1,000 Viral Hooks (PBL)`, the safe-zone
geometry, the sentence-boundary rule, profanity censoring.

## Steps

1. **Read the brief in full.** Every time, even for a campaign clipped before —
   briefs change. Extract: caption wording rules, required hashtags, tags,
   disclosures, required audio, which platforms, and how submission works for
   this specific campaign. This read is what catches compliance rules; feeding
   the brief to ClipForge only biases moment selection and does not replace it.
2. **Download the source assets.** Dropbox/Drive links in the brief are ordinary
   public links — open and download. If the brief is a PDF, keep the file:
   ClipForge's requirements box takes it directly.
3. For each source, check it has not been used for this campaign already:
   ```bash
   python execution/cr_tracker.py check-source "<campaign>" "<source>"
   ```
   Dedup is tracked at the **source-video** level, not the sub-clip level,
   because ClipForge picks the moments and you cannot control which seconds
   repeat. Exit code 2 means pick another source.
4. **Check whether the source is already captioned.** Some approved-asset
   folders hold finished vertical edits with captions already burned into the
   pixels. If so, skip ClipForge's caption burn — a second track lands directly
   on top of the first and is never acceptable. If it is also already short,
   skip the render entirely and work from the source file for step 7 onward.
5. Plan the clip count from real duration, not a guess:
   ```bash
   python execution/cr_clipforge.py plan --file source.mp4
   ```
   (video minutes ÷ 1.5, e.g. a 20-minute video → 13 clips)
6. Generate. The caption style must be passed explicitly and must be a trending
   preset — `cr_clipforge.py` refuses `bold_white` and friends, because shipping
   the default got a whole batch rejected on 2026-07-25:
   ```bash
   python execution/cr_clipforge.py fetch "<url>"          # → download_id
   python execution/cr_clipforge.py generate \
       --download-id <id> --style raj_clean --duration <seconds> --fit crop
   ```
   Pick `--style` and `--fit` per clip, matching the moment's actual mood and
   framing — not one fixed choice per campaign. `--style` defaults to what the
   tone suggests; prefer a `position: bottom` preset unless you have confirmed
   from a real frame that the middle band is empty. B-roll is on by default.
7. Per clip, apply the two text layers and the finishing passes per SKILL.md
   Step 4: censored ASR subtitles, the hook overlay burned at y ≈ 12% of frame
   height with ClipForge's bundled ffmpeg, and an end boundary extended to a
   finished sentence. Pull a frame and confirm the hook is inside the safe zone
   and not clipped at the left/right edges — ArchivoBlack is wide, so equal
   character counts render at very different pixel widths.
8. **Framing QA — required before the batch is shown:**
   ```bash
   python execution/cr_qa.py "~/Downloads/Content Rewards/<Campaign>"/*.mp4
   ```
   Samples at 4 fps (1 fps steps over 0.25s dead zones) and flags windows where
   no plausible face sits inside the middle 60% of frame width. Open every
   contact sheet it writes and actually look. Expect false positives — a wide
   room shot with small visible people flags and is fine. Re-run after every
   re-render, including re-renders done for unrelated reasons.
9. Move clips into `~/Downloads/Content Rewards/<Campaign Name>/`, renamed
   numerically in generation order (`1.mp4`, `2.mp4`, …). Use them in that order
   when assigning to accounts.

## Output

Numbered, QA'd clips in the campaign folder, plus a note of which sources were
consumed. Tracker rows are written in `cr_post_and_submit.md`, once captions and
accounts exist — a row needs those columns to be checkable.

## Edge cases

- **ClipForge falls back to a static crop** — `face_track` silently degrades
  with a logged warning when `mediapipe` is missing. Activate the project venv;
  do not run under bare `python3`.
- **A brief wants compositing, custom music, watermarks, or specific pacing** —
  out of scope, per the Step 1 filter. Do not work around it here.
- **A clip has sparse or no speech** — sparse ASR subtitles are correct, not a
  bug. The hook layer carries the meaning. Never fabricate dialogue.
- **The sentence-completing footage belongs to an adjacent clip** — fall back to
  the nearest complete sentence that avoids the overlap, even if shorter.

## Learnings

- 2026-07-24: several presets (`hormozi_green`, `hormozi_yellow`, `alex_caps`,
  `beast_red`, `neon_pop`, `one_word_punch`) are `position: center`. On
  letterboxed footage that lands the subtitle on the subject. The user flagged
  it three times before it was caught. `cr_clipforge.py` warns on these.
- 2026-07-25: `bold_white` shipped on two campaigns and was rejected. That is
  now an error the script raises, not a rule to remember.
