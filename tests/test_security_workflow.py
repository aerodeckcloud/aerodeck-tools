"""The Trivy workflow stays pinned and fails on high secrets and CVEs."""

from __future__ import annotations

import re
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
WORKFLOW = (REPO / ".github" / "workflows" / "security-trivy.yml").read_text(encoding="utf-8")
TRIVY_YAML = (REPO / "trivy.yaml").read_text(encoding="utf-8")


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
    if "pull_request_target" in code:
        raise SystemExit("security-trivy.yml must not use pull_request_target")
    if "self-hosted" in code:
        raise SystemExit("security-trivy.yml must run on GitHub-hosted runners")
    for required in (
        "pull_request:",
        "contents: read",
        "scan-type: fs",
        "scanners: vuln,secret",
        "scan-type: config",
        "trivy-config: trivy.yaml",
        'exit-code: "1"',
    ):
        if required not in code:
            raise SystemExit(f"security-trivy.yml must contain {required!r}")
    uses = re.findall(r"(?m)^\s+uses:\s+(\S+)", code)
    if not uses:
        raise SystemExit("security-trivy.yml must declare SHA-pinned actions")
    for spec in uses:
        pinned = spec.split("@", 1)[1] if "@" in spec else ""
        if not re.fullmatch(r"[0-9a-f]{40}", pinned):
            raise SystemExit(f"security-trivy.yml: action {spec} must be SHA-pinned")
    for required in ("HIGH", "CRITICAL", "exit-code: 1"):
        if required not in TRIVY_YAML:
            raise SystemExit(f"trivy.yaml must contain {required!r}")
    print("trivy workflow checks passed")


if __name__ == "__main__":
    main()
