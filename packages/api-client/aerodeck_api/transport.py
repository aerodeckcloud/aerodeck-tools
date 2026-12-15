"""Redirect refusal, credential redaction, and environment loading.

The CLI and the editor process both call the control plane. This module is the
one copy of that transport so a fix is not applied in only one of them.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass
from urllib.parse import quote
from urllib.request import HTTPRedirectHandler, OpenerDirector, ProxyHandler, build_opener


class EndpointError(ValueError):
    """AERODECK_API_URL is present and not an http(s) URL."""


@dataclass(frozen=True, slots=True)
class Endpoint:
    api_url: str | None
    credential: str
    mock: bool


def load_endpoint(source: Mapping[str, str], *, mock_name: str) -> Endpoint:
    credential = (source.get("AERODECK_TOKEN") or source.get("AERODECK_API_TOKEN") or "").strip()
    raw_url = (source.get("AERODECK_API_URL") or "").strip().rstrip("/")
    if raw_url and not raw_url.startswith(("http://", "https://")):
        raise EndpointError("AERODECK_API_URL must start with http:// or https://.")
    explicit_mock = (source.get(mock_name) or "").strip().lower() in {"1", "true", "yes"}
    return Endpoint(api_url=raw_url or None, credential=credential, mock=explicit_mock or not raw_url)


def redact(text: str, secret: str) -> str:
    if secret and secret in text:
        return text.replace(secret, "***")
    return text


class _RefuseRedirects(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: ANN001
        return None


def opener() -> OpenerDirector:
    """No proxy and no redirect, so the bearer credential stays on AERODECK_API_URL."""
    return build_opener(ProxyHandler({}), _RefuseRedirects)


def quote_segment(value: str) -> str:
    encoded = quote(value, safe="")
    if not encoded:
        raise ValueError("deployment_id is required.")
    return encoded


def json_object(raw: bytes, secret: str) -> Mapping[str, object]:
    try:
        parsed = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise ValueError("The control plane returned an unreadable response.") from None
    if not isinstance(parsed, dict):
        raise ValueError("The control plane returned an unreadable response.")
    return {str(key): value for key, value in parsed.items() if secret not in str(key)}


def success_object(status: int, raw: bytes, secret: str) -> Mapping[str, object]:
    """Discard answers 204 with an empty body. Every other success is a JSON object."""
    if status == 204:
        return {}
    return json_object(raw, secret)


def error_detail(raw: bytes, secret: str) -> str:
    try:
        parsed = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return "The control plane rejected the call."
    if isinstance(parsed, dict):
        detail = parsed.get("detail")
        if isinstance(detail, str) and detail.strip():
            return redact(detail.strip(), secret)
    return "The control plane rejected the call."
