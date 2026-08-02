"""Slack activity stream. All webhook activity posts here in real time.

No-ops silently when SLACK_WEBHOOK_URL is unset, so scripts can call it
unconditionally without guarding.
"""

import requests

from config import get


def post(text: str, context: str = "") -> bool:
    """Post a line to Slack. Returns False if not configured or the post failed."""
    url = get("SLACK_WEBHOOK_URL")
    if not url:
        return False

    message = f"*{context}* — {text}" if context else text
    try:
        response = requests.post(url, json={"text": message}, timeout=10)
        return response.status_code == 200
    except requests.RequestException:
        # Slack being down must never fail the run it is reporting on.
        return False


if __name__ == "__main__":
    import sys

    body = " ".join(sys.argv[1:]) or "Test message from the orchestrator."
    print("sent" if post(body, context="slack.py") else "not sent (SLACK_WEBHOOK_URL unset or post failed)")
