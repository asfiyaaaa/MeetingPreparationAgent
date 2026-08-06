"""Expose MCP tools to Semantic Kernel as kernel functions.

Semantic Kernel ships MCPSsePlugin, which would normally build these wrappers
itself. Its `load_tools()` crashes on Python 3.13+ because `kernel_function`
cannot parse the union return annotation of `MCPPluginBase.call_tool`
(TypeError: 'member_descriptor' object is not iterable); SK 1.44 is only
tested up to Python 3.12. We therefore build the wrappers here with a plain
`-> str` annotation, which the decorator handles on every Python version.

Only the tool metadata is reimplemented — the transport, the handshake and the
tool invocation all still go through the real MCP client.
"""
from typing import Any, Dict, List

from mcp.types import Tool
from semantic_kernel.functions import kernel_function

from backend.mcp_client import MCPClient

PLUGIN_NAME = "M365GraphPlugin"


def build_kernel_functions(client: MCPClient) -> List[Any]:
    """Turn every tool advertised by the MCP server into a kernel function."""
    return [_wrap_tool(client, tool) for tool in client.tools]


def _wrap_tool(client: MCPClient, tool: Tool) -> Any:
    async def invoke(**kwargs: Any) -> str:
        # Drop unset optional arguments so the server applies its own defaults.
        arguments = {k: v for k, v in kwargs.items() if v is not None}
        return str(await client.call_tool(tool.name, **arguments))

    func = kernel_function(name=tool.name, description=tool.description or tool.name)(invoke)
    # The decorator derives parameters from the signature, which is **kwargs
    # here, so the MCP input schema is applied directly instead.
    func.__kernel_function_parameters__ = _parameters_from_schema(tool)
    return func


def _parameters_from_schema(tool: Tool) -> List[Dict[str, Any]]:
    schema = tool.inputSchema or {}
    properties = schema.get("properties") or {}
    required = schema.get("required", [])

    return [
        {
            "name": name,
            "description": details.get("description", details.get("title", name)),
            "is_required": name in required,
            "type": details.get("type", "string"),
            "default_value": details.get("default"),
            "schema_data": details,
        }
        for name, details in properties.items()
    ]
