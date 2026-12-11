"""Say on stderr, once per session, whether the client declared forms.

Kept out of ask.py, which the cores import: the run_script child loads the
cores, serves no MCP and must not import FastMCP for it.
"""
from __future__ import annotations

import contextlib
import sys

from fastmcp.server.middleware import Middleware

from archicad_mcp.ask import declares_forms


class FormsNotice(Middleware):
    """Say on stderr, once per session, whether the client declared forms."""

    async def on_initialize(self, context, call_next):
        result = await call_next(context)
        # A log line must never break initialize.
        with contextlib.suppress(Exception):
            params = context.message.params
            info = getattr(params, "clientInfo", None)
            name = getattr(info, "name", None) or "unknown"
            declared = declares_forms(getattr(params, "capabilities", None))
            server = getattr(context.fastmcp_context, "fastmcp", None)
            setting = getattr(server, "archicad_forms", False)
            confirm = getattr(server, "archicad_confirm_forms", False)
            print(f"archicad-mcp: client {name} declared forms: "
                  f"{'yes' if declared else 'no'}; Ask in forms: "
                  f"{'on' if setting else 'off'}; Confirm in forms: "
                  f"{'on' if confirm else 'off'}", file=sys.stderr, flush=True)
        return result
