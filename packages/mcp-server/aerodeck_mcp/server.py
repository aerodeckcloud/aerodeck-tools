"""JSON-RPC MCP server over stdin and stdout. It does not listen on a port."""

from __future__ import annotations

import json
import sys
from collections.abc import Mapping, Sequence
from typing import Any, TextIO

from aerodeck_mcp.client import ControlPlane, ToolFailure, control_plane_for
from aerodeck_mcp.config import ConfigError, ServerConfig, load_config
from aerodeck_mcp.tools import TOOL_NAMES, call_tool_text, tool_specs

SERVER_NAME = "AeroDeck"
SERVER_VERSION = "0.1.0"
DEFAULT_PROTOCOL_VERSION = "2025-11-25"
SUPPORTED_PROTOCOL_VERSIONS = (
    "2025-11-25",
    "2025-06-18",
    "2025-03-26",
    "2024-11-05",
)


def _result(request_id: Any, result: dict[str, Any]) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": request_id, "result": result}


def _error(request_id: Any, code: int, message: str) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": request_id, "error": {"code": code, "message": message}}


class McpServer:
    def __init__(self, config: ServerConfig, api: ControlPlane) -> None:
        self._config = config
        self._api = api

    def handle_message(self, message: Any) -> dict[str, Any] | None:
        if not isinstance(message, dict):
            return _error(None, -32600, "Invalid Request")
        request_id = message.get("id")
        method = message.get("method")
        if not isinstance(method, str) or not method:
            return _error(request_id, -32600, "Invalid Request")
        params = message.get("params") or {}
        if not isinstance(params, dict):
            params = {}

        if method == "initialize":
            requested = params.get("protocolVersion")
            negotiated = requested if requested in SUPPORTED_PROTOCOL_VERSIONS else DEFAULT_PROTOCOL_VERSION
            return _result(
                request_id,
                {
                    "protocolVersion": negotiated,
                    "capabilities": {"tools": {}},
                    "serverInfo": {"name": SERVER_NAME, "version": SERVER_VERSION},
                },
            )
        if method in ("notifications/initialized", "initialized"):
            return None
        if method == "ping":
            return _result(request_id, {})
        if method == "tools/list":
            return _result(request_id, {"tools": tool_specs()})
        if method == "tools/call":
            name = params.get("name")
            if not isinstance(name, str) or name not in TOOL_NAMES:
                return _error(request_id, -32602, "Unknown tool.")
            try:
                text = call_tool_text(name, params.get("arguments"), self._api, self._config.credential)
            except ToolFailure as exc:
                message = exc.message
                if self._config.credential and self._config.credential in message:
                    message = message.replace(self._config.credential, "***")
                return _result(
                    request_id,
                    {"content": [{"type": "text", "text": message}], "isError": True},
                )
            return _result(
                request_id,
                {"content": [{"type": "text", "text": text}], "isError": False},
            )
        if request_id is None:
            return None
        return _error(request_id, -32601, f"Method not found: {method}")

    def serve(self, stdin: TextIO, stdout: TextIO) -> int:
        secret = self._config.credential
        for raw_line in stdin:
            line = raw_line.strip()
            if not line:
                continue
            try:
                payload = json.loads(line)
            except json.JSONDecodeError:
                response: dict[str, Any] | None = _error(None, -32700, "Parse error")
            else:
                try:
                    response = self.handle_message(payload)
                except Exception:
                    request_id = payload.get("id") if isinstance(payload, dict) else None
                    response = _error(request_id, -32603, "Internal error")
            if response is None:
                continue
            encoded = json.dumps(response)
            if secret and secret in encoded:
                encoded = encoded.replace(secret, "***")
            stdout.write(encoded + "\n")
            stdout.flush()
        return 0


def run_stdio(
    argv: Sequence[str] | None = None,
    *,
    env: Mapping[str, str] | None = None,
    stdin: TextIO | None = None,
    stdout: TextIO | None = None,
    stderr: TextIO | None = None,
    api: ControlPlane | None = None,
) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if args and args[0] == "mcp":
        args = args[1:]
    err_stream = sys.stderr if stderr is None else stderr
    if args:
        err_stream.write("Usage: aerodeck mcp\n")
        err_stream.flush()
        return 2
    try:
        config = load_config(env)
    except ConfigError as exc:
        err_stream.write(f"error: {exc}\n")
        err_stream.flush()
        return 1
    plane = api if api is not None else control_plane_for(config)
    in_stream = sys.stdin if stdin is None else stdin
    out_stream = sys.stdout if stdout is None else stdout
    return McpServer(config, plane).serve(in_stream, out_stream)


def main() -> int:
    return run_stdio()
