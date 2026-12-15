"""Editor tools. Rollback does not call the API until confirm is true."""

from __future__ import annotations

import json
from typing import Any

from aerodeck_mcp.client import ControlPlane, LinkedRepository, ToolFailure

TOOL_NAMES = ("deploy", "status", "logs", "rollback")


def tool_specs() -> list[dict[str, Any]]:
    return [
        {
            "name": "deploy",
            "description": (
                "Queue provision for a GitHub repository and return its phase and URL. "
                "project_id and environment_id are both required. "
                "The launch plan uses port 8000 and strategy auto, because this process does not read the repository files. "
                "If the repository is already linked, report that and do not return a deployment URL."
            ),
            "inputSchema": {
                "type": "object",
                "additionalProperties": False,
                "required": ["repo_url"],
                "properties": {
                    "repo_url": {"type": "string"},
                    "project_id": {"type": "string"},
                    "environment_id": {"type": "string"},
                },
            },
        },
        {
            "name": "status",
            "description": "Return the phase and URL of a deployment.",
            "inputSchema": {
                "type": "object",
                "additionalProperties": False,
                "required": ["deployment_id"],
                "properties": {"deployment_id": {"type": "string"}},
            },
        },
        {
            "name": "logs",
            "description": "Return recent runtime log lines for a deployment. Values that look like secrets are not added.",
            "inputSchema": {
                "type": "object",
                "additionalProperties": False,
                "required": ["deployment_id"],
                "properties": {"deployment_id": {"type": "string"}},
            },
        },
        {
            "name": "rollback",
            "description": "Roll back a deployment. Does nothing until confirm is true.",
            "inputSchema": {
                "type": "object",
                "additionalProperties": False,
                "required": ["deployment_id"],
                "properties": {
                    "deployment_id": {"type": "string"},
                    "confirm": {"type": "boolean"},
                },
            },
        },
    ]


def _args(arguments: Any) -> dict[str, Any]:
    if arguments is None:
        return {}
    if not isinstance(arguments, dict):
        raise ToolFailure("Tool arguments must be an object.")
    return arguments


def _required_text(arguments: dict[str, Any], key: str) -> str:
    value = arguments.get(key)
    if not isinstance(value, str) or not value.strip():
        raise ToolFailure(f"{key} is required.")
    return value.strip()


def _optional_text(arguments: dict[str, Any], key: str) -> str | None:
    value = arguments.get(key)
    if value is None:
        return None
    if not isinstance(value, str) or not value.strip():
        raise ToolFailure(f"{key} must be a string.")
    return value.strip()


def call_tool(name: str, arguments: Any, api: ControlPlane) -> dict[str, Any]:
    args = _args(arguments)
    if name == "deploy":
        project_id = _optional_text(args, "project_id")
        environment_id = _optional_text(args, "environment_id")
        if (project_id is None) ^ (environment_id is None):
            raise ToolFailure("project_id and environment_id must both be set or both omitted.")
        view = api.deploy(_required_text(args, "repo_url"), project_id, environment_id)
        if isinstance(view, LinkedRepository):
            result: dict[str, Any] = {"linked": True, "message": view.message}
            if view.name:
                result["name"] = view.name
            if view.repo_url:
                result["repo_url"] = view.repo_url
            return result
        return {"deployment_id": view.deployment_id, "phase": view.phase, "url": view.url}
    if name == "status":
        view = api.status(_required_text(args, "deployment_id"))
        return {"deployment_id": view.deployment_id, "phase": view.phase, "url": view.url}
    if name == "logs":
        view = api.logs(_required_text(args, "deployment_id"))
        return {"deployment_id": view.deployment_id, "lines": list(view.lines)}
    if name == "rollback":
        deployment_id = _required_text(args, "deployment_id")
        if args.get("confirm") is not True:
            return {
                "deployment_id": deployment_id,
                "confirmation_required": True,
                "message": "Rollback was not run. Call rollback again with confirm set to true.",
            }
        view = api.rollback(deployment_id)
        return {"deployment_id": view.deployment_id, "phase": view.phase, "url": view.url}
    raise ToolFailure(f"Unknown tool: {name}")


def call_tool_text(name: str, arguments: Any, api: ControlPlane, secret: str) -> str:
    payload = call_tool(name, arguments, api)
    text = json.dumps(payload)
    if secret and secret in text:
        text = text.replace(secret, "***")
    return text
