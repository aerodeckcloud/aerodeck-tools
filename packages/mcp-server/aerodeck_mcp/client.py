"""Control-plane calls. A mock is used when no API URL is configured."""

from __future__ import annotations

import json
import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Protocol
from urllib.error import HTTPError, URLError
from urllib.request import Request

from aerodeck_mcp.shared_path import install

install()

from aerodeck_api.transport import (  # noqa: E402
    error_detail,
    json_object,
    opener,
    quote_segment,
    redact,
)
from aerodeck_mcp.config import ServerConfig  # noqa: E402


_NEED_TARGET = "Pass project_id and environment_id to start provision."
# Git clone is allowed 45 seconds and the advisory query 30 seconds.
SCAN_TIMEOUT = 90.0
_FINDINGS = "Dependency findings must be acknowledged before deploying."
_SCAN_STOPPED = "The dependency scan did not complete."
_LAUNCHABLE = frozenset({"no_manifest", "no_advisories"})


class ToolFailure(Exception):
    """A tool ran and the control plane refused or could not be reached."""

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


@dataclass(frozen=True, slots=True)
class DeploymentView:
    deployment_id: str
    phase: str
    url: str


@dataclass(frozen=True, slots=True)
class LogView:
    deployment_id: str
    lines: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class LinkedRepository:
    """The repository is already linked. This is not a deployment id."""

    name: str
    repo_url: str
    message: str


_ALREADY_LINKED = "This repository is already linked. No new deployment was started."


class ControlPlane(Protocol):
    def deploy(
        self, repo_url: str, project_id: str | None, environment_id: str | None
    ) -> DeploymentView | LinkedRepository: ...

    def status(self, deployment_id: str) -> DeploymentView: ...

    def logs(self, deployment_id: str) -> LogView: ...

    def rollback(self, deployment_id: str) -> DeploymentView: ...


class MockControlPlane:
    """In-memory answers. The credential is not stored and no network call is made."""

    def __init__(self, api_url: str = "http://127.0.0.1:8000") -> None:
        self._api_url = api_url.rstrip("/")
        self._rows: dict[str, str] = {}

    def _view(self, deployment_id: str, phase: str) -> DeploymentView:
        return DeploymentView(
            deployment_id=deployment_id,
            phase=phase,
            url=f"{self._api_url}/api/v1/deployments/{deployment_id}",
        )

    def deploy(
        self, repo_url: str, project_id: str | None, environment_id: str | None
    ) -> DeploymentView:
        del repo_url, project_id, environment_id
        deployment_id = str(uuid.uuid4())
        self._rows[deployment_id] = "queued"
        return self._view(deployment_id, "queued")

    def status(self, deployment_id: str) -> DeploymentView:
        phase = self._rows.get(deployment_id)
        if phase is None:
            raise ToolFailure("Deployment not found.")
        return self._view(deployment_id, phase)

    def logs(self, deployment_id: str) -> LogView:
        if deployment_id not in self._rows:
            raise ToolFailure("Deployment not found.")
        return LogView(deployment_id=deployment_id, lines=("Connecting", "Done"))

    def rollback(self, deployment_id: str) -> DeploymentView:
        if deployment_id not in self._rows:
            raise ToolFailure("Deployment not found.")
        created = str(uuid.uuid4())
        self._rows[created] = "queued"
        return self._view(created, "queued")


class HttpControlPlane:
    def __init__(self, config: ServerConfig, timeout: float = 15.0) -> None:
        if not config.api_url:
            raise ToolFailure("AERODECK_API_URL is not set.")
        self._base = config.api_url
        self._credential = config.credential
        self._timeout = timeout
        self._opener = opener()

    def deploy(
        self, repo_url: str, project_id: str | None, environment_id: str | None
    ) -> DeploymentView | LinkedRepository:
        # POST /deployments only stores a row. Launch is what queues provision.
        if project_id is None or environment_id is None:
            raise ToolFailure(_NEED_TARGET)
        status, payload = self._request(
            "POST",
            "/api/v1/deployments/draft",
            {"repo_url": repo_url, "plan": _plan(repo_url, "build")},
        )
        if status == 200:
            return _linked_repository(payload)
        deployment_id = _draft_id(payload)
        try:
            self._allow_launch(deployment_id)
            _, launched = self._request(
                "POST",
                f"/api/v1/deployments/{_segment(deployment_id)}/launch",
                {
                    "plan": _plan(repo_url, "launch"),
                    "project_id": project_id,
                    "environment_id": environment_id,
                },
            )
        except ToolFailure:
            self._discard(deployment_id)
            raise
        return self._deployment(launched, fallback_id=deployment_id)

    def _allow_launch(self, deployment_id: str) -> None:
        _, payload = self._request(
            "POST",
            f"/api/v1/deployments/{_segment(deployment_id)}/security/scan",
            None,
            timeout=SCAN_TIMEOUT,
        )
        outcome = payload.get("outcome")
        if outcome in _LAUNCHABLE:
            return
        if outcome == "findings":
            raise ToolFailure(_FINDINGS)
        raise ToolFailure(_SCAN_STOPPED)

    def _discard(self, deployment_id: str) -> None:
        try:
            self._request("POST", f"/api/v1/deployments/{_segment(deployment_id)}/discard", None)
        except ToolFailure:
            return

    def status(self, deployment_id: str) -> DeploymentView:
        _, payload = self._request("GET", f"/api/v1/deployments/{_segment(deployment_id)}", None)
        return self._deployment(payload, fallback_id=deployment_id)

    def logs(self, deployment_id: str) -> LogView:
        _, payload = self._request(
            "GET",
            f"/api/v1/deployments/{_segment(deployment_id)}/runtime-logs?tail=100",
            None,
        )
        raw_lines = payload.get("lines")
        lines: list[str] = []
        if isinstance(raw_lines, list):
            lines = [str(line) for line in raw_lines if str(line)]
        error = payload.get("error")
        if isinstance(error, str) and error and not lines:
            raise ToolFailure(redact(error, self._credential))
        return LogView(deployment_id=deployment_id, lines=tuple(lines))

    def rollback(self, deployment_id: str) -> DeploymentView:
        _, payload = self._request(
            "POST", f"/api/v1/deployments/{_segment(deployment_id)}/rollback", {}
        )
        return self._deployment(payload)

    def _deployment(self, payload: Mapping[str, object], fallback_id: str | None = None) -> DeploymentView:
        raw_id = payload.get("id")
        deployment_id = raw_id if isinstance(raw_id, str) and raw_id else fallback_id
        if not deployment_id:
            raise ToolFailure("The control plane response did not include a deployment id.")
        phase = payload.get("status")
        if not isinstance(phase, str) or not phase:
            raise ToolFailure("The control plane response did not include a deployment status.")
        return DeploymentView(
            deployment_id=deployment_id,
            phase=phase,
            url=f"{self._base}/api/v1/deployments/{deployment_id}",
        )

    def _request(
        self,
        method: str,
        path: str,
        body: Mapping[str, object] | None,
        timeout: float | None = None,
    ) -> tuple[int, Mapping[str, object]]:
        data = None if body is None else json.dumps(body).encode("utf-8")
        request = Request(
            f"{self._base}{path}",
            data=data,
            method=method,
            headers={
                "Authorization": f"Bearer {self._credential}",
                "Accept": "application/json",
                **({"Content-Type": "application/json"} if data is not None else {}),
            },
        )
        try:
            with self._opener.open(request, timeout=self._timeout if timeout is None else timeout) as response:
                raw = response.read()
                status = int(response.status)
        except HTTPError as exc:
            detail = error_detail(exc.read(), self._credential)
            raise ToolFailure(detail) from None
        except URLError as exc:
            reason = redact(str(exc.reason), self._credential)
            raise ToolFailure(f"Could not reach the control plane: {reason}") from None
        except TimeoutError:
            raise ToolFailure("The control plane did not answer in time.") from None
        except Exception:
            raise ToolFailure("The control plane call could not be sent.") from None
        try:
            payload = json_object(raw, self._credential)
        except ValueError as exc:
            raise ToolFailure(str(exc)) from None
        return status, payload


def _plan(repo_url: str, step: str) -> dict[str, object]:
    """Default launch plan. This process does not have the repository files."""
    name = repo_url.rstrip("/").rsplit("/", 1)[-1]
    if name.endswith(".git"):
        name = name[: -len(".git")]
    return {
        "step": step,
        "blueprint": {
            "version": 1,
            "name": name or "app",
            "repo_url": repo_url,
            "build": {"strategy": "auto", "dockerfile": "Dockerfile", "port": 8000},
            "addons": [],
        },
    }


def _draft_id(payload: Mapping[str, object]) -> str:
    deployment = payload.get("deployment")
    if not isinstance(deployment, Mapping):
        raise ToolFailure("The control plane response did not include a deployment.")
    raw_id = deployment.get("id")
    if not isinstance(raw_id, str) or not raw_id:
        raise ToolFailure("The control plane response did not include a deployment.")
    return raw_id


def _segment(value: str) -> str:
    try:
        return quote_segment(value)
    except ValueError as exc:
        raise ToolFailure(str(exc)) from None


def _linked_repository(payload: Mapping[str, object]) -> LinkedRepository:
    name = payload.get("name")
    repo_url = payload.get("repo_url")
    return LinkedRepository(
        name=name if isinstance(name, str) else "",
        repo_url=repo_url if isinstance(repo_url, str) else "",
        message=_ALREADY_LINKED,
    )


def control_plane_for(config: ServerConfig) -> ControlPlane:
    if config.mock or not config.api_url:
        return MockControlPlane(config.api_url or "http://127.0.0.1:8000")
    return HttpControlPlane(config)
