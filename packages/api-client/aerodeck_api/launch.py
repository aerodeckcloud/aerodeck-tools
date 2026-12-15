"""Draft, scan, and launch. POST /deployments only records a row."""

from __future__ import annotations

from collections.abc import Callable, Mapping

from aerodeck_api.transport import quote_segment

SCAN_TIMEOUT = 90.0
FINDINGS = "Dependency findings must be acknowledged before deploying."
SCAN_STOPPED = "The dependency scan did not complete."
_MISSING = "The control plane response did not include a deployment."
_LAUNCHABLE = frozenset({"no_manifest", "no_advisories"})

Request = Callable[..., tuple[int, Mapping[str, object]]]


class LaunchStopped(Exception):
    """The draft cannot be launched. Discard it when an id exists."""

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


def queue_provision(
    request: Request,
    *,
    repo_url: str,
    project_id: str | None,
    environment_id: str | None,
    plan_for: Callable[[str], Mapping[str, object]],
    missing_target: str,
) -> tuple[str, Mapping[str, object]]:
    """Return ("linked", body) or ("launched", body)."""
    if project_id is None or environment_id is None:
        raise LaunchStopped(missing_target)
    status, payload = request(
        "POST",
        "/api/v1/deployments/draft",
        {"repo_url": repo_url, "plan": plan_for("build")},
    )
    if status == 200:
        return "linked", payload
    deployment_id = _draft_id(payload)
    try:
        _allow_launch(request, deployment_id)
        _, launched = request(
            "POST",
            f"/api/v1/deployments/{_segment(deployment_id)}/launch",
            {
                "plan": plan_for("launch"),
                "project_id": project_id,
                "environment_id": environment_id,
            },
        )
    except LaunchStopped as stopped:
        _discard(request, deployment_id, stopped)
        raise
    return "launched", launched


def _allow_launch(request: Request, deployment_id: str) -> None:
    _, payload = request(
        "POST",
        f"/api/v1/deployments/{_segment(deployment_id)}/security/scan",
        None,
        SCAN_TIMEOUT,
    )
    outcome = payload.get("outcome")
    if outcome in _LAUNCHABLE:
        return
    if outcome == "findings":
        raise LaunchStopped(FINDINGS)
    raise LaunchStopped(SCAN_STOPPED)


def _discard(request: Request, deployment_id: str, stopped: LaunchStopped) -> None:
    try:
        request("POST", f"/api/v1/deployments/{_segment(deployment_id)}/discard", None)
    except LaunchStopped:
        return
    except Exception as discard_error:
        raise LaunchStopped(f"{stopped.message} The draft could not be discarded.") from discard_error


def _draft_id(payload: Mapping[str, object]) -> str:
    deployment = payload.get("deployment")
    if not isinstance(deployment, Mapping):
        raise LaunchStopped(_MISSING)
    raw_id = deployment.get("id")
    if not isinstance(raw_id, str) or not raw_id:
        raise LaunchStopped(_MISSING)
    return raw_id


def _segment(value: str) -> str:
    try:
        return quote_segment(value)
    except ValueError as exc:
        raise LaunchStopped(str(exc)) from None
