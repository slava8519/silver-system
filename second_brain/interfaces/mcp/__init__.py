"""MCP interface package for second_brain."""

from __future__ import annotations

from .mcp_server import SecondBrainMCPServer as SecondBrainMCPServer
from .mcp_server import main as main
from .mcp_server import serve_stdio as serve_stdio

__all__ = ["SecondBrainMCPServer", "main", "serve_stdio"]
