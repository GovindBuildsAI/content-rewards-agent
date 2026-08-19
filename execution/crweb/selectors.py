"""Binds the shared selector engine to this package's `selectors.json`.

Mirrors `autoupload/resolve.py`. Drift is tracked per table, so a Content
Rewards selector falling through is reported separately from Instagram's —
which is the whole point of the report.
"""

from __future__ import annotations

import sys

from .settings import ACTION_TIMEOUT_MS, EXECUTION, PACKAGE_ROOT

if str(EXECUTION) not in sys.path:
    sys.path.insert(0, str(EXECUTION))

from selectorlib import SelectorError, SelectorTable  # noqa: E402

__all__ = ["TABLE", "SelectorError"]

TABLE = SelectorTable(PACKAGE_ROOT / "selectors.json", default_timeout_ms=ACTION_TIMEOUT_MS)
