"""Offline checks for the one-trial worker reboot coordination boundaries.

These tests use fake S3 responses and synthetic evidence. They do not reset
data, start services, write to AWS, or request a reboot.
"""

import contextlib
import importlib.util
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

FOLDER = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(FOLDER))
spec = importlib.util.spec_from_file_location(
    "worker_automation", FOLDER / "automate_worker_reboot_trial.py")
automation = importlib.util.module_from_spec(spec)
spec.loader.exec_module(automation)


class OneTrialAutomationTests(unittest.TestCase):
    TRIAL = "baseline-worker-reboot-1m-01-attempt02"

    def gitops_snapshots(self, enabled=True, replicas=1):
        """Build the pinned Application and all seven controller snapshots."""
        app = {"spec": {"source": {"targetRevision": automation.REVISION,
                                    "repoURL": "https://github.com/RKVIBHANSHU27/gitops-terraform-kubernetes-dr.git",
                                    "path": "kubernetes", "directory": {"include": "app.yaml"}},
                        "destination": {"server": "https://kubernetes.default.svc",
                                        "namespace": "thesis-dr"},
                        "syncPolicy": {"automated": {"enabled": enabled,
                                                       "selfHeal": enabled, "prune": False}}},
               "status": {"sync": {"status": "Synced", "revision": automation.REVISION},
                          "health": {"status": "Healthy"}}}
        names = (*automation.ARGO_DEPLOYMENTS, automation.ARGO_CONTROLLER)
        resources = {"items": [{"kind": "StatefulSet" if name == automation.ARGO_CONTROLLER
                                 else "Deployment", "metadata": {"name": name, "generation": 1},
                                 "spec": {"replicas": replicas},
                                 "status": {"readyReplicas": replicas, "observedGeneration": 1}}
                                for name in names]}
        return app, resources

    def test_preview_never_prepares_or_calls_external_tools(self):
        # A bare command is safe even with a real formal trial ID.
        with patch.object(automation, "server", side_effect=AssertionError("server")), \
             patch.object(automation, "observer", side_effect=AssertionError("observer")), \
             patch("sys.argv", ["automate_worker_reboot_trial.py",
                                "--trial-id", self.TRIAL, "--role", "server"]), \
             contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertEqual(automation.main(), 0)
        self.assertIn("PREVIEW", output.getvalue())

    def test_gitops_preview_never_activates_or_resets(self):
        with patch.object(automation, "server", side_effect=AssertionError("server")), \
             patch.object(automation, "enable_gitops", side_effect=AssertionError("ArgoCD")), \
             patch("sys.argv", ["automate_worker_reboot_trial.py", "--trial-id",
                                "gitops-worker-reboot-1m-01", "--role", "server"]):
            self.assertEqual(automation.main(), 0)

    def test_gitops_activates_after_seed_reset_before_handoff(self):
        trial = "gitops-worker-reboot-1m-01"
        events = []
        with patch.object(Path, "is_file", return_value=True), \
             patch.object(Path, "exists", return_value=False), \
             patch.object(automation, "require_fresh_attempt"), \
             patch.object(automation, "prepare", return_value=Path("/tmp/fake")), \
             patch.object(automation, "check_seed", side_effect=lambda _: events.append("seed")), \
             patch.object(automation, "enable_gitops", side_effect=lambda _: events.append("gitops")), \
             patch.object(automation, "wait_marker", side_effect=lambda *_: events.append("handoff")), \
             patch.object(automation, "start_unit"), \
             patch.object(automation, "publish"), \
             patch.object(automation, "wait_verified_backup"), \
             patch.object(automation, "run", side_effect=lambda *args, **_: events.append(
                 "reset" if any("reset-service-dataset.sh" in str(x) for x in args) else "other")):
            automation.server(trial)
        self.assertLess(events.index("reset"), events.index("seed"))
        self.assertLess(events.index("seed"), events.index("gitops"))
        self.assertLess(events.index("gitops"), events.index("handoff"))

    def test_gitops_ready_requires_pinned_app_and_seven_ready_controllers(self):
        # The live gate must reject drift or a stopped ArgoCD component.
        app, resources = self.gitops_snapshots()

        def snapshots(*args, **kwargs):
            return json.dumps(app if "application/dr-test-app" in args else resources)

        with patch.object(automation, "run", side_effect=snapshots):
            automation.gitops_ready()
            resources["items"][0]["status"]["readyReplicas"] = 0
            with self.assertRaisesRegex(RuntimeError, "controller is not ready"):
                automation.gitops_ready()
            resources["items"][0]["status"]["readyReplicas"] = 1
            app["spec"]["source"]["targetRevision"] = "wrong"
            with self.assertRaisesRegex(RuntimeError, "source or destination"):
                automation.gitops_ready()

    def test_gitops_activation_requires_stopped_controllers_before_scaling(self):
        # Abort without patching when reset left a controller running.
        app, resources = self.gitops_snapshots(enabled=False, replicas=0)
        resources["items"][0]["spec"]["replicas"] = 1
        calls = []

        def snapshots(*args, **kwargs):
            calls.append(args)
            return json.dumps(app if "application/dr-test-app" in args else resources)

        with tempfile.TemporaryDirectory() as temporary, \
             patch.object(automation, "run", side_effect=snapshots):
            with self.assertRaisesRegex(RuntimeError, "controllers must be stopped"):
                automation.enable_gitops(Path(temporary))
        self.assertFalse(any("patch" in args or "scale" in args for args in calls))

    def test_gitops_activation_records_both_states_before_writer(self):
        # A successful activation writes both snapshots and waits for readiness.
        app, resources = self.gitops_snapshots(enabled=False, replicas=0)
        after_app, after_resources = self.gitops_snapshots()
        calls = []

        def snapshots(*args, **kwargs):
            calls.append(args)
            if "application/dr-test-app" in args and "get" in args:
                return json.dumps(app)
            if "deployments,statefulsets,pods" in args:
                return json.dumps(resources)
            return None

        with tempfile.TemporaryDirectory() as temporary, \
             patch.object(automation, "run", side_effect=snapshots), \
             patch.object(automation, "gitops_ready", return_value=(after_app, after_resources)):
            folder = Path(temporary) / "trial"
            folder.mkdir()
            automation.enable_gitops(folder)
            activation = folder / "gitops-activation"
            self.assertEqual(json.loads((activation / "application-before.json").read_text()), app)
            self.assertEqual(json.loads((activation / "application-after.json").read_text()), after_app)
            self.assertTrue((activation / "completed-at.txt").is_file())
        self.assertEqual(sum("scale" in args for args in calls), 7)

    def test_seed_must_match_frozen_one_million_records(self):
        # A count alone cannot substitute for the agreed seed hash and proof.
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "seed.json"
            valid = {"backup_sha256": automation.SEED,
                     "backup_records": 1_000_000,
                     "application_records": 1_000_000,
                     "additional_records": 0,
                     "backup_records_verified": True}
            path.write_text(json.dumps(valid))
            automation.check_seed(path)
            valid["backup_sha256"] = "incorrect"
            path.write_text(json.dumps(valid))
            with self.assertRaisesRegex(RuntimeError, "seed"):
                automation.check_seed(path)

    def test_server_refuses_existing_remote_attempt(self):
        # The server must reject any earlier trial evidence before reset.
        with patch.object(automation, "run", return_value='{"KeyCount":1}') as run:
            with self.assertRaisesRegex(RuntimeError, "already exists"):
                automation.require_fresh_attempt(self.TRIAL, "server")
        self.assertIn(f"backups/{self.TRIAL}/", run.call_args.args)

    def test_observer_allows_server_seed_but_refuses_old_observer_data(self):
        # The server's seed proof must exist when the observer is launched.
        with patch.object(automation, "run", return_value='{"KeyCount":0}') as run:
            automation.require_fresh_attempt(self.TRIAL, "observer")
        self.assertEqual(run.call_count, 1)
        self.assertIn(f"backups/observer/{self.TRIAL}/", run.call_args.args)
        with patch.object(automation, "run", return_value='{"KeyCount":1}'):
            with self.assertRaisesRegex(RuntimeError, "already exists"):
                automation.require_fresh_attempt(self.TRIAL, "observer")

    def test_missing_or_stale_handoff_is_rejected(self):
        # A marker copied from a prior attempt cannot arm this trial.
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            (directory / "trial.json").write_text(json.dumps({
                "prepared_at_utc": "2026-11-06T10:00:00+00:00"}))

            def fake_download(args, **_kwargs):
                Path(args[-1]).write_text(json.dumps({
                    "trial_id": self.TRIAL, "phase": "server-armed",
                    "at_utc": "2026-11-06T09:00:00+00:00"}))
                return type("Result", (), {"returncode": 0, "stderr": ""})()

            with patch.object(automation.subprocess, "run", side_effect=fake_download):
                with self.assertRaisesRegex(RuntimeError, "stale"):
                    automation.wait_marker(self.TRIAL, "server-armed", directory)

    def test_active_unit_is_not_started_twice(self):
        # A second invocation must never start a duplicate observer or backup.
        with patch.object(automation, "unit_active", return_value=True), \
             patch.object(automation, "run", side_effect=AssertionError("ran")):
            with self.assertRaisesRegex(RuntimeError, "already active"):
                automation.start_unit(self.TRIAL, "backup", ("/bin/bash", "unused"))

    def test_root_only_backup_is_read_after_unit_stops(self):
        # backup-data.sh uses root:root 700; ubuntu cannot stat its contents.
        with tempfile.TemporaryDirectory() as temporary:
            metadata = Path(temporary) / "backup/backup-metadata.json"
            valid = {"backup_uri": f"s3://{automation.BUCKET}/backups/{self.TRIAL}/records-backup.sqlite3",
                     "backup_records": 1_000_001, "sqlite_integrity_verified": True,
                     "s3_download_verified": True, "s3_version_id": "version-1"}
            with patch.object(automation, "unit_active", side_effect=[True, False]), \
                 patch.object(automation, "run", return_value=json.dumps(valid)) as reader, \
                 patch.object(automation.time, "sleep") as pause, \
                 patch.object(Path, "exists", side_effect=PermissionError("root-only backup")):
                automation.wait_verified_backup(self.TRIAL, Path(temporary))
            pause.assert_called_once_with(2)
            reader.assert_called_once_with("sudo", "-n", "cat", str(metadata), capture=True)

    def test_stopped_backup_without_readable_metadata_is_rejected(self):
        with tempfile.TemporaryDirectory() as temporary:
            with patch.object(automation, "unit_active", return_value=False), \
                 patch.object(automation, "run", side_effect=subprocess.CalledProcessError(1, "cat")):
                with self.assertRaisesRegex(RuntimeError, "without readable metadata"):
                    automation.wait_verified_backup(self.TRIAL, Path(temporary))


if __name__ == "__main__":
    unittest.main()
