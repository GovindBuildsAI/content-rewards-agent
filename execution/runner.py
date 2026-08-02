"""Layer 2 in the cloud: run a directive with a scoped tool set.

Reads a directive from `directives/`, hands it to Claude along with only the
tools that webhook is allowed to use, and lets the SDK tool runner drive the
loop until Claude stops calling tools.

CLI:  python execution/runner.py <slug> '{"any": "payload"}'
"""

import json
import sys
from pathlib import Path

import anthropic
from anthropic import beta_tool

import slack
from config import ROOT, get, model, require
from send_email import send_email as _send_email
from sheets import append_sheet as _append_sheet
from sheets import read_sheet as _read_sheet
from sheets import update_sheet as _update_sheet

DIRECTIVES = ROOT / "directives"
WEBHOOKS = Path(__file__).resolve().parent / "webhooks.json"
MAX_TOKENS = 16000

SYSTEM = """You are the orchestration layer of a 3-layer agentic system.

You have been handed one directive (an SOP written in Markdown) and a payload.
Follow the directive exactly. Use only the tools you were given — if the
directive asks for something no available tool can do, stop and say so plainly
in your final message rather than improvising or pretending it was done.

Report outcomes faithfully. If a tool call fails, say what failed and why.
End with a short summary of what you actually did."""


# --- Tools ------------------------------------------------------------------
# Each is a thin wrapper over an execution script. Docstrings and type hints
# become the tool schema, so keep them precise — Claude reads them to decide
# when to call.


@beta_tool
def send_email(to: str, subject: str, body: str) -> str:
    """Send an email.

    Args:
        to: Recipient address. Comma-separate for multiple recipients.
        subject: Subject line.
        body: Plain-text body.
    """
    return json.dumps(_send_email(to=to, subject=subject, body=body))


@beta_tool
def read_sheet(spreadsheet_id: str, range_a1: str) -> str:
    """Read a range from a Google Sheet and return the rows as JSON.

    Args:
        spreadsheet_id: The sheet ID from its URL (between /d/ and /edit).
        range_a1: A1 notation, e.g. "Sheet1!A1:D50".
    """
    return json.dumps(_read_sheet(spreadsheet_id, range_a1))


@beta_tool
def update_sheet(spreadsheet_id: str, range_a1: str, values_json: str) -> str:
    """Overwrite a range in a Google Sheet.

    Args:
        spreadsheet_id: The sheet ID from its URL.
        range_a1: A1 notation for the top-left anchor, e.g. "Sheet1!A2".
        values_json: JSON array of row arrays, e.g. '[["a","b"],["c","d"]]'.
    """
    return json.dumps(_update_sheet(spreadsheet_id, range_a1, json.loads(values_json)))


@beta_tool
def append_sheet(spreadsheet_id: str, range_a1: str, values_json: str) -> str:
    """Append rows to the bottom of a table in a Google Sheet.

    Args:
        spreadsheet_id: The sheet ID from its URL.
        range_a1: A1 notation of the table, e.g. "Sheet1!A:D".
        values_json: JSON array of row arrays.
    """
    return json.dumps(_append_sheet(spreadsheet_id, range_a1, json.loads(values_json)))


TOOLS = {
    "send_email": send_email,
    "read_sheet": read_sheet,
    "update_sheet": update_sheet,
    "append_sheet": append_sheet,
}


# --- Directive loading ------------------------------------------------------


def load_webhooks() -> dict:
    return json.loads(WEBHOOKS.read_text())


def resolve(slug: str) -> dict:
    """Look up a webhook by slug and load its directive text."""
    entry = load_webhooks().get(slug)
    if entry is None:
        known = ", ".join(sorted(load_webhooks())) or "none registered"
        raise KeyError(f"Unknown webhook slug '{slug}'. Registered: {known}")

    path = DIRECTIVES / entry["directive"]
    if not path.exists():
        raise FileNotFoundError(
            f"Webhook '{slug}' points at {entry['directive']}, which does not exist in directives/."
        )

    unknown = [name for name in entry.get("tools", []) if name not in TOOLS]
    if unknown:
        raise ValueError(
            f"Webhook '{slug}' requests unknown tools: {', '.join(unknown)}. "
            f"Available: {', '.join(sorted(TOOLS))}."
        )

    return {**entry, "slug": slug, "text": path.read_text()}


# --- Run --------------------------------------------------------------------


def run_directive(slug: str, payload: dict | None = None) -> str:
    """Execute one directive end to end. Returns Claude's final text."""
    # Resolve first: a bad slug or tool name is a config error worth hearing
    # about even when credentials are also missing.
    spec = resolve(slug)
    tools = [TOOLS[name] for name in spec.get("tools", [])]
    require("ANTHROPIC_API_KEY")

    slack.post(
        f"started (tools: {', '.join(spec.get('tools', [])) or 'none'})",
        context=f"webhook/{slug}",
    )

    prompt = f"# Directive: {spec.get('description', slug)}\n\n{spec['text']}"
    if payload:
        prompt += f"\n\n# Payload\n\n```json\n{json.dumps(payload, indent=2)}\n```"

    client = anthropic.Anthropic()
    runner = client.beta.messages.tool_runner(
        model=model(),
        max_tokens=MAX_TOKENS,
        system=SYSTEM,
        tools=tools,
        messages=[{"role": "user", "content": prompt}],
    )

    final = ""
    try:
        for message in runner:
            for block in message.content:
                if block.type == "text" and block.text.strip():
                    final = block.text
    except Exception as error:
        slack.post(f"failed — {type(error).__name__}: {error}", context=f"webhook/{slug}")
        raise

    slack.post(final[:1500] or "finished with no text output", context=f"webhook/{slug}")
    return final


if __name__ == "__main__":
    if len(sys.argv) < 2:
        sys.exit("Usage: python execution/runner.py <slug> ['{\"json\": \"payload\"}']")

    body = json.loads(sys.argv[2]) if len(sys.argv) > 2 else {}
    print(run_directive(sys.argv[1], body))
