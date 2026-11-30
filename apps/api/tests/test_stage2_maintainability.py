"""Regression tests for Stage 2 maintainability, SQLite WAL, pruning, and monitoring."""

from __future__ import annotations

from contextlib import closing
from datetime import datetime, timedelta, timezone
import importlib.util
import json
from pathlib import Path
import sqlite3
import sys

import pytest

from app.cad_agent_store import CadRunStore
from app.sqlite_utils import open_sqlite


ROOT = Path(__file__).resolve().parents[3]
DEPLOY = ROOT / "deploy"


def _load_ops():
    spec = importlib.util.spec_from_file_location("commercial_operations_stage2", DEPLOY / "commercial_operations.py")
    module = importlib.util.module_from_spec(spec)
    sys.path.insert(0, str(DEPLOY))
    try:
        spec.loader.exec_module(module)
    finally:
        sys.path.remove(str(DEPLOY))
    return module


def test_open_sqlite_configures_wal_fk_busy_timeout_and_readonly(tmp_path) -> None:
    db_path = tmp_path / "sample.sqlite3"
    with closing(open_sqlite(db_path, timeout=15)) as db:
        journal = db.execute("PRAGMA journal_mode").fetchone()[0]
        fk = db.execute("PRAGMA foreign_keys").fetchone()[0]
        busy = db.execute("PRAGMA busy_timeout").fetchone()[0]
        assert str(journal).lower() == "wal"
        assert fk == 1
        assert busy >= 15000
        db.execute("CREATE TABLE items (id INTEGER PRIMARY KEY)")
        db.execute("INSERT INTO items VALUES (1)")
        db.commit()

    with closing(open_sqlite(":memory:")) as mem:
        assert mem.execute("PRAGMA foreign_keys").fetchone()[0] == 1

    with closing(open_sqlite(db_path, read_only=True)) as ro:
        assert ro.execute("SELECT COUNT(*) FROM items").fetchone()[0] == 1
        with pytest.raises(sqlite3.OperationalError):
            ro.execute("INSERT INTO items VALUES (2)")


def _seed_run(store: CadRunStore, run_id: str, *, status: str, stamp: str, parent_run_id: str | None = None,
              human_confirmed: bool = False) -> tuple[Path, Path]:
    run_dir = store.directory(run_id)
    builds_dir = run_dir / "builds"
    builds_dir.mkdir(parents=True, exist_ok=True)
    source_file = run_dir / "source-0.png"
    source_file.write_bytes(b"original-source-bytes")
    scratch_file = builds_dir / "checkpoint.json"
    scratch_file.write_bytes(b"x" * 128)
    record = {
        "runId": run_id,
        "revision": 1,
        "owner": "usr_1",
        "status": status,
        "completedAt": stamp,
        "updatedAt": stamp,
        "parentRunId": parent_run_id,
        "drawingReview": {"status": "verified" if human_confirmed else "unverified", "humanConfirmed": human_confirmed},
        "state": {"status": status, **({"parentRunId": parent_run_id} if parent_run_id else {})},
    }
    store.save(record, previous_revision=0)
    return source_file, builds_dir


def test_cad_run_store_prune_expired_runs_preserves_sources_and_protected_runs(tmp_path) -> None:
    store = CadRunStore(tmp_path / "cad-agent")
    now = datetime(2026, 11, 30, 12, 0, 0, tzinfo=timezone.utc)
    old_stamp = (now - timedelta(days=45)).isoformat()
    recent_stamp = (now - timedelta(days=5)).isoformat()

    old_failed = "cad_" + "1" * 32
    old_cancelled = "cad_" + "2" * 32
    old_parent = "cad_" + "3" * 32
    child_review = "cad_" + "4" * 32
    old_confirmed = "cad_" + "5" * 32
    recent_failed = "cad_" + "6" * 32

    src_failed, builds_failed = _seed_run(store, old_failed, status="failed", stamp=old_stamp)
    src_cancel, builds_cancel = _seed_run(store, old_cancelled, status="cancelled", stamp=old_stamp)
    src_parent, builds_parent = _seed_run(store, old_parent, status="interrupted", stamp=old_stamp)
    _seed_run(store, child_review, status="review_required", stamp=recent_stamp, parent_run_id=old_parent)
    src_confirmed, builds_confirmed = _seed_run(
        store, old_confirmed, status="failed", stamp=old_stamp, human_confirmed=True
    )
    src_recent, builds_recent = _seed_run(store, recent_failed, status="failed", stamp=recent_stamp)

    preview = store.prune_expired_runs(max_age_days=30, dry_run=True, now=now)
    assert preview["dryRun"] is True
    assert [item["runId"] for item in preview["eligibleRuns"]] == sorted([old_failed, old_cancelled])
    assert preview["prunedRuns"] == []
    assert preview["reclaimedBytes"] == 256
    assert builds_failed.exists() and builds_cancel.exists()

    applied = store.prune_expired_runs(max_age_days=30, dry_run=False, now=now)
    assert applied["dryRun"] is False
    assert applied["prunedRuns"] == sorted([old_failed, old_cancelled])
    assert applied["reclaimedBytes"] == 256
    assert not builds_failed.exists() and not builds_cancel.exists()
    # Original source files, SQLite audit rows, and protected builds stay intact
    assert src_failed.read_bytes() == b"original-source-bytes"
    assert src_cancel.read_bytes() == b"original-source-bytes"
    assert store.load(old_failed)["status"] == "failed"
    assert builds_parent.exists() and src_parent.exists()
    assert builds_confirmed.exists() and src_confirmed.exists()
    assert builds_recent.exists() and src_recent.exists()


def test_commercial_operations_monitor_checks_egress_ai_and_webhook(tmp_path, monkeypatch) -> None:
    ops = _load_ops()
    root = tmp_path / "deployment"
    (root / "data/cad-agent").mkdir(parents=True)
    (root / "data/operations").mkdir()
    (root / "deploy").mkdir()
    with closing(sqlite3.connect(root / "data/cad-agent/runs.sqlite3")) as db:
        db.executescript("""
            CREATE TABLE cad_runs(run_id TEXT, revision INTEGER, payload TEXT);
            CREATE TABLE cad_job_attempts(run_id TEXT, status TEXT, created_at TEXT, updated_at TEXT);
            CREATE TABLE cad_billing_operations(status TEXT);
            CREATE TABLE cad_provider_calls(completed_at TEXT, started_at TEXT, usage_json TEXT);
        """)

    # Non-loopback plain HTTP webhook is rejected
    bad_cfg = tmp_path / "bad.json"
    bad_cfg.write_text(json.dumps({
        "root": str(root), "backupRoot": str(tmp_path / "backups"),
        "reportRoot": str(tmp_path / "reports"), "alertWebhookUrl": "http://example.com/hook",
    }))
    with pytest.raises(ValueError):
        ops.configuration(bad_cfg)

    good_cfg = tmp_path / "good.json"
    good_cfg.write_text(json.dumps({
        "root": str(root), "backupRoot": str(tmp_path / "backups"),
        "reportRoot": str(tmp_path / "reports"), "minimumFreeBytes": 0,
        "checkAiProvider": True, "alertWebhookUrl": "https://alerts.example.invalid/webhook",
    }))
    config = ops.configuration(good_cfg)

    sent_payloads = []
    monkeypatch.setattr(ops, "send_alert_webhook", lambda url, report, timeout=10: sent_payloads.append((url, report, timeout)) or 200)

    class FakeHost:
        def __init__(self, egress_state="exited", configured=False):
            self.egress_state = egress_state
            self.configured = configured

        def services(self):
            return [
                {"service": "api", "state": "running", "health": "healthy"},
                {"service": "web", "state": "running", "health": ""},
                {"service": "cad-egress", "state": self.egress_state, "health": ""},
            ]

        def jobs(self):
            return ops.read_jobs(config["root"])

        def gate(self):
            return {"gateVersion": "v1", "maintenance": False}

        def ai_status(self):
            return {
                "cadProvider": {
                    "mode": "codex",
                    "configured": self.configured,
                    "binaryAvailable": self.configured,
                    "proxyConfigured": True,
                    "secretToken": "SHOULD_NOT_APPEAR",
                }
            }

    report = ops.monitor(config, host=FakeHost(egress_state="exited", configured=False))
    codes = {item["code"] for item in report["alerts"]}
    assert "cad_egress_unhealthy" in codes
    assert "ai_provider_unconfigured" in codes
    assert report["checks"]["aiProvider"] == {
        "mode": "codex", "configured": False, "binaryAvailable": False, "proxyConfigured": True
    }
    assert report["notifications"] == {"configured": True, "delivery": "webhook", "sent": True, "skipped": False}
    assert len(sent_payloads) == 1
    assert set(sent_payloads[0][1]) == {"format", "generatedAt", "status", "alerts"}
    assert "SHOULD_NOT_APPEAR" not in json.dumps(sent_payloads[0][1])

    # Healthy services and provider with only backup_missing_or_stale? Create a fresh backup or verify healthy AI check
    report_ok_ai = ops.monitor(config, host=FakeHost(egress_state="running", configured=True))
    codes_ok = {item["code"] for item in report_ok_ai["alerts"]}
    assert "cad_egress_unhealthy" not in codes_ok
    assert "ai_provider_unconfigured" not in codes_ok


def test_stage2_ci_vite_and_ruff_config_present() -> None:
    ci = (ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8")
    assert "npm test" in ci
    assert "VITE_API_BASE=/api/v1 npm run build" in ci
    assert "pytest" in ci

    vite_cfg = (ROOT / "vite.config.js").read_text(encoding="utf-8")
    assert "vendor-three" in vite_cfg
    assert "vendor-react" in vite_cfg

    pyproject = (ROOT / "apps/api/pyproject.toml").read_text(encoding="utf-8")
    assert "[tool.ruff]" in pyproject
    assert "[tool.ruff.lint]" in pyproject
