"""Build the install-time discovery snapshot with python -m taplctl.mcp_catalog."""

import asyncio
import inspect
import json
from pathlib import Path

from mcp.server import runner

from .mcp_server import create_server

CATALOG = Path(__file__).with_name("mcp_catalog.json")


async def snapshot() -> dict:
    """Only static metadata. Never bake a user's settings, paths or version into the package."""
    result = {
        "handshake": list(runner.HANDSHAKE_PROTOCOL_VERSIONS),
        "latest": runner.LATEST_HANDSHAKE_VERSION,
        "modern": list(runner.MODERN_PROTOCOL_VERSIONS),
    }
    for profile in ("codex", "claude-code", "viewer"):
        server = create_server(client="claude-code" if profile == "claude-code" else "codex",
                               viewer_mode=profile == "viewer")
        low = server._lowlevel_server
        tools = [t.model_dump(mode="json", by_alias=True, exclude_none=True) for t in await server.list_tools()]
        # Python 3.13+ dedents docstrings at compile time. Older releases
        # expose the same text with the function body's indentation.
        for tool in tools:
            if tool.get("description"):
                tool["description"] = inspect.cleandoc(tool["description"])
        info = dict(low.server_info_stamp)
        del info["version"]
        options = low.create_initialization_options()
        handshake = runner._methods.serialize_server_result("initialize", result["latest"], {
            "protocolVersion": result["latest"], "serverInfo": low.server_info_stamp,
            "capabilities": options.capabilities.model_dump(mode="json", by_alias=True, exclude_none=True),
        })
        result[profile] = {
            "serverInfo": info,
            "instructions": server.instructions,
            "capabilities": handshake["capabilities"],
            "modernCapabilities": low.get_capabilities(protocol_version=result["modern"][0]).model_dump(
                mode="json", by_alias=True, exclude_none=True),
        }
        if profile == "claude-code" and tools == result["codex"]["tools"]:
            continue
        result[profile]["tools"] = tools
    return result


if __name__ == "__main__":
    CATALOG.write_text(json.dumps(asyncio.run(snapshot()), ensure_ascii=False, sort_keys=True, indent=2) + "\n",
                       encoding="utf-8")
