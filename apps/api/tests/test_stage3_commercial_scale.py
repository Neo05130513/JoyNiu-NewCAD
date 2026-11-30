"""Regression tests for Stage 3 direct provider, queue metrics, pruning CLI, and commercial readiness."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import importlib.util
import io
import json
from pathlib import Path
import sys
from types import SimpleNamespace
from urllib.error import HTTPError

from fastapi.testclient import TestClient
import pytest

from app import main as main_module
from app.admin_operations import AdminOperationsService
from app.ai_proxy import AIProviderHTTPError, AIProviderNotConfigured, AIProviderTransportError
from app.billing import BillingService
from app.billing_policy import BillingPolicyService
from app.cad_agent_store import CadRunStore
from app.cad_direct_provider import DirectResponsesCadProvider
from app.cad_job_registry import CadJobRegistry
from app.cad_provider import cad_provider_status, configured_cad_provider, same_reading_engine
from app.platform import AuthService
from app.support import SupportService


ROOT = Path(__file__).resolve().parents[3]
DEPLOY = ROOT / "deploy"


def _load_deploy_module(name: str, filename: str):
    spec = importlib.util.spec_from_file_location(name, DEPLOY / filename)
    module = importlib.util.module_from_spec(spec)
    sys.path.insert(0, str(DEPLOY))
    try:
        spec.loader.exec_module(module)
    finally:
        sys.path.remove(str(DEPLOY))
    return module


def test_direct_responses_provider_selection_config_and_transport(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("JOYNIU_CAD_PROVIDER", "direct")
    monkeypatch.delenv("JOYNIU_CAD_DIRECT_API_KEY", raising=False)
    monkeypatch.delenv("JOYNIU_CAD_DIRECT_API_KEY_FILE", raising=False)
    monkeypatch.delenv("JOYNIU_CAD_DIRECT_BASE_URL", raising=False)
    monkeypatch.delenv("JOYNIU_CAD_DIRECT_MODEL", raising=False)
    monkeypatch.delenv("JOYNIU_CAD_DIRECT_PROXY_URL", raising=False)
    monkeypatch.delenv("JOYNIU_AI_ALLOW_INSECURE_BASE_URL", raising=False)

    provider = configured_cad_provider()
    assert isinstance(provider, DirectResponsesCadProvider)
    info = cad_provider_status()
    assert info["mode"] == "remote"
    assert info["name"] == "direct-responses"
    assert info["configured"] is False
    assert info["model"] == "gpt-5.4"
    assert info["authentication"] == "api-key"

    with pytest.raises(AIProviderNotConfigured):
        provider({"input": "hello"}, timeout=5)

    # Reject non-HTTPS base URL unless explicitly allowed
    monkeypatch.setenv("JOYNIU_CAD_DIRECT_API_KEY", "sk-direct-secret-123456")
    monkeypatch.setenv("JOYNIU_CAD_DIRECT_BASE_URL", "http://example.invalid/v1")
    assert provider.is_configured() is False

    # Configure via key file + explicit proxy, ensuring neither leaks in status
    key_file = tmp_path / "key.md"
    key_file.write_text("```text\nsk-direct-file-987654\n```\n", encoding="utf-8")
    monkeypatch.delenv("JOYNIU_CAD_DIRECT_API_KEY", raising=False)
    monkeypatch.setenv("JOYNIU_CAD_DIRECT_API_KEY_FILE", str(key_file))
    monkeypatch.setenv("JOYNIU_CAD_DIRECT_BASE_URL", "https://api.openai.com/v1/")
    monkeypatch.setenv("JOYNIU_CAD_DIRECT_MODEL", "gpt-5.4")
    monkeypatch.setenv("JOYNIU_CAD_DIRECT_PROXY_URL", "http://127.0.0.1:7890")
    monkeypatch.setenv("JOYNIU_CAD_DIRECT_REASONING_EFFORT", "medium")

    info = provider.provider_info
    assert info["configured"] is True
    assert info["proxyConfigured"] is True
    assert info["reasoningEffort"] == "medium"
    assert "sk-direct" not in json.dumps(info)
    assert "7890" not in json.dumps(info)

    # Switching provider name (gptx vs direct-responses) invalidates stale reading cache
    assert same_reading_engine(
        {"provider": {"mode": "remote", "name": "direct-responses", "model": "gpt-5.4"}},
        info,
    )
    assert not same_reading_engine(
        {"provider": {"mode": "remote", "name": "gptx", "model": "gpt-5.4"}},
        info,
    )

    # Mock HTTP transport
    captured = {}

    class _FakeResponse:
        status = 200

        def __init__(self, payload: bytes):
            self._buf = io.BytesIO(payload)
            self.headers = {"Content-Type": "application/json"}

        def read(self, size=-1):
            return self._buf.read(size)

        def readline(self, size=-1):
            return self._buf.readline(size)

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

    def fake_open(req, *, timeout, proxy_url):
        captured["url"] = req.full_url
        captured["auth"] = req.get_header("Authorization")
        captured["body"] = json.loads(req.data.decode("utf-8"))
        captured["timeout"] = timeout
        captured["proxy"] = proxy_url
        body = json.dumps({"id": "resp_1", "status": "completed", "output_text": "{\"action\":\"finish\"}"}).encode("utf-8")
        return _FakeResponse(body)

    monkeypatch.setattr("app.cad_direct_provider._open_request", fake_open)
    diagnostics = []
    result = provider({"model": "old-relay-model", "stream": False}, timeout=42, on_diagnostics=diagnostics.append)
    assert result["status"] == "completed"
    assert captured["url"] == "https://api.openai.com/v1/responses"
    assert captured["auth"] == "Bearer sk-direct-file-987654"
    assert captured["body"]["model"] == "gpt-5.4"
    assert captured["body"]["reasoning"] == {"effort": "medium"}
    assert captured["proxy"] == "http://127.0.0.1:7890"
    assert diagnostics[-1]["terminalStatus"] == "completed"

    # Error mapping
    def raise_http(*_args, **_kwargs):
        raise HTTPError("https://api.openai.com/v1/responses", 429, "rate limited", {}, None)

    monkeypatch.setattr("app.cad_direct_provider._open_request", raise_http)
    with pytest.raises(AIProviderHTTPError) as http_exc:
        provider({"stream": False}, timeout=10)
    assert http_exc.value.status_code == 429

    def raise_timeout(*_args, **_kwargs):
        raise TimeoutError("timed out")

    monkeypatch.setattr("app.cad_direct_provider._open_request", raise_timeout)
    with pytest.raises(AIProviderTransportError) as transport_exc:
        provider({"stream": False}, timeout=10)
    assert transport_exc.value.reason == "timeout"


def test_admin_operations_reports_direct_provider(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("JOYNIU_CAD_PROVIDER", "direct")
    monkeypatch.setenv("JOYNIU_CAD_DIRECT_MODEL", "gpt-5.4")
    monkeypatch.setenv("JOYNIU_CAD_DIRECT_REASONING_EFFORT", "medium")
    auth = AuthService(tmp_path / "platform.sqlite3", token_secret="stage3-ops-secret-24bytes!!")
    admin = auth.create_user("admin@example.test", "StrongPass123!", "Admin", roles=["admin"])
    store = CadRunStore(tmp_path / "cad")
    billing = BillingService(auth.database, auth=auth)
    policy = BillingPolicyService(billing)
    support = SupportService(auth, cad_store=store)
    ops = AdminOperationsService(SimpleNamespace(auth=auth), cad_store=store, billing=billing, billing_policy=policy)
    try:
        system = ops.system(admin.id)
        assert system["configuration"]["provider"] == "direct"
        assert system["configuration"]["model"] == "gpt-5.4"
        assert system["configuration"]["reasoningEffort"] == "medium"
    finally:
        ops.close()
        support.close()
        billing.close()
        auth.close()


def test_queue_snapshot_and_capabilities_endpoint(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("JOYNIU_CAD_MAX_CONCURRENT_RUNS", "3")
    monkeypatch.setenv("JOYNIU_CAD_MAX_QUEUED_RUNS", "15")
    monkeypatch.setenv("JOYNIU_CAD_MAX_ACTIVE_PER_USER", "2")
    store = CadRunStore(tmp_path / "cad-agent")
    registry = CadJobRegistry(store)
    registry.claim(run_id="cad_" + "a" * 32, owner="usr_1", request_id="r1", request_hash="h1")
    registry.claim(run_id="cad_" + "b" * 32, owner="usr_2", request_id="r2", request_hash="h2")
    registry.claim(run_id="cad_" + "c" * 32, owner="usr_1", request_id="r3", request_hash="h3")
    registry.claim(run_id="cad_" + "d" * 32, owner="usr_1", request_id="r4", request_hash="h4")

    snap = registry.queue_snapshot()
    assert snap["maxConcurrent"] == 3
    assert snap["maxQueued"] == 15
    assert snap["maxPerOwner"] == 2
    assert snap["running"] == 3
    assert snap["queued"] == 1
    assert snap["availableSlots"] == 0

    client = TestClient(main_module.app)
    resp = client.get("/api/v1/cad-agent/capabilities")
    assert resp.status_code == 200
    body = resp.json()
    assert body["version"] == "cad-agent-v1"
    assert isinstance(body["queue"], dict)
    assert body["queue"]["maxConcurrent"] >= 1
    assert "availableSlots" in body["queue"]


def test_commercial_operations_prune_scratch_cli(tmp_path) -> None:
    ops = _load_deploy_module("commercial_operations_stage3", "commercial_operations.py")
    root = tmp_path / "deployment"
    (root / "data/cad-agent").mkdir(parents=True)
    store = CadRunStore(root / "data/cad-agent")
    now = datetime(2026, 11, 30, 12, 0, 0, tzinfo=timezone.utc)
    old_id = "cad_" + "e" * 32
    builds = store.directory(old_id) / "builds"
    builds.mkdir(parents=True)
    (builds / "draft.step").write_bytes(b"step-scratch")
    (store.directory(old_id) / "source-0.png").write_bytes(b"src")
    store.save(
        {
            "runId": old_id,
            "revision": 1,
            "owner": "usr_1",
            "status": "failed",
            "completedAt": (now - timedelta(days=40)).isoformat(),
            "drawingReview": {"status": "unverified", "humanConfirmed": False},
            "state": {"status": "failed"},
        },
        previous_revision=0,
    )
    cfg_path = tmp_path / "ops.json"
    cfg_path.write_text(json.dumps({
        "root": str(root),
        "backupRoot": str(tmp_path / "backups"),
        "reportRoot": str(tmp_path / "reports"),
        "scratchRetentionDays": 30,
    }))
    config = ops.configuration(cfg_path)

    dry = ops.prune_scratch(config, apply=False, current=now)
    assert dry["dryRun"] is True
    assert [item["runId"] for item in dry["eligibleRuns"]] == [old_id]
    assert builds.exists()

    applied = ops.prune_scratch(config, apply=True, current=now)
    assert applied["dryRun"] is False
    assert applied["prunedRuns"] == [old_id]
    assert not builds.exists()
    assert (store.directory(old_id) / "source-0.png").read_bytes() == b"src"


def test_commercial_readiness_check_gate_and_stage3_artifacts(tmp_path, monkeypatch) -> None:
    checker = _load_deploy_module("commercial_readiness_check", "commercial_readiness_check.py")

    # Current repo terms draft still has placeholders -> blocked
    repo_terms = checker.run_checks(terms_draft=ROOT / "docs/commercial-terms-draft.md")
    assert repo_terms["ok"] is False
    assert "terms_draft_incomplete" in repo_terms["blockers"]

    # Clean terms + complete 10-sample acceptance manifest + healthy live endpoints -> passes
    clean_terms = tmp_path / "terms.md"
    clean_terms.write_text("# 正式服务条款\n主体：享牛科技\n", encoding="utf-8")
    manifest = tmp_path / "acceptance.json"
    manifest.write_text(
        json.dumps({
            "samples": [
                {
                    "drawingId": f"sample-{i:02d}",
                    "status": "accepted",
                    "stepVerified": True,
                    "externalCadRoundtripPassed": True,
                    "targetCadSoftware": "SolidWorks 2024",
                }
                for i in range(1, 11)
            ]
        }),
        encoding="utf-8",
    )

    payloads = {
        "api/v1/health": {"status": "ok", "geometry": {"available": True}, "dwg": {"available": True}, "pdf": {"available": True}},
        "api/v1/ai/status": {"anonymousAllowed": False, "cadProvider": {"mode": "remote", "name": "direct-responses", "configured": True}},
        "api/v1/cad-agent/capabilities": {"version": "cad-agent-v1", "queue": {"maxConcurrent": 2, "maxQueued": 20}},
        "api/v1/commercial/terms": {"ready": True, "documents": [{"kind": "service"}, {"kind": "privacy"}, {"kind": "credits"}]},
        "api/v1/billing/pricing": {"enabled": True},
    }
    monkeypatch.setattr(
        checker,
        "_fetch_json",
        lambda _opener, _base, path, _timeout: payloads[path],
    )
    ready = checker.run_checks(
        terms_draft=clean_terms,
        acceptance_manifest=manifest,
        min_acceptance_samples=10,
        base_url="https://cad.joyniu.com",
        require_billing_enabled=True,
    )
    assert ready["ok"] is True
    assert ready["blockers"] == []

    # Missing billing when required blocks readiness
    payloads["api/v1/billing/pricing"] = {"enabled": False}
    blocked = checker.run_checks(
        terms_draft=clean_terms,
        acceptance_manifest=manifest,
        base_url="https://cad.joyniu.com",
        require_billing_enabled=True,
    )
    assert blocked["ok"] is False
    assert blocked["blockers"] == ["billing_disabled"]

    # Stage 3 config and docs exist
    compose_direct = (DEPLOY / "compose.direct.yaml").read_text(encoding="utf-8")
    assert "JOYNIU_CAD_PROVIDER: direct" in compose_direct
    example_manifest = json.loads((DEPLOY / "customer_acceptance_manifest.example.json").read_text(encoding="utf-8"))
    assert len(example_manifest["samples"]) >= 2
    arch_doc = (ROOT / "docs/ARCHITECTURE-CURRENT.md").read_text(encoding="utf-8")
    assert "compose.direct.yaml" in arch_doc
