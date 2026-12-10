"""Tests enforcing strict separation between simulation and real-provider sandbox evidence."""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from scripts.evidence_gate import (
    EvidenceGateError,
    build_real_sandbox_manifest,
    build_simulation_manifest,
    main,
    validate_manifest,
)


class EvidenceGateTest(unittest.TestCase):
    def test_valid_simulation_manifest_marks_github_amazon_simulation(self) -> None:
        manifest = build_simulation_manifest(
            commit_sha="abc1234",
            suites=["amazon_marketplace_simulation", "commerce_payment_simulation"],
            tests_passed=12,
            tests_failed=0,
        )
        self.assertEqual(manifest["evidence_class"], "simulator")
        self.assertFalse(manifest["aws_used"])
        self.assertFalse(manifest["real_provider_sandbox_verified"])
        self.assertEqual(manifest["amazon_notifications_mode"], "github_simulated")

    def test_simulator_cannot_masquerade_as_real_sandbox_or_production(self) -> None:
        manifest = build_simulation_manifest(
            commit_sha="abc1234",
            suites=["amazon_marketplace_simulation"],
            tests_passed=4,
            tests_failed=0,
        )
        with self.assertRaises(EvidenceGateError):
            validate_manifest(manifest, expected_class="real_sandbox")
        tampered = dict(manifest, real_provider_sandbox_verified=True)
        with self.assertRaises(EvidenceGateError):
            validate_manifest(tampered)

    def test_real_sandbox_rejects_simulated_or_live_amazon_notifications(self) -> None:
        valid = build_real_sandbox_manifest(
            commit_sha="abc1234",
            provider="erpnext",
            target_mode="disposable_container",
            gateway_verified=True,
            independent_provider_evidence="verified",
        )
        self.assertEqual(valid["evidence_class"], "real_sandbox")

        with self.assertRaises(EvidenceGateError):
            validate_manifest(dict(valid, amazon_notifications_mode="github_simulated"), expected_class="real_sandbox")

        with self.assertRaises(EvidenceGateError):
            build_real_sandbox_manifest(
                commit_sha="abc1234",
                provider="amazon_sp_api",
                target_mode="live_sp_api",
                gateway_verified=True,
                independent_provider_evidence="verified",
                amazon_live_notifications=True,
            )

    def test_rejects_secret_leak_fields_in_manifest(self) -> None:
        bad = {
            "evidence_class": "simulator",
            "aws_used": False,
            "cloud_spend_inr": 0,
            "provider_payload": {"webhook_secret": "do-not-leak"},
        }
        with self.assertRaises(EvidenceGateError):
            validate_manifest(bad)

    def test_cli_round_trip(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out_path = Path(tmp) / "sim.json"
            rc = main(
                [
                    "record-simulation",
                    "--commit-sha",
                    "deadbeef",
                    "--suites",
                    "amazon_marketplace_simulation",
                    "--tests-passed",
                    "5",
                    "--tests-failed",
                    "0",
                    "--out",
                    str(out_path),
                ]
            )
            self.assertEqual(rc, 0)
            loaded = json.loads(out_path.read_text(encoding="utf-8"))
            self.assertEqual(loaded["tests_passed"], 5)
            self.assertEqual(main(["validate", str(out_path), "--expected-class", "simulator"]), 0)
            self.assertEqual(main(["validate", str(out_path), "--expected-class", "real_sandbox"]), 1)


if __name__ == "__main__":
    unittest.main()
