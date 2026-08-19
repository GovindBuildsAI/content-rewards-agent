# Clipping Workflows

A 3-layer agentic system. Directives say what to do, the agent decides how to
route, Python scripts do the work. See `CLAUDE.md` for the operating model.

## Attribution

The 3-layer operating model this project is built on — the `directives/` +
orchestration + `execution/` split, and the agent-instruction file mirrored as
`CLAUDE.md` / `AGENTS.md` / `GEMINI.md` — comes from a third-party template and
is not my own work. The Modal webhook harness (`execution/modal_webhook.py`,
`webhooks.json`) came with it.

What is mine is everything built on top: the directives, the execution tools,
and the pipeline logic described below. The Content Rewards clipping, posting
and submission pipeline is original.

```
directives/     Layer 1 — SOPs in Markdown (what to do)
                the agent — Layer 2 — routing, error handling (decisions)
execution/      Layer 3 — deterministic Python (doing the work)
.tmp/           intermediates only; safe to delete, always regenerated
```

## Setup

```bash
pip install -r requirements.txt
cp .env.example .env      # then fill in the values you need
```

You only need the credentials for the tools you actually use. `ANTHROPIC_API_KEY`
is required for anything that runs a directive.

For Google Sheets, pick one:

- **Cloud** — paste a service-account JSON into `GOOGLE_SERVICE_ACCOUNT_JSON`
  (one line), and share the target sheets with that service account's email.
- **Local** — drop OAuth client credentials at `credentials.json`. The first
  run opens a browser and writes `token.json`.

Both files are gitignored.

## Running a directive locally

```bash
python execution/runner.py health-check '{"to": "you@example.com"}'
```

This is the real thing, not a dry run — it sends real email and writes real
rows. Test against your own address and a throwaway sheet first.

## Deploying webhooks

```bash
modal secret create agentic-env --from-dotenv .env    # add --force to update
modal deploy execution/modal_webhook.py
```

Modal prints the three URLs. They follow the pattern
`https://{your-workspace}--claude-orchestrator-{function}.modal.run` — substitute
your own Modal workspace after the first deploy.

```bash
# list registered webhooks
curl "https://{workspace}--claude-orchestrator-list-webhooks.modal.run"

# check email delivery works
curl "https://{workspace}--claude-orchestrator-test-email.modal.run?to=you@example.com"

# run a directive with a payload
curl -X POST "https://{workspace}--claude-orchestrator-directive.modal.run/?slug=health-check" \
  -H "X-Webhook-Token: $WEBHOOK_SECRET" \
  -H "Content-Type: application/json" \
  -d '{"to": "you@example.com"}'
```

Set `WEBHOOK_SECRET` before the URL is public. While it is empty, auth is
disabled and anyone with the URL can trigger runs that spend API credits.

## Adding a webhook

Read `directives/add_webhook.md`. Short version: write the directive from
`directives/_template.md`, register it in `execution/webhooks.json` with the
fewest tools that can do the job, test locally, then deploy.

## Available tools

Defined in the `TOOLS` dict in `execution/runner.py`, each a thin wrapper over
a standalone script:

| Tool | Script | Notes |
|---|---|---|
| `send_email` | `execution/send_email.py` | Resend if `RESEND_API_KEY` is set, else SMTP |
| `read_sheet` | `execution/sheets.py` | Returns rows; short rows are not padded |
| `update_sheet` | `execution/sheets.py` | Overwrites a range |
| `append_sheet` | `execution/sheets.py` | Appends below existing data |

Every script also runs standalone from the CLI, so you can test the
deterministic layer without spending model tokens:

```bash
python execution/send_email.py --to you@example.com
python execution/sheets.py read <spreadsheet_id> "Sheet1!A1:D10"
python execution/slack.py "test message"
```

A webhook can only reach the tools listed in its `webhooks.json` entry. That
list is the security boundary — grant the minimum.

## The Content Rewards clipping pipeline

The daily clipping run — discover campaigns, join, clip, caption, post, submit —
ported into this framework from the `content-rewards-clipper` skill.

```
directives/cr_daily_run.md          spine: routes the stages, holds run state
directives/cr_discover_and_join.md  Steps 1-2: discover, vet, join
directives/cr_clip_campaign.md      Steps 3-5: brief, download, clip, QA
directives/cr_post_and_submit.md    Steps 6-10: caption, approve, post, submit
```

| Script | What it makes deterministic |
|---|---|
| `execution/cr_niches.py` | The account map — niche → IG, YT, Brave profile, deviceId, VPN |
| `execution/cr_filter.py` | CPM/budget floors, Pass-0 agency gates, disqualifier scan |
| `execution/cr_tracker.py` | The three dedup rules, per-account daily caps, run state |
| `execution/cr_clipforge.py` | Clip generation with settings that can't silently default |
| `execution/cr_qa.py` | 4 fps framing screen + contact sheets, before the approval gate |
| `execution/autoupload/` | Unattended posting to the 10 Brave profiles (Step 9) |
| `execution/crweb/` | Content Rewards under Playwright — discover, join, brief, submit |
| `execution/cr_worksheet.py` | Tracker + posting CSV → the `worksheet.json` `autoupload` consumes |
| `execution/cr_retro.py` | Closes the learning loop — audits it, and writes back to the skill files |

Configure `CLIPPING_ROOT` in `.env` to the folder holding `clipping-tool-main/`
and `.claude/skills/`. **The skill's own reference files stay the source of
truth** — `cr_niches.py` parses `niches.md`, `cr_filter.py` parses
`disqualifiers.md`. Adding a disqualifier term to that living list is all it
takes for the next run to enforce it; nothing is copied into this repo.

```bash
python execution/cr_filter.py selftest              # parser still matches the skill file
python execution/cr_niches.py list                  # the 10 niches and their accounts
python execution/cr_tracker.py today                # where the run stands
python execution/cr_clipforge.py health             # is ClipForge up
python execution/cr_clipforge.py plan --file src.mp4
python execution/cr_qa.py "~/Downloads/Content Rewards/Campaign"/*.mp4
```

Three things the scripts refuse rather than warn about, because each one already
shipped broken work: a caption style that isn't an explicit trending preset, a
tracker row that breaks a dedup rule or blows a daily quota, and a source video
re-fed to a campaign that already used it.

A clip is identified by **(campaign, filename, platform)**, never the filename
alone — every campaign folder numbers its clips `1.mp4`, `2.mp4`, … so `1.mp4`
exists in seven campaigns in the live tracker. `cr_tracker.py mark` needs
`--campaign` and refuses an ambiguous call rather than updating every campaign's
row. A tracker row is also a *plan*, not a post: rows are written at caption time
and only count as posted once they carry a live link or a posted status.

### Unattended posting

Step 9 used to be ~200 hand-driven UI interactions across ten profiles. It now
runs itself, after the approval gate:

```bash
cd execution
python -m autoupload.cli doctor                     # every precondition
python -m autoupload.cli plan  worksheet.json       # expand + preflight only
python -m autoupload.cli post  worksheet.json --live
python -m autoupload.cli claims | reconcile         # run state after a crash
```

`post` is a dry run unless `--live`. Playwright drives the ten already-signed-in
Brave profiles, so nothing here ever sees a password — a login wall aborts that
profile instead. `page.set_input_files()` hands each clip to the page directly,
so the native picker never opens and clips no longer have to be grouped by
folder. All of Brave must be closed: Chromium's SingletonLock covers the whole
user-data-dir.

Every upload is wrapped in a claim written *before* any bytes leave, so a crash
leaves a claim rather than a silent gap, and an upload whose outcome is unknown
is never retried automatically — `reconcile` asks a human to look instead.
Selectors live in `execution/autoupload/selectors.json` with ordered fallbacks;
each run reports when it falls through to a backup, which is the early warning
that a platform UI moved.

Prove it without touching an account:

```bash
python -m pytest execution/autoupload/tests -q            # 46 tests
python execution/autoupload/harness/verify_mechanism.py   # drives a fake page
```

### Content Rewards without a human at the browser

Discovery, joining, brief extraction and submission were the last stages still
needing someone driving Chrome by hand. `execution/crweb/` runs them under
Playwright, the same way `autoupload/` runs posting:

```bash
cd execution
python -m crweb.cli doctor                       # every precondition
python -m crweb.cli discover --screen            # read-only: feed + cr_filter verdicts
python -m crweb.cli brief --url URL --campaign NAME
python -m crweb.cli join  --url URL --campaign NAME --candidates FILE [--live]
python -m crweb.cli submit --campaign-url "Name=https://..." [--live]
```

`discover` and `brief` are read-only, so they need no flag. `join` and `submit`
are dry runs unless `--live`. The browser split is enforced rather than
remembered: `crweb` only ever launches **Chrome**, `autoupload` only ever
launches **Brave**, and each needs its own browser fully closed.

Three refusals worth knowing, each one a bug it would otherwise reproduce:
`join` rejects any campaign without a passing `cr_filter` verdict; a budget is
read as **spent-of-total**, so `$5,000/$5,000` is drained rather than rich; and
a CPM is only credited to a platform named in the same segment, so a missing
YouTube tier stays missing instead of being inferred from Instagram's.

Nothing is recorded that wasn't seen. A submission whose confirmation never
appeared is reported `failed` and left unflagged in the tracker, so a re-run
retries it rather than a human guessing whether it landed.

Prove it without touching the account — the real modules against fixture pages,
in a throwaway profile that never sees your session:

```bash
python -m pytest execution/crweb/tests -q          # 37 tests
python execution/crweb/harness/verify_crweb.py     # 25 checks, real browser
```

**This pipeline does not run as a Modal webhook.** Its work is browser-driven —
Content Rewards in Chrome, ten authenticated Brave profiles — and the webhook
runner has four tools and no browser. Run it locally. Webhooks stay useful for
the non-browser slice (digest emails, sheet syncs).

Judgment stays in Layer 2 and is documented in the skill's `SKILL.md`, not
duplicated here: reading briefs, writing captions and hooks, per-clip Fit/Tone/
preset choices, and looking at the QA contact sheets.

## Notes

- All webhook activity streams to Slack when `SLACK_WEBHOOK_URL` is set.
  `slack.post()` swallows its own errors, so a missing Slack message is not
  evidence that a run failed.
- Deliverables belong in cloud services the user can open. `.tmp/` is for
  intermediates and can be wiped at any time.
- The model is set by `ANTHROPIC_MODEL`, defaulting to `claude-opus-5`.
