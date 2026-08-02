"""Shared config loading. Every execution script imports from here.

Locally, values come from .env. On Modal, they come from the `agentic-env`
secret, which is just the same .env pushed with:

    modal secret create agentic-env --from-dotenv .env
"""

import os
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
TMP = ROOT / ".tmp"

load_dotenv(ROOT / ".env")

DEFAULT_MODEL = "claude-opus-5"


def get(name: str, default: str = "") -> str:
    return os.environ.get(name, default) or default


def require(name: str) -> str:
    value = os.environ.get(name, "")
    if not value:
        raise RuntimeError(
            f"Missing required environment variable {name}. "
            f"Set it in .env (see .env.example)."
        )
    return value


def model() -> str:
    return get("ANTHROPIC_MODEL", DEFAULT_MODEL)


def tmp_path(*parts: str) -> Path:
    """Path inside .tmp/, creating parent dirs. All intermediates live here."""
    path = TMP.joinpath(*parts)
    path.parent.mkdir(parents=True, exist_ok=True)
    return path
