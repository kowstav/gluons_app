"""Offline guardrail tests using recorded traffic-shaped Cloud Run responses."""
from __future__ import annotations

import json
import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

import cloud_run_rollout as rollout

IMAGES = {"api": "registry/api:release", "web": "registry/web:release"}


class CloudRun:
    def __init__(self) -> None:
        self.previous = {"old-a": 60, "old-b": 40}
        self.splits = {f"gluons-{role}": self.previous.copy() for role in rollout.SERVICES}
        self.revisions: dict[str, str] = {}
        self.traffic_writes: list[tuple[str, str]] = []
        self.fail_shift: str | None = None
        self.bad_revision: str | None = None

    def __call__(self, resource: str, action: str, name: str, *args: str) -> dict:
        if resource == "revisions":
            assert action == "describe" and name in self.revisions.values()
            ready = "False" if self.revisions.get(self.bad_revision or "") == name else "True"
            return {"metadata": {"name": name}, "status": {"conditions": [
                {"type": "Ready", "status": ready, "reason": "Retired"},
                {"type": "ContainerReady", "status": "True"},
            ]}}
        assert resource == "services"
        if action == "update":
            assert "--no-traffic" in args
            assert args[args.index("--image") + 1] == IMAGES["web" if name == "gluons-web" else "api"]
            suffix = args[args.index("--revision-suffix") + 1]
            self.revisions[name] = f"{name}-{suffix}"
            return {}
        if action == "update-traffic":
            split = args[1]
            self.traffic_writes.append((name, split))
            desired = {revision: int(percent) for revision, percent in (entry.split("=") for entry in split.split(","))}
            if sum(desired.values()) == 10:
                desired.update({"old-a": 54, "old-b": 36})
            self.splits[name] = desired
            if name == self.fail_shift and self.revisions.get(name) in desired:
                raise RuntimeError("response lost after traffic update")
            return {}
        assert action == "describe"
        revision = self.revisions.get(name)
        return {"status": {"traffic": [{"revisionName": rev, "percent": share} for rev, share in self.splits[name].items()],
                           "latestCreatedRevisionName": revision,
                           "latestReadyRevisionName": "old-a",
                           "conditions": [{"type": "Ready", "status": "True"}]}}


class RolloutTest(unittest.TestCase):
    def test_target_check_requires_no_traffic_percentage_or_cloud_authentication(self) -> None:
        with TemporaryDirectory() as directory:
            output = Path(directory) / "github-output"
            staging = {
                "DEPLOY_ENVIRONMENT": "staging",
                "PROJECT_ID": "gluons-staging",
                "REGION": "us-central1",
                "PREFIX": "gluons-staging",
                "PUBLIC_API_URL": "https://api-stage.run.app",
                "PUBLIC_WEB_URL": "https://web-stage.run.app",
                "GITHUB_OUTPUT": str(output),
            }
            with (
                patch.dict(os.environ, staging, clear=True),
                patch.object(rollout.sys, "argv", ["cloud_run_rollout.py", "--check-target"]),
                patch.object(rollout.subprocess, "run") as run,
            ):
                rollout.main()
                stage_target = output.read_text(encoding="utf-8").removeprefix("target=").strip()
                production = {
                    "DEPLOY_ENVIRONMENT": "production",
                    "PROJECT_ID": "gluons-production",
                    "PREFIX": "gluons-production",
                    "PUBLIC_API_URL": "https://api-prod.run.app",
                    "PUBLIC_WEB_URL": "https://web-prod.run.app",
                    "STAGING_TARGET": stage_target,
                }
                with patch.dict(os.environ, production):
                    rollout.main()
                run.assert_not_called()

            targets = [json.loads(line.removeprefix("target="))
                       for line in output.read_text(encoding="utf-8").splitlines()]
            self.assertEqual([target["project"] for target in targets], ["gluons-staging", "gluons-production"])

    def test_redesign_smoke_checks_pages_and_the_signed_out_proxy_boundary(self) -> None:
        api = "https://api-prod.run.app"
        web = "https://web-prod.run.app"

        def probe(args, **_options):
            status = "401" if args[-1].endswith("/v1/auth/session") else "200"
            return Mock(returncode=0, stdout=status)

        with patch.object(rollout.subprocess, "run", side_effect=probe) as curl:
            rollout.smoke_public_routes(api, web)
        self.assertEqual([call.args[0][-1] for call in curl.call_args_list], [
            f"{api}/ready", f"{api}/v1/auth/session", f"{web}/", f"{web}/live", f"{web}/insights", f"{web}/api/v1/auth/session",
        ])

    def test_release_fails_a_public_session_route_and_omits_proxy_for_custom_web_origins(self) -> None:
        with (patch.object(rollout.subprocess, "run", return_value=Mock(returncode=0, stdout="200")) as curl,
              patch.object(rollout.time, "sleep"),
              self.assertRaisesRegex(RuntimeError, "/v1/auth/session.*expected HTTP 401")):
            rollout.smoke_public_routes("https://api.example.com", "https://app.example.com")
        self.assertEqual(curl.call_count, 20)
        self.assertNotIn("https://app.example.com/api/v1/auth/session", [call.args[0][-1] for call in curl.call_args_list])

    def test_production_requires_a_separate_project_and_hostnames(self) -> None:
        staging = json.dumps(rollout.check_target(
            "staging", "gluons-staging", "https://stage-api.example.com/", "https://stage.example.com",
        ))
        for project, api, web in (
            ("gluons-staging", "https://api.example.com", "https://app.example.com"),
            ("gluons-prod", "https://STAGE.EXAMPLE.COM:443/", "https://app.example.com"),
            ("gluons-prod", "https://api.example.com", "https://stage-api.example.com."),
        ):
            with self.subTest(project=project, api=api, web=web), self.assertRaisesRegex(ValueError, "its own"):
                rollout.check_target("production", project, api, web, staging)
        result = rollout.check_target("production", "gluons-prod", "https://api.example.com", "https://app.example.com", staging)
        self.assertEqual(result, {"project": "gluons-prod", "hosts": ["api.example.com", "app.example.com"]})

    def test_production_rejects_a_missing_staging_target(self) -> None:
        with self.assertRaisesRegex(ValueError, "verified staging target"):
            rollout.check_target("production", "gluons-prod", "https://api.example.com", "https://app.example.com")

    def test_release_rejects_a_url_with_credentials_or_a_non_root_path(self) -> None:
        for api in ("https://somebody@api.example.com", "https://api.example.com/api", "http://api.example.com"):
            with self.subTest(api=api), self.assertRaisesRegex(ValueError, "HTTPS origin"):
                rollout.check_target("staging", "gluons-staging", api, "https://stage.example.com")

    def test_ready_zero_traffic_revision_can_become_the_ten_percent_canary(self) -> None:
        cloud = CloudRun()
        smoke = Mock()
        candidates = rollout.roll_out(cloud, "gluons", "r123-1", IMAGES, 10, smoke)
        smoke.assert_called_once_with()
        self.assertEqual(len(cloud.traffic_writes), 5)
        for name, revision in candidates.items():
            self.assertEqual(cloud.splits[name], {"old-a": 54, "old-b": 36, revision: 10})

    def test_staging_smoke_failure_restores_every_previous_split(self) -> None:
        cloud = CloudRun()
        smoke = Mock(side_effect=RuntimeError("smoke failed"))
        with self.assertRaisesRegex(RuntimeError, "smoke failed"):
            rollout.roll_out(cloud, "gluons", "r123-1", IMAGES, 100, smoke)
        self.assertEqual(len(cloud.traffic_writes), 10)
        self.assertTrue(all(split == cloud.previous for split in cloud.splits.values()))

    def test_lost_update_response_restores_the_attempted_service_as_well(self) -> None:
        cloud = CloudRun()
        cloud.fail_shift = "gluons-webhooks"
        smoke = Mock()
        with self.assertRaisesRegex(RuntimeError, "response lost"):
            rollout.roll_out(cloud, "gluons", "r123-1", IMAGES, 10, smoke)
        smoke.assert_not_called()
        self.assertEqual(cloud.traffic_writes[-2:], [
            ("gluons-webhooks", "old-a=60,old-b=40"), ("gluons-worker", "old-a=60,old-b=40"),
        ])
        self.assertTrue(all(split == cloud.previous for split in cloud.splits.values()))

    def test_ready_service_cannot_pass_when_the_exact_revision_is_not_ready(self) -> None:
        cloud = CloudRun()
        cloud.bad_revision = "gluons-web"
        with self.assertRaisesRegex(RuntimeError, "new, ready candidate"):
            rollout.roll_out(cloud, "gluons", "r123-1", IMAGES, 10, Mock())
        self.assertEqual(cloud.traffic_writes, [])

    def test_unresolved_traffic_cannot_proceed(self) -> None:
        with self.assertRaisesRegex(ValueError, "resolved current traffic split"):
            rollout.traffic_split({"status": {"traffic": [{"latestRevision": True, "percent": 100}]}})


if __name__ == "__main__":
    unittest.main()
