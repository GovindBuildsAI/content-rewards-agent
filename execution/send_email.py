"""send_email — Resend if RESEND_API_KEY is set, otherwise SMTP.

CLI:  python execution/send_email.py --to a@b.com --subject "Hi" --body "Text"
"""

import argparse
import smtplib
import sys
from email.message import EmailMessage

import requests

from config import get, require

RESEND_ENDPOINT = "https://api.resend.com/emails"


def send_email(to: str, subject: str, body: str, html: str = "") -> dict:
    """Send one email. `to` may be a comma-separated list."""
    recipients = [addr.strip() for addr in to.split(",") if addr.strip()]
    if not recipients:
        raise ValueError("No recipients given.")

    sender = require("EMAIL_FROM")

    if get("RESEND_API_KEY"):
        return _send_resend(sender, recipients, subject, body, html)
    return _send_smtp(sender, recipients, subject, body, html)


def _send_resend(sender, recipients, subject, body, html) -> dict:
    payload = {"from": sender, "to": recipients, "subject": subject, "text": body}
    if html:
        payload["html"] = html

    response = requests.post(
        RESEND_ENDPOINT,
        headers={"Authorization": f"Bearer {require('RESEND_API_KEY')}"},
        json=payload,
        timeout=30,
    )
    if response.status_code >= 400:
        raise RuntimeError(f"Resend rejected the send ({response.status_code}): {response.text}")
    return {"provider": "resend", "id": response.json().get("id", ""), "to": recipients}


def _send_smtp(sender, recipients, subject, body, html) -> dict:
    message = EmailMessage()
    message["From"] = sender
    message["To"] = ", ".join(recipients)
    message["Subject"] = subject
    message.set_content(body)
    if html:
        message.add_alternative(html, subtype="html")

    host = require("SMTP_HOST")
    port = int(get("SMTP_PORT", "587"))

    with smtplib.SMTP(host, port, timeout=30) as server:
        server.starttls()
        user, password = get("SMTP_USER"), get("SMTP_PASSWORD")
        if user and password:
            server.login(user, password)
        server.send_message(message)

    return {"provider": "smtp", "id": "", "to": recipients}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Send an email.")
    parser.add_argument("--to", default=get("EMAIL_DEFAULT_TO"))
    parser.add_argument("--subject", default="Test from the orchestrator")
    parser.add_argument("--body", default="If you are reading this, send_email works.")
    parser.add_argument("--html", default="")
    args = parser.parse_args()

    if not args.to:
        sys.exit("No recipient. Pass --to or set EMAIL_DEFAULT_TO in .env.")

    print(send_email(args.to, args.subject, args.body, args.html))
