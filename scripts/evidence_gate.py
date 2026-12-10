"""Enforce strict separation between simulated, provider-double, sandbox, and production evidence."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

EVIDENCE_CLASSES = frozenset({"provider_double", "simulator", "real_sandbox", "production"})
FORBIDDEN_SECRET_FIELDS = frozenset(
    {
        "access_token",
        "refresh_token",
        "client_secret",
        "api_secret",
        "api_key",
        "webhook_secret",
        "signing_key",
        "password",
        "private_key",
        "authorization",
    }
)


class EvidenceGateError(ValueError):
    """Raised when an evidence manifest mixes environments or leaks restricted state."""


def _find_forbidden_keys(value: Any, prefix: str = "") -> list[str]:
    hits: list[str] = []
    if isinstance(value, dict):
        for key, inner in value.items():
            key_lower = str(key).lower()
            path = f"{prefix}.{key}" if prefix else str(key)
            if (
                key_lower in FORBIDDEN_SECRET_FIELDS
                or any(suffix in key_lower for suffix in ("_secret", "_token", "_password"))
            ) and key_lower not in {"signature_verified", "hmac_verified", "provider_object_present"}:
                hits.append(path)
            hits.extend(_find_forbidden_keys(inner, path))
    elif isinstance(value, list):
        for idx, item in enumerate(value):
            hits.extend(_find_forbidden_keys(item, f"{prefix}[{idx}]"))
    return hits


def validate_manifest(manifest: dict[str, Any], *, expected_class: str | None = None) -> dict[str, Any]:
    """Validate that evidence stays separated and never carries secrets or deferred AWS claims."""
    if not isinstance(manifest, dict):
        raise EvidenceGateError("Evidence manifest must be a JSON object.")

    evidence_class = manifest.get("evidence_class")
    if evidence_class not in EVIDENCE_CLASSES:
        raise EvidenceGateError(f"Unsupported evidence_class: {evidence_class!r}")
    if expected_class is not None and evidence_class != expected_class:
        raise EvidenceGateError(
            f"Evidence boundary violation: expected {expected_class!r}, got {evidence_class!r}."
        )

    secret_hits = _find_forbidden_keys(manifest)
    if secret_hits:
        raise EvidenceGateError(f"Evidence manifest contains forbidden secret fields: {', '.join(secret_hits)}")

    if evidence_class in {"provider_double", "simulator"}:
        if manifest.get("real_provider_sandbox_verified") is True:
            raise EvidenceGateError("Simulation manifests cannot claim real_provider_sandbox_verified=true.")
        if manifest.get("real_production_verified") is True:
            raise EvidenceGateError("Simulation manifests cannot claim real_production_verified=true.")
        if manifest.get("aws_used") is True:
            raise EvidenceGateError("Release 1 simulations must keep aws_used=false.")
        if manifest.get("cloud_spend_inr", 0) != 0:
            raise EvidenceGateError("GitHub Actions simulation manifests must record zero cloud spend.")

    if evidence_class in {"real_sandbox", "production"}:
        if manifest.get("simulated") is True or manifest.get("uses_mock_transport") is True:
            raise EvidenceGateError(f"{evidence_class} evidence cannot come from a simulator or mock transport.")
        if manifest.get("amazon_notifications_mode") == "github_simulated":
            raise EvidenceGateError(f"{evidence_class} evidence cannot rely on GitHub-simulated Amazon events.")
        if manifest.get("provider") == "amazon_sp_api" and manifest.get("amazon_live_notifications") is True:
            raise EvidenceGateError(
                "AMAZON_LIVE_NOTIFICATIONS_DEFERRED: Release 1 keeps AWS out; simulate Amazon events on GitHub "
                "and revisit SQS or EventBridge only if live Amazon notifications are enabled later."
            )
        if manifest.get("gateway_verified") is not True:
            raise EvidenceGateError(f"{evidence_class} evidence requires gateway_verified=true.")
        if manifest.get("independent_provider_evidence") != "verified":
            raise EvidenceGateError(
                f"{evidence_class} evidence requires independent_provider_evidence='verified'."
            )

    return manifest


def build_simulation_manifest(
    *,
    commit_sha: str,
    suites: list[str],
    tests_passed: int,
    tests_failed: int,
    amazon_notifications_mode: str = "github_simulated",
) -> dict[str, Any]:
    manifest = {
        "schema_version": 1,
        "evidence_class": "simulator",
        "commit_sha": commit_sha,
        "suites": suites,
        "tests_passed": tests_passed,
        "tests_failed": tests_failed,
        "real_provider_sandbox_verified": False,
        "real_production_verified": False,
        "aws_used": False,
        "amazon_notifications_mode": amazon_notifications_mode,
        "cloud_spend_inr": 0,
    }
    return validate_manifest(manifest, expected_class="simulator")


def build_real_sandbox_manifest(
    *,
    commit_sha: str,
    provider: str,
    target_mode: str,
    gateway_verified: bool,
    independent_provider_evidence: str,
    amazon_live_notifications: bool = False,
) -> dict[str, Any]:
    manifest = {
        "schema_version": 1,
        "evidence_class": "real_sandbox",
        "commit_sha": commit_sha,
        "provider": provider,
        "target_mode": target_mode,
        "simulated": False,
        "uses_mock_transport": False,
        "gateway_verified": gateway_verified,
        "independent_provider_evidence": independent_provider_evidence,
        "amazon_live_notifications": amazon_live_notifications,
        "aws_used": False,
    }
    return validate_manifest(manifest, expected_class="real_sandbox")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Validate or emit Gluons evidence manifests.")
    sub = parser.add_subparsers(dest="command", required=True)

    sim = sub.add_parser("record-simulation")
    sim.add_argument("--commit-sha", required=True)
    sim.add_argument("--suites", nargs="+", required=True)
    sim.add_argument("--tests-passed", type=int, required=True)
    sim.add_argument("--tests-failed", type=int, required=True)
    sim.add_argument("--out", required=True)

    sbx = sub.add_parser("record-sandbox")
    sbx.add_argument("--commit-sha", required=True)
    sbx.add_argument("--provider", required=True)
    sbx.add_argument("--target-mode", default="disposable_or_sandbox")
    sbx.add_argument("--gateway-verified", action="store_true")
    sbx.add_argument("--independent-provider-evidence", default="verified")
    sbx.add_argument("--amazon-live-notifications", action="store_true")
    sbx.add_argument("--out", required=True)

    val = sub.add_parser("validate")
    val.add_argument("path")
    val.add_argument("--expected-class", choices=sorted(EVIDENCE_CLASSES), required=False)

    args = parser.parse_args(argv)
    try:
        if args.command == "record-simulation":
            manifest = build_simulation_manifest(
                commit_sha=args.commit_sha,
                suites=args.suites,
                tests_passed=args.tests_passed,
                tests_failed=args.tests_failed,
            )
            Path(args.out).write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
        elif args.command == "record-sandbox":
            manifest = build_real_sandbox_manifest(
                commit_sha=args.commit_sha,
                provider=args.provider,
                target_mode=args.target_mode,
                gateway_verified=args.gateway_verified,
                independent_provider_evidence=args.independent_provider_evidence,
                amazon_live_notifications=args.amazon_live_notifications,
            )
            Path(args.out).write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
        elif args.command == "validate":
            data = json.loads(Path(args.path).read_text(encoding="utf-8"))
            validate_manifest(data, expected_class=args.expected_class)
    except (EvidenceGateError, OSError, json.JSONDecodeError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
