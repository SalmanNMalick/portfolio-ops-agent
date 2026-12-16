# Author: Salman Malik
"""MCP client side: list the tools for a role, and call them."""

import asyncio
import logging
from collections.abc import Callable
from typing import Any

from mcp import Client

from portops.policy import HIDDEN_ARGUMENTS, READ_TOOLS, WRITE_TOOLS, is_allowed

log = logging.getLogger("portops.tools")


class Toolbox:
    def __init__(self, connect: Callable[[], Client], attempts: int = 3, wait: float = 0.5):
        self.connect = connect
        self.attempts = attempts
        self.wait = wait

    async def describe(self, role: str) -> list[dict[str, Any]]:
        """Tool definitions for the model, without the arguments the runtime fills in."""
        async with self.connect() as client:
            listed = (await client.list_tools()).tools
        tools = []
        for tool in listed:
            if tool.name not in READ_TOOLS | WRITE_TOOLS or not is_allowed(role, tool.name):
                continue
            schema = tool.input_schema
            tools.append(
                {
                    "name": tool.name,
                    "description": tool.description or "",
                    "input_schema": {
                        "type": "object",
                        "properties": {
                            k: v
                            for k, v in schema["properties"].items()
                            if k not in HIDDEN_ARGUMENTS
                        },
                        "required": [
                            k for k in schema.get("required", []) if k not in HIDDEN_ARGUMENTS
                        ],
                    },
                }
            )
        return tools

    async def call(self, name: str, arguments: dict[str, Any], **runtime: str) -> tuple[str, bool]:
        """Return the text and whether it is an error.

        Connection problems are retried. That is safe for writes too, because the server runs
        each approval at most once and returns the saved result after that.
        """
        # Runtime values go last so the model cannot override them.
        full = {k: v for k, v in arguments.items() if k not in HIDDEN_ARGUMENTS} | runtime
        for attempt in range(1, self.attempts + 1):
            try:
                async with self.connect() as client:
                    result = await client.call_tool(name, full)
                text = "\n".join(c.text for c in result.content if c.type == "text")
                return text, bool(result.is_error)
            except Exception as exc:  # the transport raises many types, some inside groups
                log.warning("tool=%s attempt=%d failed: %r", name, attempt, exc)
                if attempt < self.attempts:
                    await asyncio.sleep(self.wait * 2 ** (attempt - 1))
        return "The tool server could not be reached. Nothing can be assumed to have changed.", True
