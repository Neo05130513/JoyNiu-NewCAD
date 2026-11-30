"""Direct Responses API provider for CAD requests without CLI/relay coupling."""

from __future__ import annotations

import http.client
import json
import os
from pathlib import Path
import re
from typing import Any, Callable, Mapping
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
import urllib.request

from . import ai_proxy
from .ai_proxy import (
    AIProviderHTTPError,
    AIProviderNotConfigured,
    AIProviderTransportError,
    AIProxyError,
)
from .cad_codex_provider import _proxy_url


DEFAULT_DIRECT_BASE_URL = "https://api.openai.com/v1"
DEFAULT_DIRECT_MODEL = "gpt-5.4"
_MODEL_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/-]{0,127}$")
_EFFORTS = frozenset({"none", "minimal", "low", "medium", "high", "xhigh", "max", "ultra"})
_MAX_KEY_FILE_BYTES = 64 * 1024


def model_name() -> str:
    value = os.environ.get("JOYNIU_CAD_DIRECT_MODEL", DEFAULT_DIRECT_MODEL).strip() or DEFAULT_DIRECT_MODEL
    if not _MODEL_RE.fullmatch(value):
        raise AIProxyError("CAD direct provider model is invalid")
    return value


def reasoning_effort() -> str:
    override = os.environ.get("JOYNIU_CAD_DIRECT_REASONING_EFFORT", "").strip().casefold()
    if override in _EFFORTS:
        return override
    return ai_proxy._reasoning_effort()


def base_url() -> str:
    raw = os.environ.get("JOYNIU_CAD_DIRECT_BASE_URL", DEFAULT_DIRECT_BASE_URL).strip().rstrip("/")
    if not raw or len(raw) > 2048 or any(ord(ch) <= 32 or ord(ch) == 127 for ch in raw):
        raise AIProxyError("CAD direct provider base URL is invalid")
    parsed = urlsplit(raw)
    if not parsed.hostname or parsed.username or parsed.password or "?" in raw or "#" in raw:
        raise AIProxyError("CAD direct provider base URL is invalid")
    insecure_allowed = os.environ.get("JOYNIU_AI_ALLOW_INSECURE_BASE_URL", "").strip().casefold() in {
        "1", "true", "yes",
    }
    if parsed.scheme == "https":
        return raw
    if parsed.scheme == "http" and insecure_allowed:
        return raw
    raise AIProxyError("CAD direct provider base URL must use HTTPS")


def _api_key() -> str:
    inline = os.environ.get("JOYNIU_CAD_DIRECT_API_KEY", "").strip()
    if inline:
        extracted = ai_proxy._extract_key(inline, allow_plain=True)
        if extracted:
            return extracted

    key_file = os.environ.get("JOYNIU_CAD_DIRECT_API_KEY_FILE", "").strip()
    if key_file:
        path = Path(key_file).expanduser()
        try:
            with path.open("rb") as handle:
                raw = handle.read(_MAX_KEY_FILE_BYTES + 1)
            if len(raw) <= _MAX_KEY_FILE_BYTES:
                extracted = ai_proxy._extract_key(raw.decode("utf-8", errors="replace"), allow_plain=True)
                if extracted:
                    return extracted
        except OSError:
            pass
    raise AIProviderNotConfigured("Direct CAD API provider is not configured on the server")


def status() -> dict[str, Any]:
    try:
        resolved_model: str | None = model_name()
    except AIProxyError:
        resolved_model = None
    try:
        base_url()
        base_valid = True
    except AIProxyError:
        base_valid = False
    try:
        proxy = _proxy_url(os.environ.get("JOYNIU_CAD_DIRECT_PROXY_URL", ""))
        proxy_valid = True
    except AIProxyError:
        proxy = None
        proxy_valid = False
    try:
        _api_key()
        key_present = True
    except AIProxyError:
        key_present = False

    deployment = (
        "server"
        if os.environ.get("JOYNIU_ENV", "").strip().casefold() in {"production", "prod"}
        else "local"
    )
    return {
        "mode": "remote",
        "name": "direct-responses",
        "streaming": True,
        "model": resolved_model,
        "reasoningEffort": reasoning_effort(),
        "configured": bool(key_present and resolved_model and base_valid and proxy_valid),
        "authentication": "api-key",
        "proxyConfigured": bool(proxy),
        "deployment": deployment,
    }


def _open_request(
    request: urllib.request.Request,
    *,
    timeout: float,
    proxy_url: str | None,
):
    if proxy_url:
        opener = urllib.request.build_opener(
            urllib.request.ProxyHandler({"http": proxy_url, "https": proxy_url})
        )
        return opener.open(request, timeout=timeout)
    return urllib.request.urlopen(request, timeout=timeout)


class DirectResponsesCadProvider:
    """Stateless direct OpenAI Responses API adapter dedicated to CAD workloads."""

    supports_diagnostics = True

    @property
    def provider_info(self) -> dict[str, Any]:
        return status()

    def is_configured(self) -> bool:
        return bool(status().get("configured"))

    def __call__(
        self,
        body: Mapping[str, Any],
        timeout: float,
        on_message_update: Callable[[str], None] | None = None,
        *,
        on_diagnostics: Callable[[dict[str, Any]], None] | None = None,
    ) -> Mapping[str, Any]:
        api_key = _api_key()
        resolved_base = base_url()
        resolved_model = model_name()
        proxy = _proxy_url(os.environ.get("JOYNIU_CAD_DIRECT_PROXY_URL", ""))

        payload = dict(body)
        payload["model"] = resolved_model
        if "reasoning" not in payload:
            payload["reasoning"] = {"effort": reasoning_effort()}

        diagnostics = ai_proxy._ProviderDiagnostics(on_diagnostics)
        raw_body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        request = urllib.request.Request(
            f"{resolved_base}/responses",
            data=raw_body,
            headers={
                "Accept": "application/json" if payload.get("stream") is False else "text/event-stream",
                "Content-Type": "application/json",
                "Authorization": f"Bearer {api_key}",
            },
            method="POST",
        )
        try:
            with _open_request(request, timeout=timeout, proxy_url=proxy) as response:
                diagnostics.headers(getattr(response, "status", None))
                return ai_proxy._stream_payload(
                    response,
                    on_message_update=on_message_update,
                    _diagnostics=diagnostics,
                )
        except HTTPError as exc:
            diagnostics.headers(exc.code)
            error = AIProviderHTTPError(exc.code)
            diagnostics.failure(error)
            raise error from exc
        except (URLError, TimeoutError, OSError, http.client.IncompleteRead) as exc:
            nested_reason = getattr(exc, "reason", None)
            timed_out = isinstance(exc, TimeoutError) or isinstance(nested_reason, TimeoutError)
            error = AIProviderTransportError("timeout" if timed_out else "transport")
            diagnostics.failure(error)
            raise error from exc
        except AIProxyError as exc:
            diagnostics.failure(exc)
            raise
