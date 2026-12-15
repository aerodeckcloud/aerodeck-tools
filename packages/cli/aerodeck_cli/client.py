"""Control-plane calls. A mock is used when no API URL is configured."""

from __future__ import annotations

import json
import uuid
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from typing import Protocol
from urllib.error import HTTPError, URLError
from urllib.request import Request

from aerodeck_cli.blueprint import LaunchSpec
from aerodeck_cli.config import CliConfig
from aerodeck_cli.errors import CliError
from aerodeck_cli.shared_path import install

install()

from aerodeck_api.launch import SCAN_TIMEOUT, LaunchStopped, queue_provision  # noqa: E402
from aerodeck_api.transport import (  # noqa: E402
    error_detail,
    opener,
    quote_segment,
    redact,
    success_object,
)

_ALREADY_LINKED = "This repository is already linked. No new deployment was started."
_DONE = "Done"
_QUEUED = "Queued environment provision..."
_QUEUE_FAILED = "Provision queue failed"
_FAILED_PREFIX = "Provision failed:"
_FAILURE_LINE = "Provision failed: PermanentJobError"
_NEED_TARGET = "Pass --project-id and --environment-id to start provision."


def is_failure_line(line: str) -> bool:
    return line == _QUEUE_FAILED or line.startswith(_FAILED_PREFIX)


@dataclass(frozen=True, slots=True)
class DeploymentStarted:
    deployment_id: str
    phase: str
    url: str


@dataclass(frozen=True, slots=True)
class LinkedRepository:
    message: str = _ALREADY_LINKED


class ControlPlane(Protocol):
    def deploy(
        self,
        repo_url: str,
        project_id: str | None,
        environment_id: str | None,
        spec: LaunchSpec | None = None,
    ) -> DeploymentStarted | LinkedRepository: ...

    def stream(self, deployment_id: str) -> Iterator[str]: ...


class MockControlPlane:
    """In-memory answers. The credential is not stored and no network call is made."""

    def __init__(self, api_url: str = "http://127.0.0.1:8000", *, fail: bool = False) -> None:
        self._api_url = api_url.rstrip("/")
        self._fail = fail
        self._rows: dict[str, str] = {}

    def deploy(
        self,
        repo_url: str,
        project_id: str | None,
        environment_id: str | None,
        spec: LaunchSpec | None = None,
    ) -> DeploymentStarted:
        del repo_url, project_id, environment_id, spec
        deployment_id = str(uuid.uuid4())
        self._rows[deployment_id] = "queued"
        return DeploymentStarted(
            deployment_id=deployment_id,
            phase="queued",
            url=f"{self._api_url}/api/v1/deployments/{deployment_id}",
        )

    def stream(self, deployment_id: str) -> Iterator[str]:
        if deployment_id not in self._rows:
            raise CliError("Deployment not found.")
        if self._fail:
            yield _FAILURE_LINE
            return
        # Same shape as a queued provision whose success line was skipped.
        yield _QUEUED
        yield _DONE


class HttpControlPlane:
    def __init__(self, config: CliConfig, timeout: float = 15.0, stream_timeout: float | None = None) -> None:
        # None waits until the server closes the stream. Provision can be silent
        # longer than a short socket timeout, and the server sends no keepalive.
        if not config.api_url:
            raise CliError("AERODECK_API_URL is not set.")
        self._base = config.api_url
        self._credential = config.credential
        self._timeout = timeout
        self._stream_timeout = stream_timeout
        self._opener = opener()

    def __repr__(self) -> str:
        return f"HttpControlPlane(api_url={self._base!r})"

    def deploy(
        self,
        repo_url: str,
        project_id: str | None,
        environment_id: str | None,
        spec: LaunchSpec | None = None,
    ) -> DeploymentStarted | LinkedRepository:
        if spec is None:
            raise CliError("The blueprint could not be read.")
        try:
            kind, payload = queue_provision(
                self._stopped,
                repo_url=repo_url,
                project_id=project_id,
                environment_id=environment_id,
                plan_for=lambda step: _plan(spec, step),
                missing_target=_NEED_TARGET,
            )
        except LaunchStopped as exc:
            raise CliError(exc.message) from None
        if kind == "linked":
            return LinkedRepository()
        return _started(self._base, payload, _launched_id(payload))

    def _stopped(
        self,
        method: str,
        path: str,
        body: Mapping[str, object] | None,
        timeout: float | None = None,
    ) -> tuple[int, Mapping[str, object]]:
        try:
            return self._request(method, path, body, timeout=timeout)
        except CliError as exc:
            raise LaunchStopped(exc.message) from None

    def stream(self, deployment_id: str) -> Iterator[str]:
        path = f"/api/v1/deployments/{_segment(deployment_id)}/logs"
        request = self._build("GET", path, None)
        try:
            with self._opener.open(request, timeout=self._stream_timeout) as response:
                yield from _sse_lines(response, self._credential)
        except HTTPError as exc:
            raise CliError(error_detail(exc.read(), self._credential)) from None
        except URLError as exc:
            reason = redact(str(exc.reason), self._credential)
            raise CliError(f"Could not reach the control plane: {reason}") from None
        except TimeoutError:
            raise CliError("The control plane did not answer in time.") from None
        except CliError:
            raise
        except Exception:
            raise CliError("The control plane call could not be sent.") from None

    def _request(
        self,
        method: str,
        path: str,
        body: Mapping[str, object] | None,
        timeout: float | None = None,
    ) -> tuple[int, Mapping[str, object]]:
        status, raw = self._open(method, path, body, timeout)
        try:
            payload = success_object(status, raw, self._credential)
        except ValueError as exc:
            raise CliError(str(exc)) from None
        return status, payload

    def _open(
        self,
        method: str,
        path: str,
        body: Mapping[str, object] | None,
        timeout: float | None = None,
    ) -> tuple[int, bytes]:
        request = self._build(method, path, body)
        try:
            with self._opener.open(request, timeout=self._timeout if timeout is None else timeout) as response:
                return int(response.status), response.read()
        except HTTPError as exc:
            raise CliError(error_detail(exc.read(), self._credential)) from None
        except URLError as exc:
            reason = redact(str(exc.reason), self._credential)
            raise CliError(f"Could not reach the control plane: {reason}") from None
        except TimeoutError:
            raise CliError("The control plane did not answer in time.") from None
        except CliError:
            raise
        except Exception:
            raise CliError("The control plane call could not be sent.") from None

    def _build(self, method: str, path: str, body: Mapping[str, object] | None) -> Request:
        data = None if body is None else json.dumps(body).encode("utf-8")
        return Request(
            f"{self._base}{path}",
            data=data,
            method=method,
            headers={
                "Authorization": f"Bearer {self._credential}",
                "Accept": "application/json" if data is not None or method != "GET" else "text/event-stream",
                **({"Content-Type": "application/json"} if data is not None else {}),
            },
        )


def plane_for(config: CliConfig) -> ControlPlane:
    if config.mock or not config.api_url:
        return MockControlPlane(config.api_url or "http://127.0.0.1:8000")
    return HttpControlPlane(config)


def _plan(spec: LaunchSpec, step: str) -> dict[str, object]:
    body: dict[str, object] = {"step": step, "blueprint": spec.blueprint}
    if spec.selected_addons:
        body["selected_addons"] = list(spec.selected_addons)
    if spec.variables:
        body["variables"] = list(spec.variables)
    return body


def _launched_id(payload: Mapping[str, object]) -> str:
    raw_id = payload.get("id")
    if isinstance(raw_id, str) and raw_id:
        return raw_id
    raise CliError("The control plane response did not include a deployment.")


def _started(base: str, payload: Mapping[str, object], fallback_id: str) -> DeploymentStarted:
    raw_id = payload.get("id")
    deployment_id = raw_id if isinstance(raw_id, str) and raw_id else fallback_id
    phase = payload.get("status")
    if not isinstance(phase, str) or not phase:
        raise CliError("The control plane response did not include a deployment.")
    return DeploymentStarted(
        deployment_id=deployment_id,
        phase=phase,
        url=f"{base}/api/v1/deployments/{deployment_id}",
    )


def _segment(value: str) -> str:
    try:
        return quote_segment(value)
    except ValueError as exc:
        raise CliError(str(exc)) from None


def _sse_lines(response: object, secret: str) -> Iterator[str]:
    pending = ""
    emitted = 0
    while emitted < 10_000:
        raw = response.readline()  # type: ignore[attr-defined]
        if not raw:
            break
        pending += raw.decode("utf-8", errors="replace")
        while "\n\n" in pending and emitted < 10_000:
            frame, pending = pending.split("\n\n", 1)
            data = _frame_data(frame)
            if data == "":
                continue
            emitted += 1
            yield redact(data, secret)
    if pending.strip() and emitted < 10_000:
        data = _frame_data(pending)
        if data:
            yield redact(data, secret)


def _frame_data(frame: str) -> str:
    parts: list[str] = []
    for line in frame.splitlines():
        if line.startswith("data:"):
            parts.append(line[5:].lstrip(" "))
    return "\n".join(parts)
