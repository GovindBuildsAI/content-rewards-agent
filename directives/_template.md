# Directive: <Name>

<One sentence: what this accomplishes and when it runs.>

## Goal

<What "done" looks like, concretely. An email in an inbox, N rows appended to a
named sheet, a Slack message posted. Something you could check.>

## Inputs

- `<field>` — <what it is, where it comes from, whether it is required>
- <If the payload can be empty, say what to do in that case.>

## Tools

- `<tool_name>` — <what it is used for here>

Only the tools listed in this webhook's `webhooks.json` entry are available.

## Steps

1. <Do this.>
2. <Then this.>
3. <Then this.>

Keep steps in the order they must happen. If order does not matter, say so.

## Output

<What gets produced and where it lands. Deliverables belong in a cloud service
the user can open — a Sheet, a Doc, an inbox. Intermediates go in `.tmp/`.>

## Edge cases

- <What to do when the expected data is missing.>
- <What to do when a tool call fails.>
- <Anything that should stop the run rather than be worked around.>

## Learnings

<Append what you discover: rate limits, timing, formats that break things.>
