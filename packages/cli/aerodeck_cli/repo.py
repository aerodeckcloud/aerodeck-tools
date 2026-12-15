"""Turn a working tree or a pasted URL into a GitHub repository URL."""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

from aerodeck_cli.errors import CliError

_HTTPS = re.compile(r"^https?://github\.com/([^/\s]+)/([^/\s]+?)(?:\.git)?/?$")
_SSH = re.compile(r"^(?:ssh://)?git@github\.com[:/]([^/\s]+)/([^/\s]+?)(?:\.git)?/?$")


def normalize_github_repo(value: str) -> str:
    text = value.strip()
    if not text or any(char in text for char in "\r\n\t"):
        raise CliError("The repository URL must be a GitHub repository.")
    without_userinfo = re.sub(r"^(https?://)[^/@\s]+@", r"\1", text)
    match = _HTTPS.match(without_userinfo) or _SSH.match(without_userinfo)
    if match is None:
        raise CliError("The repository URL must be a GitHub repository.")
    owner, repo = match.group(1), match.group(2)
    return f"https://github.com/{owner}/{repo}"


def origin_github_repo(directory: Path) -> str:
    completed = subprocess.run(
        ["git", "-C", str(directory), "remote", "get-url", "origin"],
        check=False,
        capture_output=True,
        text=True,
    )
    remote = completed.stdout.strip()
    if completed.returncode != 0 or not remote:
        raise CliError("This directory has no GitHub origin. Pass --repo.")
    return normalize_github_repo(remote)
