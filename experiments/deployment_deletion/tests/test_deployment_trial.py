import importlib.util
import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

path = Path(__file__).resolve().parents[1] / "deployment_trial_control.py"
spec = importlib.util.spec_from_file_location("deployment_trial_control", path)
control = importlib.util.module_from_spec(spec)
spec.loader.exec_module(control)


class DeploymentFaultTest(unittest.TestCase):
    def test_baseline_deletes_only_deployment_and_keeps_data_claim(self):
        with tempfile.TemporaryDirectory() as folder:
            control.TRIAL_ID = "baseline-deployment-deletion-1m-01"
            control.APPROACH = "baseline"
            control.CONTROL = Path(folder)
            due = datetime.now(timezone.utc)
            metadata = {
                "backup_uri": f"s3://{control.BUCKET}/backups/{control.TRIAL_ID}/records-backup.sqlite3",
                "backup_sha256": "0" * 64,
                "sqlite_integrity_verified": True,
                "s3_download_verified": True,
                "s3_version_id": "version",
                "backup_records": 1000001,
                "snapshot_finished_at_utc": (due - timedelta(seconds=300)).isoformat(),
            }
            (control.CONTROL / "backup-metadata.json").write_text(json.dumps(metadata))
            before = {"metadata": {"uid": "old"}, "spec": {"replicas": 1},
                      "status": {"readyReplicas": 1}}
            svc = {"metadata": {"uid": "svc"}, "spec": {"selector": control.GOOD_SELECTOR}}
            pvc = {"metadata": {"uid": "pvc"}, "status": {"phase": "Bound"}}
            calls = []
            def fake_kube(*args):
                calls.append(args)
                return 'deployment.apps "dr-test-app" deleted'
            with (patch.object(control, "baseline_preflight"),
                  patch.object(control, "deployment", side_effect=[before, None]),
                  patch.object(control, "service", return_value=svc),
                  patch.object(control, "data_claim", return_value=pvc),
                  patch.object(control, "remote_json", return_value={}),
                  patch.object(control, "ready_reason", return_value=None),
                  patch.object(control, "kubectl", side_effect=fake_kube),
                  patch.object(control, "wait_and_repair") as repair):
                control.inject_and_observe()
            self.assertEqual(len(calls), 1)
            self.assertEqual(calls[0][2:4], ("delete", "deployment/dr-test-app"))
            self.assertNotIn("pvc", str(calls))
            repair.assert_called_once_with("old", "svc", "pvc")
            request = json.loads((control.CONTROL / "fault-requested.json").read_text())
            self.assertTrue(0 <= request["lateness_seconds"] <= 5)
            self.assertEqual(request["deployment_uid"], "old")

    def test_late_fault_refuses_deletion(self):
        with tempfile.TemporaryDirectory() as folder:
            control.TRIAL_ID = "baseline-deployment-deletion-1m-02"
            control.APPROACH = "baseline"
            control.CONTROL = Path(folder)
            snapshot = datetime.now(timezone.utc) - timedelta(seconds=310)
            metadata = {
                "backup_uri": f"s3://{control.BUCKET}/backups/{control.TRIAL_ID}/records-backup.sqlite3",
                "backup_sha256": "0" * 64,
                "sqlite_integrity_verified": True, "s3_download_verified": True,
                "s3_version_id": "version", "backup_records": 1000001,
                "snapshot_finished_at_utc": snapshot.isoformat(),
            }
            (control.CONTROL / "backup-metadata.json").write_text(json.dumps(metadata))
            before = {"metadata": {"uid": "old"}, "spec": {"replicas": 1},
                      "status": {"readyReplicas": 1}}
            svc = {"metadata": {"uid": "svc"}, "spec": {"selector": control.GOOD_SELECTOR}}
            pvc = {"metadata": {"uid": "pvc"}, "status": {"phase": "Bound"}}
            with (patch.object(control, "baseline_preflight"),
                  patch.object(control, "deployment", return_value=before),
                  patch.object(control, "service", return_value=svc),
                  patch.object(control, "data_claim", return_value=pvc),
                  patch.object(control, "remote_json", return_value={}),
                  patch.object(control, "ready_reason", return_value=None),
                  patch.object(control, "kubectl") as kube):
                with self.assertRaisesRegex(RuntimeError, "Outside permitted fault deadline"):
                    control.inject_and_observe()
            kube.assert_not_called()
            self.assertFalse((control.CONTROL / "fault-requested.json").exists())


if __name__ == "__main__":
    unittest.main()
