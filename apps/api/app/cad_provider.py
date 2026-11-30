"""Select the CAD reasoning engine without changing legacy chat transport."""

from __future__ import annotations

import os


def uses_codex() -> bool:
    return os.environ.get("JOYNIU_CAD_PROVIDER", "relay").strip().casefold() == "codex"


def uses_direct() -> bool:
    return os.environ.get("JOYNIU_CAD_PROVIDER", "relay").strip().casefold() in {"direct", "openai"}


def configured_cad_provider():
    if uses_codex():
        from .cad_codex_provider import CodexCadProvider
        return CodexCadProvider()
    if uses_direct():
        from .cad_direct_provider import DirectResponsesCadProvider
        return DirectResponsesCadProvider()
    return None


def cad_provider_status():
    provider = configured_cad_provider()
    return dict(provider.provider_info) if provider is not None else None


def provider_details(provider=None):
    from . import ai_proxy
    return dict(getattr(provider, "provider_info", {
        "mode": "remote", "model": ai_proxy._model(), "reasoningEffort": ai_proxy._reasoning_effort(),
    }))


def provider_is_configured(provider=None) -> bool:
    """Query readiness through instrumentation without invoking a model."""
    from . import ai_proxy
    if provider is None or provider is ai_proxy._call_provider:
        return ai_proxy._provider_configured()
    check = getattr(provider, "is_configured", None)
    if callable(check):
        return bool(check())
    metadata = getattr(provider, "provider_info", None)
    if isinstance(metadata, dict) and type(metadata.get("configured")) is bool:
        return metadata["configured"]
    # Explicit test/integration providers need not use the remote relay.
    return True


def same_reading_engine(reading, current):
    previous = reading.get("provider") if isinstance(reading, dict) else None
    if not isinstance(previous, dict) or not previous.get("model"):
        # Legacy injected readers had no engine metadata. They cannot stand
        # in for a fresh reading after explicitly selecting the Codex engine.
        return current.get("mode") != "codex"
    prev_name = previous.get("name")
    curr_name = current.get("name")
    if isinstance(prev_name, str) and prev_name and isinstance(curr_name, str) and curr_name:
        if prev_name != curr_name:
            return False
    return (previous.get("mode", "remote") == current.get("mode", "remote")
            and previous.get("model") == current.get("model"))
