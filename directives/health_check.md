# Directive: Health Check

Confirm the deployment is wired up correctly. Run this after any deploy, after
rotating credentials, or when something upstream looks broken.

## Goal

One email lands in the operator's inbox confirming the webhook path works:
request received → directive loaded → tool called successfully.

## Inputs

- `to` (optional) — recipient address. If absent, use `EMAIL_DEFAULT_TO`.
- Any other payload fields — echo them back in the email body so the operator
  can confirm the payload survived the trip intact.

## Tools

- `send_email` — the one tool this directive needs.

## Steps

1. Determine the recipient: `to` from the payload, else the default recipient.
2. Send one email:
   - Subject: `Orchestrator health check — OK`
   - Body: state that the webhook path is working, then include the payload you
     received, verbatim.
3. Report in your final message what you sent and to whom.

## Output

One email. Nothing is written to disk or to any sheet.

## Edge cases

- **No recipient available** — do not guess an address. Stop and say that
  neither `to` nor `EMAIL_DEFAULT_TO` was set.
- **Send fails** — report the error verbatim in your final message. Do not
  retry more than once; a credentials problem will not fix itself on retry.
- **Empty payload** — that is fine and expected for a GET test. Say so in the
  email rather than treating it as an error.

## Learnings

- This directive is intentionally the smallest thing that exercises the full
  path. Keep it that way — if it grows, it stops being a useful health check.
