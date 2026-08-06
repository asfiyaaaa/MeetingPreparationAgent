"""MCP client — connects to the meeting-prep MCP server over SSE.

One long-lived connection serves both consumers:
  * Semantic Kernel, via tool wrappers built in `backend.agent.kernel_tools`.
  * The backend itself, via `call_tool` for deterministic (non-agentic) calls.

Connection lifecycle is delegated to Semantic Kernel's MCPSsePlugin, which
already runs the SSE session in a dedicated task (anyio cancel scopes must be
entered and exited in the same task). Its automatic tool loading is disabled —
see kernel_tools for why.
"""
import json
import logging
from typing import Any, List

import anyio
from mcp.types import Tool
from semantic_kernel.connectors.mcp import MCPSsePlugin

from backend.config import MCP_REQUEST_TIMEOUT, MCP_SSE_URL

logger = logging.getLogger("backend.mcp-client")

# Raised by the MCP session when the SSE stream has gone away — the server
# restarted, or the connection was dropped. Recoverable by reconnecting.
_DEAD_CONNECTION_ERRORS = (
    anyio.ClosedResourceError,
    anyio.BrokenResourceError,
    anyio.EndOfStream,
)


class MCPClient:
    """Lazily-connected MCP client over the SSE transport."""

    def __init__(self, url: str = MCP_SSE_URL) -> None:
        self.url = url
        self._plugin: MCPSsePlugin | None = None
        self._tools: List[Tool] = []

    async def connect(self) -> "MCPClient":
        """Dial the MCP server on first use and cache its tool catalogue."""
        if self._plugin is not None and self._plugin.session is not None:
            return self

        # Never keep a half-open plugin around; it would poison every retry.
        if self._plugin is not None:
            await self.close()

        logger.info("Connecting MCP client to %s ...", self.url)
        plugin = MCPSsePlugin(
            name="mcp-transport",
            url=self.url,
            request_timeout=MCP_REQUEST_TIMEOUT,
            load_tools=False,
            load_prompts=False,
        )
        await plugin.connect()

        if plugin.session is None:
            # MCPPluginBase.connect() runs the handshake in a background task
            # and signals "ready" even when that task failed, so a refused
            # connection surfaces only as a session that was never assigned.
            await _safe_close(plugin)
            raise MCPConnectionError(
                f"Could not connect to the MCP server at {self.url}. Is it running?"
            )

        self._plugin = plugin
        self._tools = (await plugin.session.list_tools()).tools
        logger.info("MCP client connected. Tools discovered: %s", ", ".join(self.tool_names()))
        return self

    async def close(self) -> None:
        if self._plugin is not None:
            logger.info("Closing MCP client connection...")
            await _safe_close(self._plugin)
            self._plugin = None
            self._tools = []

    @property
    def tools(self) -> List[Tool]:
        return self._tools

    def tool_names(self) -> List[str]:
        return [tool.name for tool in self._tools]

    async def ping(self) -> None:
        """Prove the session is actually alive, reconnecting once if it isn't.

        A cached plugin object says nothing about the SSE stream behind it, so
        health checks must put a real message on the wire.
        """
        await self.connect()
        assert self._plugin is not None
        try:
            await self._plugin.session.send_ping()
        except _DEAD_CONNECTION_ERRORS:
            logger.warning("MCP connection lost; reconnecting...")
            await self._reconnect()
            assert self._plugin is not None
            await self._plugin.session.send_ping()

    async def _reconnect(self) -> None:
        """Drop a dead session and dial the MCP server again."""
        await self.close()
        await self.connect()

    async def call_tool(self, name: str, **arguments: Any) -> Any:
        """Invoke a tool over MCP and decode its result.

        Reconnects once if the SSE stream has died — otherwise a single dropped
        connection would fail every later call for the life of the process.
        """
        await self.connect()
        assert self._plugin is not None

        try:
            result = await self._plugin.session.call_tool(name, arguments)
        except _DEAD_CONNECTION_ERRORS:
            logger.warning("MCP connection lost during '%s'; reconnecting...", name)
            await self._reconnect()
            assert self._plugin is not None
            result = await self._plugin.session.call_tool(name, arguments)

        if result.isError:
            raise MCPToolError(f"MCP tool '{name}' failed: {_result_text(result)}")

        if result.structuredContent is not None:
            structured = result.structuredContent
            # FastMCP wraps non-object returns (e.g. a list) under "result".
            if isinstance(structured, dict) and set(structured.keys()) == {"result"}:
                return structured["result"]
            return structured

        text = _result_text(result)
        try:
            return json.loads(text)
        except (json.JSONDecodeError, TypeError):
            return text


class MCPToolError(RuntimeError):
    """Raised when the MCP server reports a tool execution error."""


class MCPConnectionError(RuntimeError):
    """Raised when the MCP server cannot be reached."""


async def _safe_close(plugin: MCPSsePlugin) -> None:
    """Tear down a plugin without letting cleanup errors mask the real failure."""
    try:
        await plugin.close()
    except Exception:
        logger.debug("Ignoring error while closing MCP plugin", exc_info=True)


def _result_text(result: Any) -> str:
    return "\n".join(block.text for block in result.content if getattr(block, "text", None))


mcp_client = MCPClient()
