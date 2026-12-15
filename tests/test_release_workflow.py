"""The release workflow stays a GitHub source archive and seeds v0.1.0."""

from __future__ import annotations

import json
import re
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
WORKFLOW = (REPO / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")
CONFIG = json.loads((REPO / ".releaserc.json").read_text(encoding="utf-8"))


def _code_lines(text: str) -> str:
    lines = []
    for raw in text.splitlines():
        stripped = raw.strip()
        if stripped.startswith("#"):
            continue
        lines.append(raw.split("#", 1)[0])
    return "\n".join(lines)


def main() -> None:
    code = _code_lines(WORKFLOW)
    if "pull_request" in code or "pull_request_target" in code:
        raise SystemExit("release.yml must not run on pull requests")
    for required in (
        "branches: [main]",
        "contents: read",
        "contents: write",
        "needs: test",
        "gh release create v0.1.0",
        "semantic-release@26.0.2",
        'node-version: "26"',
        "secrets.GITHUB_TOKEN",
    ):
        if required not in code:
            raise SystemExit(f"release.yml must contain {required!r}")
    if "npm publish" in code or "assets:" in code:
        raise SystemExit("release.yml must not publish a package or upload an extra asset")
    uses = re.findall(r"(?m)^\s+uses:\s+(\S+)", code)
    if not uses:
        raise SystemExit("release.yml must declare SHA-pinned actions")
    for spec in uses:
        pinned = spec.split("@", 1)[1] if "@" in spec else ""
        if not re.fullmatch(r"[0-9a-f]{40}", pinned):
            raise SystemExit(f"release.yml: action {spec} must be SHA-pinned")
    plugins = CONFIG["plugins"]
    names = [item if isinstance(item, str) else item[0] for item in plugins]
    if "@semantic-release/npm" in names or "@semantic-release/git" in names:
        raise SystemExit("semantic-release must not publish npm or commit to main")
    github = next(item for item in plugins if isinstance(item, list) and item[0] == "@semantic-release/github")
    if github[1].get("assets") != []:
        raise SystemExit("the GitHub release must not upload extra assets")
    analyzer = next(item for item in plugins if isinstance(item, list) and item[0] == "@semantic-release/commit-analyzer")
    rules = analyzer[1]["releaseRules"]
    if {"release": False} in rules:
        raise SystemExit("a release rule with no type matches every commit")
    if rules != [
        {"type": "feat", "release": "minor"},
        {"type": "fix", "release": "patch"},
        {"type": "perf", "release": False},
        {"revert": True, "release": False},
    ]:
        raise SystemExit("only feat and fix commits may cut a release")
    print("release workflow checks passed")


if __name__ == "__main__":
    main()
