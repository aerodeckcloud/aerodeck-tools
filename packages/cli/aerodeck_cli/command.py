"""`aerodeck login` and `aerodeck deploy`."""

from __future__ import annotations

import argparse
import getpass
from collections.abc import Mapping
from pathlib import Path

from aerodeck_cli.blueprint import read_launch_spec
from aerodeck_cli.client import (
    ControlPlane,
    LinkedRepository,
    is_failure_line,
    plane_for,
    redact,
)
from aerodeck_cli.config import load_config
from aerodeck_cli.credentials import credential_path, save_credential
from aerodeck_cli.errors import CliError
from aerodeck_cli.inspect_repo import inspect_directory
from aerodeck_cli.repo import normalize_github_repo, origin_github_repo

LOGIN_HINT = "Run aerodeck login."
FAILED = "Deployment failed"
LIVE = "LIVE"
NOT_LIVE = "Provision was not started. This deployment is not live."
_DONE = "Done"
# The empty-log stub. A worker publishes Done only after provision finishes, and
# that write is separate from the success line, so Done without the success line
# is still live. This exact sequence is the only Done that is not.
_STUB = ("Initializing Terraform...", "Provisioning K3s...", _DONE)
_SAVED = "Token saved. It will not be printed."
_PASTE = "Paste a token from Profile and Security."


def run_login(credential: str, path: Path, stdout, stderr) -> int:  # noqa: ANN001
    secret = credential.strip()
    if not secret or any(char in secret for char in "\r\n"):
        stderr.write(f"{_PASTE}\n")
        return 1
    save_credential(path, secret)
    stdout.write(f"{_SAVED}\n")
    return 0


def run_deploy(
    *,
    directory: Path,
    repo_url: str | None,
    project_id: str | None,
    environment_id: str | None,
    api: ControlPlane,
    credential: str,
    stdout,
    stderr,
) -> int:
    inspected = inspect_directory(directory)
    _write(stdout, inspected, credential)
    if inspected == "This directory was not found.":
        return 1
    if (project_id is None) ^ (environment_id is None):
        _write(stderr, "project_id and environment_id must both be set or both omitted.", credential)
        return 1
    try:
        remote = normalize_github_repo(repo_url) if repo_url else origin_github_repo(directory)
        spec = read_launch_spec(directory, remote)
        started = api.deploy(remote, project_id, environment_id, spec)
    except CliError as exc:
        _write(stderr, exc.message, credential)
        return 1
    if isinstance(started, LinkedRepository):
        _write(stdout, started.message, credential)
        return 0
    _write(stdout, started.deployment_id, credential)
    _write(stdout, started.phase, credential)
    _write(stdout, started.url, credential)
    seen: list[str] = []
    try:
        lines = api.stream(started.deployment_id)
        for line in lines:
            _write(stdout, line, credential)
            seen.append(line)
            if is_failure_line(line):
                _write(stderr, FAILED, credential)
                return 1
            if line == _DONE:
                if tuple(seen) == _STUB:
                    _write(stderr, NOT_LIVE, credential)
                    return 1
                _write(stdout, LIVE, credential)
                return 0
    except CliError as exc:
        _write(stderr, exc.message, credential)
        return 1
    _write(stderr, "The log stream ended without a completion marker.", credential)
    return 1


def _write(stream, text: str, credential: str) -> None:  # noqa: ANN001
    stream.write(f"{redact(text, credential)}\n")


def main(
    argv: list[str] | None = None,
    *,
    stdin=None,  # noqa: ANN001
    stdout=None,  # noqa: ANN001
    stderr=None,  # noqa: ANN001
    env: Mapping[str, str] | None = None,
    home: Path | None = None,
    api: ControlPlane | None = None,
) -> int:
    import sys

    stdin = sys.stdin if stdin is None else stdin
    stdout = sys.stdout if stdout is None else stdout
    stderr = sys.stderr if stderr is None else stderr
    home = Path.home() if home is None else home
    stored_at = credential_path(home)

    parser = argparse.ArgumentParser(prog="aerodeck")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("login", help="Save an API token for later deploys")

    deploy = sub.add_parser("deploy", help="Inspect this repo, deploy it, and stream logs")
    deploy.add_argument("--repo", default=None)
    deploy.add_argument("--directory", default=".")
    deploy.add_argument("--project-id", default=None)
    deploy.add_argument("--environment-id", default=None)

    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:
        return int(exc.code) if isinstance(exc.code, int) else 2

    if args.command == "login":
        pasted = _read_secret(stdin)
        return run_login(pasted, stored_at, stdout, stderr)

    try:
        config = load_config(env, credential_path=stored_at)
    except CliError as exc:
        stderr.write(f"{exc.message}\n")
        return 1
    if not config.credential:
        stderr.write(f"{LOGIN_HINT}\n")
        return 1
    plane = api if api is not None else plane_for(config)
    try:
        return run_deploy(
            directory=Path(args.directory),
            repo_url=args.repo,
            project_id=args.project_id,
            environment_id=args.environment_id,
            api=plane,
            credential=config.credential,
            stdout=stdout,
            stderr=stderr,
        )
    except CliError as exc:
        stderr.write(f"{redact(exc.message, config.credential)}\n")
        return 1


def _read_secret(stdin) -> str:  # noqa: ANN001
    if hasattr(stdin, "isatty") and stdin.isatty():
        return getpass.getpass("Paste your AeroDeck API token: ")
    # One line. read() would wait until the caller closes stdin.
    return stdin.readline()
