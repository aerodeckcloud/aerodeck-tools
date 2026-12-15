#!/usr/bin/env python3
"""Start the editor MCP process. Run from any directory: python scripts/aerodeck_mcp.py mcp."""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from aerodeck_mcp.server import main  # noqa: E402

raise SystemExit(main())
