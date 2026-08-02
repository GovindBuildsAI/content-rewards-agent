"""Modal app — the cloud front door for directives.

Deploy:  modal deploy execution/modal_webhook.py

Each webhook slug in webhooks.json maps to exactly one directive with a scoped
tool set. Do not add per-directive logic here — that belongs in the directive
(Layer 1) or in an execution script (Layer 3).

Endpoints (replace {workspace} with your Modal workspace):
  GET  https://{workspace}--claude-orchestrator-list-webhooks.modal.run
  GET  https://{workspace}--claude-orchestrator-test-email.modal.run
  ANY  https://{workspace}--claude-orchestrator-directive.modal.run/?slug={slug}
"""

from pathlib import Path

import modal

PROJECT_ROOT = Path(__file__).resolve().parent.parent

app = modal.App("claude-orchestrator")

image = (
    modal.Image.debian_slim(python_version="3.12")
    .pip_install(
        "anthropic>=0.111.0",
        "requests>=2.31.0",
        "python-dotenv>=1.0.0",
        "fastapi[standard]",
        "google-api-python-client>=2.120.0",
        "google-auth>=2.28.0",
        "google-auth-oauthlib>=1.2.0",
    )
    # Absolute path so `modal deploy` works from any working directory.
    .add_local_dir(
        PROJECT_ROOT,
        remote_path="/root/project",
        ignore=[
            "**/.git/**",
            "**/.tmp/**",
            "**/__pycache__/**",
            "**/.venv/**",
            ".env",
        ],
    )
)

# Push .env to Modal once, then again after any .env change:
#   modal secret create agentic-env --from-dotenv .env --force
secret = modal.Secret.from_name("agentic-env")


def _bootstrap():
    """Make execution/ importable inside the container."""
    import sys

    if "/root/project/execution" not in sys.path:
        sys.path.insert(0, "/root/project/execution")


def _authorized(token: str) -> bool:
    import os

    expected = os.environ.get("WEBHOOK_SECRET", "")
    return not expected or token == expected


@app.function(image=image, secrets=[secret], timeout=60)
@modal.fastapi_endpoint(method="GET")
def list_webhooks():
    """List every registered webhook and the tools it may use."""
    _bootstrap()
    import runner

    registry = runner.load_webhooks()
    return {
        "count": len(registry),
        "webhooks": [
            {
                "slug": slug,
                "directive": entry.get("directive", ""),
                "description": entry.get("description", ""),
                "tools": entry.get("tools", []),
            }
            for slug, entry in sorted(registry.items())
        ],
    }


@app.function(image=image, secrets=[secret], timeout=900)
@modal.asgi_app()
def directive():
    """Execute one directive. GET for a quick test, POST to pass a payload."""
    from fastapi import FastAPI, HTTPException, Request

    web_app = FastAPI()

    async def handle(request: Request, slug: str = "", token: str = ""):
        _bootstrap()
        import runner
        import slack

        token = token or request.headers.get("X-Webhook-Token", "")
        if not _authorized(token):
            raise HTTPException(status_code=401, detail="Bad or missing webhook token.")
        if not slug:
            raise HTTPException(status_code=400, detail="Missing ?slug= parameter.")

        payload = {}
        if request.method == "POST":
            try:
                payload = await request.json()
            except Exception:
                payload = {"raw_body": (await request.body()).decode(errors="replace")}

        try:
            result = runner.run_directive(slug, payload)
        except KeyError as error:
            raise HTTPException(status_code=404, detail=str(error))
        except Exception as error:
            slack.post(f"unhandled error: {error}", context=f"webhook/{slug}")
            raise HTTPException(status_code=500, detail=f"{type(error).__name__}: {error}")

        return {"ok": True, "slug": slug, "result": result}

    @web_app.get("/")
    async def get_root(request: Request, slug: str = "", token: str = ""):
        return await handle(request, slug, token)

    @web_app.post("/")
    async def post_root(request: Request, slug: str = "", token: str = ""):
        return await handle(request, slug, token)

    return web_app


@app.function(image=image, secrets=[secret], timeout=60)
@modal.fastapi_endpoint(method="GET")
def test_email(to: str = ""):
    """Send a test email to confirm credentials and delivery work end to end."""
    _bootstrap()
    import os

    from send_email import send_email

    recipient = to or os.environ.get("EMAIL_DEFAULT_TO", "")
    if not recipient:
        return {"ok": False, "error": "No recipient. Pass ?to= or set EMAIL_DEFAULT_TO."}

    try:
        result = send_email(
            to=recipient,
            subject="Orchestrator test email",
            body="If you are reading this, the Modal deployment can send email.",
        )
        return {"ok": True, **result}
    except Exception as error:
        return {"ok": False, "error": f"{type(error).__name__}: {error}"}
