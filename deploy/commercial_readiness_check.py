#!/usr/bin/env python3
"""Read-only commercial launch readiness gate for JoyNiu CAD.

Checks:
1. Terms draft completeness (no remaining '[待填写' placeholders).
2. Optional customer real-drawing & external CAD round-trip acceptance manifest.
3. Optional live API readiness (/health, /ai/status, /cad-agent/capabilities,
   /commercial/terms, /billing/pricing).
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import re
import sys
from urllib.error import HTTPError, URLError
from urllib.parse import urljoin, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener


REQUIRED_TERM_KINDS = frozenset({"service", "privacy", "credits"})
MAX_RESPONSE_BYTES = 4 * 1024 * 1024


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _fetch_json(opener, base_url: str, path: str, timeout: float) -> dict:
    url = urljoin(base_url.rstrip("/") + "/", path.lstrip("/"))
    request = Request(url, headers={"Accept": "application/json", "User-Agent": "JoyNiu-Commercial-Readiness/1"})
    try:
        response = opener.open(request, timeout=timeout)
    except HTTPError as exc:
        raise RuntimeError(f"http_{exc.code}") from None
    except (URLError, OSError, TimeoutError, ValueError):
        raise RuntimeError("request_failed") from None
    with response:
        raw = response.read(MAX_RESPONSE_BYTES + 1)
        if len(raw) > MAX_RESPONSE_BYTES:
            raise RuntimeError("response_too_large")
        data = json.loads(raw.decode("utf-8"))
        if not isinstance(data, dict):
            raise RuntimeError("invalid_json_object")
        return data


def check_terms_draft(path: Path) -> dict:
    if not path.is_file():
        return {"name": "terms_draft", "ok": False, "blocker": "terms_draft_missing"}
    text = path.read_text(encoding="utf-8")
    placeholders = re.findall(r"\[待填写[^\]]*\]", text)
    return {
        "name": "terms_draft",
        "ok": len(placeholders) == 0,
        "placeholderCount": len(placeholders),
        **({"blocker": "terms_draft_incomplete"} if placeholders else {}),
    }


def check_acceptance_manifest(path: Path, *, min_samples: int = 10) -> dict:
    if not path.is_file():
        return {"name": "acceptance_manifest", "ok": False, "blocker": "acceptance_manifest_missing"}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"name": "acceptance_manifest", "ok": False, "blocker": "acceptance_manifest_invalid_json"}
    samples = data.get("samples") if isinstance(data, dict) else None
    if not isinstance(samples, list):
        return {"name": "acceptance_manifest", "ok": False, "blocker": "acceptance_manifest_invalid_schema"}

    accepted = []
    incomplete = []
    for index, sample in enumerate(samples):
        if not isinstance(sample, dict):
            incomplete.append(f"sample[{index}]")
            continue
        drawing_id = str(sample.get("drawingId") or "").strip()
        target_cad = str(sample.get("targetCadSoftware") or "").strip()
        valid = (
            bool(drawing_id)
            and sample.get("status") == "accepted"
            and sample.get("stepVerified") is True
            and sample.get("externalCadRoundtripPassed") is True
            and bool(target_cad)
        )
        if valid:
            accepted.append(drawing_id)
        else:
            incomplete.append(drawing_id or f"sample[{index}]")

    ok = len(accepted) >= min_samples and len(incomplete) == 0
    result = {
        "name": "acceptance_manifest",
        "ok": ok,
        "acceptedCount": len(accepted),
        "requiredCount": min_samples,
        "incompleteCount": len(incomplete),
    }
    if not ok:
        result["blocker"] = (
            "acceptance_samples_incomplete" if incomplete else "insufficient_acceptance_samples"
        )
    return result


def check_live_deployment(base_url: str, *, timeout: float = 15.0, require_billing_enabled: bool = False) -> list[dict]:
    parsed = urlsplit(base_url)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username or parsed.password:
        return [{"name": "live_base_url", "ok": False, "blocker": "invalid_base_url"}]

    opener = build_opener(_NoRedirect())
    checks: list[dict] = []

    try:
        health = _fetch_json(opener, base_url, "api/v1/health", timeout)
        ok = health.get("status") == "ok" and all(
            isinstance(health.get(k), dict) and health[k].get("available") is True
            for k in ("geometry", "dwg", "pdf")
        )
        checks.append({"name": "live_health", "ok": ok, **({} if ok else {"blocker": "health_degraded"})})
    except Exception as exc:
        checks.append({"name": "live_health", "ok": False, "blocker": f"health_{exc}"})

    try:
        ai_status = _fetch_json(opener, base_url, "api/v1/ai/status", timeout)
        cad_provider = ai_status.get("cadProvider") if isinstance(ai_status.get("cadProvider"), dict) else ai_status
        ok = ai_status.get("anonymousAllowed") is False and cad_provider.get("configured") is True
        checks.append({
            "name": "live_ai_status",
            "ok": ok,
            "cadMode": cad_provider.get("mode"),
            "cadProviderName": cad_provider.get("name"),
            **({} if ok else {"blocker": "ai_not_ready"}),
        })
    except Exception as exc:
        checks.append({"name": "live_ai_status", "ok": False, "blocker": f"ai_status_{exc}"})

    try:
        caps = _fetch_json(opener, base_url, "api/v1/cad-agent/capabilities", timeout)
        queue = caps.get("queue") if isinstance(caps.get("queue"), dict) else {}
        ok = caps.get("version") == "cad-agent-v1" and isinstance(queue.get("maxConcurrent"), int)
        checks.append({
            "name": "live_queue_capacity",
            "ok": ok,
            "maxConcurrent": queue.get("maxConcurrent"),
            "maxQueued": queue.get("maxQueued"),
            **({} if ok else {"blocker": "capabilities_invalid"}),
        })
    except Exception as exc:
        checks.append({"name": "live_queue_capacity", "ok": False, "blocker": f"capabilities_{exc}"})

    try:
        terms = _fetch_json(opener, base_url, "api/v1/commercial/terms", timeout)
        docs = terms.get("documents") if isinstance(terms.get("documents"), list) else []
        kinds = {item.get("kind") for item in docs if isinstance(item, dict)}
        ok = terms.get("ready") is True and REQUIRED_TERM_KINDS.issubset(kinds)
        checks.append({
            "name": "live_commercial_terms",
            "ok": ok,
            "publishedKinds": sorted(k for k in kinds if isinstance(k, str)),
            **({} if ok else {"blocker": "commercial_terms_unpublished"}),
        })
    except Exception as exc:
        checks.append({"name": "live_commercial_terms", "ok": False, "blocker": f"commercial_terms_{exc}"})

    try:
        pricing = _fetch_json(opener, base_url, "api/v1/billing/pricing", timeout)
        enabled = pricing.get("enabled") is True
        ok = enabled or not require_billing_enabled
        checks.append({
            "name": "live_billing_pricing",
            "ok": ok,
            "enabled": enabled,
            **({} if ok else {"blocker": "billing_disabled"}),
        })
    except Exception as exc:
        checks.append({"name": "live_billing_pricing", "ok": False, "blocker": f"billing_pricing_{exc}"})

    return checks


def run_checks(
    *,
    terms_draft: Path | None = None,
    acceptance_manifest: Path | None = None,
    min_acceptance_samples: int = 10,
    base_url: str | None = None,
    timeout: float = 15.0,
    require_billing_enabled: bool = False,
) -> dict:
    checks: list[dict] = []
    if terms_draft is not None:
        checks.append(check_terms_draft(terms_draft))
    if acceptance_manifest is not None:
        checks.append(check_acceptance_manifest(acceptance_manifest, min_samples=min_acceptance_samples))
    if base_url is not None:
        checks.extend(
            check_live_deployment(
                base_url,
                timeout=timeout,
                require_billing_enabled=require_billing_enabled,
            )
        )
    blockers = [item["blocker"] for item in checks if not item.get("ok") and item.get("blocker")]
    return {
        "format": "joyniu-commercial-readiness-v1",
        "ok": bool(checks) and not blockers and all(item.get("ok") for item in checks),
        "blockers": blockers,
        "checks": checks,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--terms-draft", default="docs/commercial-terms-draft.md")
    parser.add_argument("--acceptance-manifest", help="Path to customer drawing acceptance manifest JSON")
    parser.add_argument("--min-acceptance-samples", type=int, default=10)
    parser.add_argument("--base-url", help="Optional live API base URL to verify public readiness")
    parser.add_argument("--timeout", type=float, default=15.0)
    parser.add_argument("--require-billing-enabled", action="store_true")
    args = parser.parse_args(argv)

    report = run_checks(
        terms_draft=Path(args.terms_draft) if args.terms_draft else None,
        acceptance_manifest=Path(args.acceptance_manifest) if args.acceptance_manifest else None,
        min_acceptance_samples=max(1, int(args.min_acceptance_samples)),
        base_url=args.base_url,
        timeout=args.timeout,
        require_billing_enabled=args.require_billing_enabled,
    )
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
