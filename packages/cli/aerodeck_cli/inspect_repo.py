"""Local blueprint check before a deploy. File contents are not read or printed."""

from __future__ import annotations

from pathlib import Path

_BLUEPRINTS = ("aerodeck.yaml", "aerodeck.yml")
_DOCKERFILE = "Dockerfile"


def inspect_directory(directory: Path) -> str:
    if not directory.is_dir():
        return "This directory was not found."
    for name in _BLUEPRINTS:
        if (directory / name).is_file():
            return f"Inspected {name}."
    if (directory / _DOCKERFILE).is_file() or (directory / "dockerfile").is_file():
        return "Inspected Dockerfile."
    return "No aerodeck.yaml or Dockerfile was found in this directory."
