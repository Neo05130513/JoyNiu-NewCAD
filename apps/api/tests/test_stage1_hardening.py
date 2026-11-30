"""Regression tests for Stage 1 security, cache, upload, and deploy hardening."""

from __future__ import annotations

import json
from pathlib import Path

from fastapi.testclient import TestClient

from app import main as main_module
from app.bounded_cache import BoundedTTLCache
from app.platform import Role
from app.platform_api import build_platform_services


ROOT = Path(__file__).resolve().parents[3]
CLIENT = TestClient(main_module.app)

BRACKET = {
    "baseLength": 100,
    "baseWidth": 50,
    "baseThickness": 10,
    "upperLength": 70,
    "upperWidth": 30,
    "upperHeight": 30,
    "totalHeight": 40,
    "notchOpening": 40,
    "notchRadius": 15,
    "bossDiameter": 20,
    "bossCenterDistance": 70,
}


def test_bounded_ttl_cache_evicts_by_count_bytes_and_ttl(monkeypatch) -> None:
    now = 100.0
    cache = BoundedTTLCache(
        max_items=2,
        ttl_seconds=10.0,
        max_bytes=10,
        size_fn=lambda item: len(item["data"]),
        clock=lambda: now,
    )
    cache["a"] = {"data": b"1234"}
    cache["b"] = {"data": b"5678"}
    assert list(cache.keys()) == ["a", "b"]
    # Touch "a" so "b" becomes LRU, then insert "c" -> "b" evicted by max_items
    _ = cache["a"]
    cache["c"] = {"data": b"9012"}
    assert "a" in cache and "c" in cache and "b" not in cache
    assert cache.total_bytes == 8

    # Inserting 7 bytes exceeds max_bytes=10 (8 + 7 = 15), so "a" is evicted
    cache["d"] = {"data": b"1234567"}
    assert "c" not in cache and "d" in cache
    assert cache.total_bytes == 7

    # Advance clock past TTL -> entry expires
    now += 11.0
    assert cache.get("d") is None
    assert len(cache) == 0
    assert cache.total_bytes == 0

    # Compatible with pytest monkeypatch.setitem
    monkeypatch.setitem(cache, "temp", {"data": b"xy"})
    assert cache["temp"]["data"] == b"xy"
    assert cache.pop("temp")["data"] == b"xy"
    cache.clear()
    assert len(cache) == 0


def test_resolve_cors_settings_never_falls_back_to_wildcard() -> None:
    origins, regex = main_module._resolve_cors_settings({})
    assert origins == ["http://localhost:5173", "http://127.0.0.1:5173"]
    assert regex is not None

    origins, regex = main_module._resolve_cors_settings(
        {"JOYNIU_CORS_ORIGINS": "", "JOYNIU_CORS_ORIGIN_REGEX": ""}
    )
    assert origins == []
    assert regex is None

    origins, regex = main_module._resolve_cors_settings(
        {
            "JOYNIU_CORS_ORIGINS": "https://cad.joyniu.com, https://joyniu.com ",
            "JOYNIU_CORS_ORIGIN_REGEX": "",
        }
    )
    assert origins == ["https://cad.joyniu.com", "https://joyniu.com"]
    assert regex is None


def test_production_auth_gate_and_owner_isolation_on_legacy_routes(monkeypatch) -> None:
    services = build_platform_services(":memory:", auth_secret="stage1-hardening-secret-24bytes")
    owner = services.auth.create_user(
        "owner@example.com", "StrongPass123!", "Owner", roles=(Role.DESIGNER,), actor_id="system"
    )
    other = services.auth.create_user(
        "other@example.com", "StrongPass123!", "Other", roles=(Role.DESIGNER,), actor_id="system"
    )
    admin = services.auth.create_user(
        "admin@example.com", "StrongPass123!", "Admin", roles=(Role.ADMIN,), actor_id="system"
    )
    owner_token = services.auth.issue_token(owner).token
    other_token = services.auth.issue_token(other).token
    admin_token = services.auth.issue_token(admin).token

    monkeypatch.setattr(main_module, "platform_services", services)
    monkeypatch.setenv("JOYNIU_ENV", "production")
    monkeypatch.delenv("JOYNIU_LEGACY_GEOMETRY_REQUIRE_AUTH", raising=False)

    # Anonymous calls are rejected in production
    assert CLIENT.post("/api/pdf/inspect", files={"file": ("a.pdf", b"%PDF-1.4", "application/pdf")}).status_code == 401
    assert CLIENT.post("/api/dwg/inspect", files={"file": ("a.dwg", b"AC1015", "application/acad")}).status_code == 401
    assert CLIENT.post("/api/drawings/recognize", files={"file": ("a.png", b"png", "image/png")}).status_code == 401
    assert CLIENT.post("/api/brackets/generate", json={"parameters": BRACKET, "formats": ["glb"]}).status_code == 401
    assert CLIENT.post(
        "/api/models/generate",
        json={"partType": "bracket", "recipeId": "bracket_support_v1", "parameters": BRACKET, "formats": ["glb"]},
    ).status_code == 401
    assert CLIENT.get("/api/v1/artifacts/missing.glb").status_code == 401

    # Health remains unauthenticated
    assert CLIENT.get("/api/v1/health").status_code == 200

    # Authenticated owner generates artifact and downloads it
    gen = CLIENT.post(
        "/api/brackets/generate",
        json={"parameters": BRACKET, "formats": ["glb"]},
        headers={"Authorization": f"Bearer {owner_token}"},
    )
    assert gen.status_code == 200, gen.text
    download_url = gen.json()["artifacts"][0]["downloadUrl"]
    assert CLIENT.get(download_url, headers={"Authorization": f"Bearer {owner_token}"}).status_code == 200

    # Other non-admin user is denied; admin is allowed
    assert CLIENT.get(download_url, headers={"Authorization": f"Bearer {other_token}"}).status_code == 403
    assert CLIENT.get(download_url, headers={"Authorization": f"Bearer {admin_token}"}).status_code == 200

    # Explicit override allows anonymous legacy access even in production
    monkeypatch.setenv("JOYNIU_LEGACY_GEOMETRY_REQUIRE_AUTH", "0")
    assert CLIENT.post("/api/brackets/validate", json=BRACKET).status_code == 200


def test_upload_size_limits_reject_oversized_pdf_and_recognize(monkeypatch) -> None:
    monkeypatch.setenv("JOYNIU_LEGACY_GEOMETRY_REQUIRE_AUTH", "0")
    monkeypatch.setattr(main_module, "MAX_DRAWING_BYTES", 16)

    pdf_resp = CLIENT.post(
        "/api/pdf/inspect",
        files={"file": ("big.pdf", b"%PDF-1.4" + b"0" * 32, "application/pdf")},
    )
    assert pdf_resp.status_code == 413
    assert pdf_resp.json()["detail"]["errorType"] == "pdf_input_too_large"

    rec_resp = CLIENT.post(
        "/api/drawings/recognize",
        files={"file": ("big.png", b"\x89PNG\r\n\x1a\n" + b"0" * 32, "image/png")},
    )
    assert rec_resp.status_code == 413


def test_stage1_deployment_and_package_invariants() -> None:
    pkg = json.loads((ROOT / "package.json").read_text(encoding="utf-8"))
    for section in ("dependencies", "devDependencies"):
        for name, version in (pkg.get(section) or {}).items():
            assert version != "latest", f"{name} must be pinned, not 'latest'"

    nginx_conf = (ROOT / "deploy/nginx.conf").read_text(encoding="utf-8")
    for required in (
        "limit_req_zone",
        "limit_req_status 429",
        "X-Content-Type-Options",
        "X-Frame-Options",
        "Referrer-Policy",
        "Permissions-Policy",
    ):
        assert required in nginx_conf
    # Every block with add_header must repeat the baseline security headers
    assert nginx_conf.count("X-Content-Type-Options") >= 4

    dockerfile_api = (ROOT / "deploy/Dockerfile.api").read_text(encoding="utf-8")
    assert '--forwarded-allow-ips", "*"' not in dockerfile_api
    assert "127.0.0.1,10.0.0.0/8,172.16.0.0/12,192.168.0.0/16" in dockerfile_api

    dockerfile_web = (ROOT / "deploy/Dockerfile.web").read_text(encoding="utf-8")
    assert "AS frontend-builder" in dockerfile_web
    assert "AS prebuilt" in dockerfile_web
    assert "AS web" in dockerfile_web

    dockerignore = (ROOT / ".dockerignore").read_text(encoding="utf-8")
    for allowed in ("!package.json", "!package-lock.json", "!index.html", "!src/"):
        assert allowed in dockerignore
