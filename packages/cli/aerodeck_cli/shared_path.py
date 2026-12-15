"""Put the shared API client on the import path."""

from __future__ import annotations

import sys
from pathlib import Path


def install() -> None:
    root = Path(__file__).resolve().parents[2] / "api-client"
    entry = str(root)
    if entry not in sys.path:
        sys.path.insert(0, entry)
