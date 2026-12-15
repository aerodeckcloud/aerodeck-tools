"""Build a launch plan from the local blueprint. Secret values are not copied."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path

from aerodeck_cli.errors import CliError

_UNREADABLE = "The blueprint could not be read."
_MAX_BYTES = 128 * 1024
_BLUEPRINTS = ("aerodeck.yaml", "aerodeck.yml", "aerodeck.json")
_COMPOSE = ("docker-compose.yaml", "docker-compose.yml", "compose.yaml", "compose.yml")
_ADDON_DEFAULTS = {
    "postgres": ("DATABASE_URL", "16"),
    "redis": ("REDIS_URL", "7"),
    "mongodb": ("MONGODB_URI", "7"),
}
_STRATEGIES = frozenset({"dockerfile", "compose", "auto"})
_EXPOSE = re.compile(r"^\s*EXPOSE\s+(\d+)(?:/tcp)?\b", re.IGNORECASE | re.MULTILINE)
_ENV_KEY = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,127}$")


@dataclass(frozen=True, slots=True)
class LaunchSpec:
    blueprint: dict[str, object]
    selected_addons: list[str]
    variables: list[dict[str, object]]


def read_launch_spec(directory: Path, repo_url: str) -> LaunchSpec:
    name = _repo_name(repo_url)
    explicit = _explicit_document(directory)
    if explicit is not None:
        return _from_document(explicit, repo_url, name, directory)
    return _from_files(directory, repo_url, name)


def _explicit_document(directory: Path) -> dict[str, object] | None:
    for filename in _BLUEPRINTS:
        path = directory / filename
        if not path.exists():
            continue
        return _load_document(path)
    return None


def _from_document(raw: dict[str, object], repo_url: str, name: str, directory: Path) -> LaunchSpec:
    build_raw = raw.get("build") if isinstance(raw.get("build"), dict) else {}
    strategy = build_raw.get("strategy", "dockerfile")
    if strategy not in _STRATEGIES:
        raise CliError(_UNREADABLE)
    if "port" in build_raw:
        port = _port(build_raw.get("port"))
    else:
        dockerfile = _dockerfile(directory)
        port = _exposed_port(dockerfile) if dockerfile is not None else 8000
    dockerfile = build_raw.get("dockerfile", "Dockerfile")
    if not isinstance(dockerfile, str) or not dockerfile.strip():
        raise CliError(_UNREADABLE)
    build: dict[str, object] = {
        "strategy": strategy,
        "dockerfile": dockerfile.strip(),
        "port": port,
    }
    compose_file = build_raw.get("compose_file")
    if isinstance(compose_file, str) and compose_file.strip():
        build["compose_file"] = compose_file.strip()
    service = build_raw.get("service")
    if isinstance(service, str) and service.strip():
        build["service"] = service.strip()
    declared = raw.get("name")
    app_name = declared.strip() if isinstance(declared, str) and declared.strip() else name
    addons = _addons(raw.get("addons"))
    variables, missing = _variables(raw.get("env"))
    if missing:
        raise CliError(f"This blueprint needs {', '.join(missing)} before it can deploy.")
    return LaunchSpec(
        blueprint={
            "version": 1,
            "name": app_name,
            "repo_url": repo_url,
            "build": build,
            "addons": addons,
        },
        selected_addons=[str(item["type"]) for item in addons],
        variables=variables,
    )


def _from_files(directory: Path, repo_url: str, name: str) -> LaunchSpec:
    dockerfile = _dockerfile(directory)
    compose = _compose(directory)
    port = _exposed_port(dockerfile) if dockerfile is not None else 8000
    if dockerfile is not None:
        strategy = "dockerfile"
    elif compose is not None:
        strategy = "compose"
    else:
        strategy = "auto"
    build: dict[str, object] = {"strategy": strategy, "dockerfile": "Dockerfile", "port": port}
    if compose is not None:
        build["compose_file"] = compose[0]
        if compose[1]:
            build["service"] = compose[1]
        addons = compose[2]
    else:
        addons = []
    return LaunchSpec(
        blueprint={
            "version": 1,
            "name": name,
            "repo_url": repo_url,
            "build": build,
            "addons": addons,
        },
        selected_addons=[str(item["type"]) for item in addons],
        variables=[],
    )


def _addons(raw: object) -> list[dict[str, str]]:
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise CliError(_UNREADABLE)
    found: list[dict[str, str]] = []
    seen: set[str] = set()
    for item in raw:
        if not isinstance(item, dict):
            raise CliError(_UNREADABLE)
        kind = item.get("type")
        if kind not in _ADDON_DEFAULTS or not isinstance(kind, str):
            raise CliError(_UNREADABLE)
        if kind in seen:
            continue
        seen.add(kind)
        default_env, default_version = _ADDON_DEFAULTS[kind]
        env_var = item.get("env_var") or default_env
        version = item.get("version") or default_version
        if not isinstance(env_var, str) or not _ENV_KEY.fullmatch(env_var):
            raise CliError(_UNREADABLE)
        if not isinstance(version, (str, int)) or not str(version).strip():
            raise CliError(_UNREADABLE)
        found.append({"type": kind, "env_var": env_var, "version": str(version).strip()})
    if len(found) > 3:
        raise CliError(_UNREADABLE)
    return found


def _variables(raw: object) -> tuple[list[dict[str, object]], list[str]]:
    if raw is None:
        return [], []
    if not isinstance(raw, list):
        raise CliError(_UNREADABLE)
    variables: list[dict[str, object]] = []
    missing: list[str] = []
    for item in raw:
        if not isinstance(item, dict) or not isinstance(item.get("key"), str):
            raise CliError(_UNREADABLE)
        key = item["key"]
        if not _ENV_KEY.fullmatch(key):
            raise CliError(_UNREADABLE)
        secret = _yaml_bool(item.get("secret"), False)
        required = _yaml_bool(item.get("required"), True)
        default = item.get("default")
        value = default if isinstance(default, (str, int)) and str(default) != "" else None
        if secret or value is None:
            if required:
                missing.append(key)
            continue
        variables.append({"key": key, "value": str(value), "secret": False, "redacted": False})
    return variables, missing


def _compose(directory: Path) -> tuple[str, str | None, list[dict[str, str]]] | None:
    for filename in _COMPOSE:
        path = directory / filename
        if not path.is_file() or path.is_symlink():
            continue
        try:
            parsed = _load_document(path)
        except CliError:
            continue
        services = parsed.get("services")
        if not isinstance(services, dict):
            continue
        app_service: str | None = None
        addons: list[dict[str, str]] = []
        seen: set[str] = set()
        for service_name, service in services.items():
            if not isinstance(service_name, str) or not isinstance(service, dict):
                continue
            image = str(service.get("image") or "").lower()
            kind = _image_addon(image)
            if kind is not None and kind not in seen:
                env_var, version = _ADDON_DEFAULTS[kind]
                addons.append({"type": kind, "env_var": env_var, "version": version})
                seen.add(kind)
            elif service.get("build") is not None and app_service is None:
                app_service = service_name
        return filename, app_service, addons
    return None


def _image_addon(image: str) -> str | None:
    if "postgres" in image:
        return "postgres"
    if "redis" in image:
        return "redis"
    if "mongo" in image:
        return "mongodb"
    return None


def _dockerfile(directory: Path) -> Path | None:
    for name in ("Dockerfile", "dockerfile"):
        path = directory / name
        if path.is_file() and not path.is_symlink():
            return path
    return None


def _exposed_port(path: Path) -> int:
    try:
        if path.stat().st_size > _MAX_BYTES:
            return 8000
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return 8000
    match = _EXPOSE.search(text)
    if match is None:
        return 8000
    try:
        return _port(int(match.group(1)))
    except CliError:
        return 8000


def _port(value: object) -> int:
    if isinstance(value, str) and value.isdigit():
        value = int(value)
    if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= 65535:
        raise CliError(_UNREADABLE)
    return value


def _repo_name(repo_url: str) -> str:
    name = repo_url.rstrip("/").rsplit("/", 1)[-1]
    if name.endswith(".git"):
        name = name[:-4]
    return name or "app"


def _load_document(path: Path) -> dict[str, object]:
    if path.is_symlink() or not path.is_file():
        raise CliError(_UNREADABLE)
    try:
        if path.stat().st_size > _MAX_BYTES:
            raise CliError(_UNREADABLE)
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise CliError(_UNREADABLE) from exc
    try:
        parsed = json.loads(text) if path.suffix == ".json" else _parse_yaml(text)
    except (json.JSONDecodeError, UnicodeError, ValueError) as exc:
        raise CliError(_UNREADABLE) from exc
    if not isinstance(parsed, dict):
        raise CliError(_UNREADABLE)
    return {str(key): value for key, value in parsed.items()}


def _parse_yaml(text: str) -> object:
    rows: list[tuple[int, str]] = []
    for raw in text.splitlines():
        if "\t" in raw:
            raise ValueError("tabs")
        stripped = _strip_comment(raw).rstrip()
        if not stripped.strip():
            continue
        rows.append((len(stripped) - len(stripped.lstrip(" ")), stripped.strip()))
    parsed, index = _parse_block(rows, 0, 0)
    if index != len(rows):
        raise ValueError("trailing")
    return parsed


def _parse_block(rows: list[tuple[int, str]], index: int, indent: int) -> tuple[object, int]:
    if index >= len(rows):
        return {}, index
    if rows[index][1].startswith("- "):
        return _parse_list(rows, index, indent)
    return _parse_map(rows, index, indent)


def _parse_map(rows: list[tuple[int, str]], index: int, indent: int) -> tuple[dict[str, object], int]:
    found: dict[str, object] = {}
    while index < len(rows) and rows[index][0] == indent and not rows[index][1].startswith("- "):
        key, _, value = rows[index][1].partition(":")
        key = key.strip()
        if not key or key.startswith("-"):
            raise ValueError("key")
        value = value.strip()
        index += 1
        if value == "" and index < len(rows) and rows[index][0] > indent:
            nested, index = _parse_block(rows, index, rows[index][0])
            found[key] = nested
        else:
            found[key] = _scalar(value)
    return found, index


def _parse_list(rows: list[tuple[int, str]], index: int, indent: int) -> tuple[list[object], int]:
    items: list[object] = []
    while index < len(rows) and rows[index][0] == indent and rows[index][1].startswith("- "):
        content = rows[index][1][2:].strip()
        index += 1
        nested: list[tuple[int, str]] = []
        while index < len(rows) and rows[index][0] > indent:
            nested.append(rows[index])
            index += 1
        if content[:1] in "{[" or ":" not in content:
            if nested:
                raise ValueError("item")
            items.append(_scalar(content))
            continue
        key, _, value = content.partition(":")
        child_indent = nested[0][0] if nested else indent + 2
        combined = [(child_indent, f"{key.strip()}:{value}")] + nested
        child, consumed = _parse_map(combined, 0, child_indent)
        if consumed != len(combined):
            raise ValueError("item")
        items.append(child)
    return items, index


def _scalar(text: str) -> object:
    if text in {"", "null", "~", "Null", "NULL"}:
        return None
    if text[:1] in "[{":
        value, end = _flow_value(text, 0)
        if _skip_ws(text, end) != len(text):
            raise ValueError("flow")
        return value
    if len(text) >= 2 and text[0] == text[-1] and text[0] in {'"', "'"}:
        body = text[1:-1]
        if text[0] == '"':
            body = body.replace(r"\"", '"').replace(r"\\", "\\")
        return body
    folded = text.lower()
    if folded in {"true", "yes", "on", "y"}:
        return True
    if folded in {"false", "no", "off", "n"}:
        return False
    if text[0] in "|>*&":
        raise ValueError("unsupported")
    if re.fullmatch(r"-?\d+", text):
        return int(text)
    return text


def _yaml_bool(value: object, default: bool) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str) and value.strip().lower() in {"true", "yes", "on", "y"}:
        return True
    if isinstance(value, str) and value.strip().lower() in {"false", "no", "off", "n"}:
        return False
    return default


def _flow_value(text: str, index: int) -> tuple[object, int]:
    index = _skip_ws(text, index)
    if index >= len(text):
        raise ValueError("flow")
    if text[index] == "[":
        return _flow_list(text, index)
    if text[index] == "{":
        return _flow_map(text, index)
    token, index = _flow_token(text, index, stop_at_colon=False)
    return _scalar(token), index


def _flow_list(text: str, index: int) -> tuple[list[object], int]:
    index += 1
    items: list[object] = []
    index = _skip_ws(text, index)
    if index < len(text) and text[index] == "]":
        return items, index + 1
    while index < len(text):
        item, index = _flow_value(text, index)
        items.append(item)
        index = _skip_ws(text, index)
        if index < len(text) and text[index] == ",":
            index = _skip_ws(text, index + 1)
            if index < len(text) and text[index] == "]":
                return items, index + 1
            continue
        if index < len(text) and text[index] == "]":
            return items, index + 1
        raise ValueError("flow")
    raise ValueError("flow")


def _flow_map(text: str, index: int) -> tuple[dict[str, object], int]:
    index += 1
    found: dict[str, object] = {}
    index = _skip_ws(text, index)
    if index < len(text) and text[index] == "}":
        return found, index + 1
    while index < len(text):
        token, index = _flow_token(text, index, stop_at_colon=True)
        key = _scalar(token)
        if not isinstance(key, str) or not key:
            raise ValueError("flow")
        index = _skip_ws(text, index)
        if index >= len(text) or text[index] != ":":
            raise ValueError("flow")
        value, index = _flow_value(text, index + 1)
        found[key] = value
        index = _skip_ws(text, index)
        if index < len(text) and text[index] == ",":
            index = _skip_ws(text, index + 1)
            if index < len(text) and text[index] == "}":
                return found, index + 1
            continue
        if index < len(text) and text[index] == "}":
            return found, index + 1
        raise ValueError("flow")
    raise ValueError("flow")


def _flow_token(text: str, index: int, *, stop_at_colon: bool) -> tuple[str, int]:
    index = _skip_ws(text, index)
    if index >= len(text):
        raise ValueError("flow")
    if text[index] in {'"', "'"}:
        quote = text[index]
        cursor = index + 1
        while cursor < len(text):
            if text[cursor] == "\\" and quote == '"':
                cursor += 2
                continue
            if text[cursor] == quote:
                return text[index : cursor + 1], cursor + 1
            cursor += 1
        raise ValueError("flow")
    stops = ",[]{}:" if stop_at_colon else ",[]{}"
    cursor = index
    while cursor < len(text) and text[cursor] not in stops:
        # A missing comma would glue the next key onto this value and hide secret.
        if not stop_at_colon and text[cursor].isspace() and _looks_like_flow_key(text, cursor):
            raise ValueError("flow")
        cursor += 1
    token = text[index:cursor].strip()
    if not token:
        raise ValueError("flow")
    return token, cursor


def _looks_like_flow_key(text: str, index: int) -> bool:
    """True when the next token is a flow key, including a quoted key or a spaced colon.

    A colon followed by a non-space stays inside the plain value, as in ``note:https://example.com``.
    """
    cursor = _skip_ws(text, index)
    if cursor >= len(text):
        return False
    if text[cursor] in {'"', "'"}:
        quote = text[cursor]
        cursor += 1
        while cursor < len(text) and text[cursor] != quote:
            if text[cursor] == "\\" and quote == '"':
                cursor += 2
                continue
            cursor += 1
        if cursor >= len(text):
            return False
        cursor += 1
    else:
        start = cursor
        while cursor < len(text) and (text[cursor].isalnum() or text[cursor] in "_-"):
            cursor += 1
        if cursor == start:
            return False
    cursor = _skip_ws(text, cursor)
    if cursor >= len(text) or text[cursor] != ":":
        return False
    after = cursor + 1
    return after >= len(text) or text[after].isspace() or text[after] in ",}]"


def _skip_ws(text: str, index: int) -> int:
    while index < len(text) and text[index].isspace():
        index += 1
    return index


def _strip_comment(text: str) -> str:
    quote = ""
    for index, char in enumerate(text):
        if quote:
            if char == quote and text[index - 1] != "\\":
                quote = ""
            continue
        if char in {'"', "'"}:
            quote = char
            continue
        if char == "#" and (index == 0 or text[index - 1].isspace()):
            return text[:index]
    return text
