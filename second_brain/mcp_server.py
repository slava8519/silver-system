"""Compatibility entrypoint for ``second-brain-mcp`` and ``python3 -m second_brain.mcp_server``."""

from __future__ import annotations

import sys

from .interfaces.mcp.mcp_server import SecondBrainMCPServer as SecondBrainMCPServer
from .interfaces.mcp.mcp_server import main as main
from .interfaces.mcp.mcp_server import serve_stdio as serve_stdio
from .interfaces.mcp.mcp_server import tool_definitions as tool_definitions

__all__ = ["SecondBrainMCPServer", "serve_stdio", "main", "tool_definitions"]

if __name__ == "__main__":
    sys.exit(main())
