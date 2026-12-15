"""Environment for the editor process. The credential is never included in repr."""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass

from aerodeck_mcp.shared_path import install

install()

from aerodeck_api.transport import EndpointError, load_endpoint  # noqa: E402


class ConfigError(RuntimeError):
    """The process cannot start because required environment is missing."""


@dataclass(frozen=True, slots=True)
class ServerConfig:
    api_url: str | None
    credential: str
    mock: bool

    def __repr__(self) -> str:
        return f"ServerConfig(api_url={self.api_url!r}, mock={self.mock})"


def load_config(env: Mapping[str, str] | None = None) -> ServerConfig:
    source = os.environ if env is None else env
    try:
        endpoint = load_endpoint(source, mock_name="AERODECK_MCP_MOCK")
    except EndpointError as exc:
        raise ConfigError(str(exc)) from None
    if not endpoint.credential:
        raise ConfigError("Missing AeroDeck API token: set AERODECK_TOKEN or AERODECK_API_TOKEN.")
    return ServerConfig(
        api_url=endpoint.api_url,
        credential=endpoint.credential,
        mock=endpoint.mock,
    )
