"""Environment for the CLI. The credential is never included in repr."""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from aerodeck_cli.credentials import load_credential
from aerodeck_cli.errors import CliError
from aerodeck_cli.shared_path import install

install()

from aerodeck_api.transport import EndpointError, load_endpoint  # noqa: E402


@dataclass(frozen=True, slots=True)
class CliConfig:
    api_url: str | None
    credential: str
    mock: bool

    def __repr__(self) -> str:
        return f"CliConfig(api_url={self.api_url!r}, mock={self.mock})"


def load_config(
    env: Mapping[str, str] | None = None,
    *,
    credential_path: Path | None = None,
) -> CliConfig:
    source = os.environ if env is None else env
    try:
        endpoint = load_endpoint(source, mock_name="AERODECK_CLI_MOCK")
    except EndpointError as exc:
        raise CliError(str(exc)) from None
    credential = endpoint.credential
    if not credential and credential_path is not None:
        credential = load_credential(credential_path)
    return CliConfig(api_url=endpoint.api_url, credential=credential, mock=endpoint.mock)
