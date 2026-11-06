"""Offline evidence checks for one completed worker-reboot trial.

All fixtures are synthetic. Tests do not contact AWS, mutate Kubernetes,
request a reboot or read the researcher's real evidence.
"""
import importlib.util
import json
from pathlib import Path
import shutil
import tempfile
import unittest

# Load the actual finalizer file without contacting the experiment hosts.
MODULE = Path(__file__).resolve().parents[1] / "finalize_worker_reboot_trial.py"
spec = importlib.util.spec_from_file_location("worker_finalizer", MODULE)
f = importlib.util.module_from_spec(spec)
spec.loader.exec_module(f)


class FinalizationTests(unittest.TestCase):
    trial = "baseline-worker-reboot-1m-01"

    # Build matching synthetic evidence trees for each isolated test.
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.small = Path(self.tmp.name) / "small"
        self.large = Path(self.tmp.name) / "large"

        def save(name, data):
            # Save every synthetic input under its real evidence-relative path.
            path = self.small / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(data) + "\n", encoding="utf-8")

        # Supply matching roles, the frozen seed and verified recovery inputs.
        save("server/trial.json", {"trial_id": self.trial, "role": "server"})
        save("observer/trial.json", {"trial_id": self.trial, "role": "observer"})
        save("server/seed-verification.json", {
            "backup_sha256": f.SEED, "backup_records": 1000000,
            "application_records": 1000000, "additional_records": 0,
            "backup_records_verified": True})
        save("observer/measurement/timing.json", {
            "outcome": "recovered", "observed_recovery_seconds": 131.376345,
            "backup_sha256": "a" * 64,
            "recovery_verified_at_utc": "2026-11-05T22:51:40+00:00"})
        save("observer/measurement/verification.json", {
            "backup_records_verified": True})
        save("server/backup/backup-metadata.json", {
            "backup_records": 1000060, "backup_sha256": "a" * 64,
            "snapshot_finished_at_utc": "2026-11-05T22:44:12+00:00",
            "sqlite_integrity_verified": True, "s3_download_verified": True,
            "s3_version_id": "immutable-version"})
        # Schedule the synthetic reboot exactly five minutes after the snapshot.
        save("laptop/fault/result.json", {
            "outcome": "command_succeeded", "lateness_seconds": 0.1,
            "scheduled_at_utc": "2026-11-05T22:49:12+00:00",
            "command_started_at_utc": "2026-11-05T22:49:12+00:00"})
        save("observer/worker-boot-evidence.json", {
            "boot_time_utc": "2026-11-05T22:50:51+00:00"})
        save("server/nodes-after.json", {"items": [{
            "metadata": {"name": "k3s-worker-1"},
            "status": {"conditions": [{"type": "Ready", "status": "True"}]}}]})
        # Keep loss, configuration and the later write/read proof independent.
        save("observer/loss.json", {
            "acknowledged_before_failure": 355,
            "verified_pre_failure_records": 355,
            "missing_records": 0, "outcome": "no_observed_loss"})
        save("server/configuration-verification.json", {
            "configuration_matches": True})
        save("observer/post-recovery-read.json", {
            "record": {"client_ref": "ref", "id": 1000001,
                       "stored_at": "now", "value": "test"}})
        log = self.small / "observer/acknowledgements.csv.attempts.jsonl"
        log.parent.mkdir(parents=True, exist_ok=True)
        log.write_text('{"event":"run_end","unacknowledged":28}\n')
        (self.small / "observer/post-recovery-write.csv").write_text(
            "client_ref,id,stored_at,value\nref,1000001,now,test\n")
        # Start with a byte-for-byte copy of the small evidence.
        shutil.copytree(self.small, self.large)

    # Complete evidence produces the expected formal measures.
    def test_valid_complete_evidence(self):
        result = f.evaluate(self.small, self.large, self.trial)
        self.assertEqual(result["observed_recovery_seconds"], 131.376345)
        self.assertEqual(result["missing_acknowledged"], 0)
        self.assertEqual(result["unacknowledged_attempts"], 28)
        self.assertEqual(result["post_recovery_write_read"], "passed")

    def gitops_fixture(self):
        """Add matching GitOps activation and post-recovery evidence trees."""
        trial = "gitops-worker-reboot-1m-01"
        # Reuse one pinned, healthy Application and seven ready controllers.
        app = {"spec": {"source": {"targetRevision": f.REVISION},
                        "syncPolicy": {"automated": {"enabled": True,
                                                       "selfHeal": True, "prune": False}}},
               "status": {"sync": {"status": "Synced", "revision": f.REVISION},
                          "health": {"status": "Healthy"}}}
        controllers = {"items": [{"kind": "StatefulSet" if name ==
                                  "argocd-application-controller" else "Deployment",
                                  "metadata": {"name": name}, "spec": {"replicas": 1},
                                  "status": {"readyReplicas": 1}}
                                 for name in f.ARGO_CONTROLLERS]}
        # Both host metadata files must declare the GitOps approach.
        for role in ("server", "observer"):
            for root in (self.small, self.large):
                path = root / role / "trial.json"
                path.write_text(json.dumps({"trial_id": trial, "role": role,
                                            "approach": "gitops"}))
        # Make both ArgoCD checkpoints byte-identical across evidence copies.
        for root in (self.small, self.large):
            for name, data in (("gitops-activation/application-after.json", app),
                               ("gitops-activation/controllers-after.json", controllers),
                               ("argocd-after.json", app),
                               ("controllers-after.json", controllers)):
                path = root / "server" / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(json.dumps(data))
        return trial

    def test_gitops_requires_active_healthy_argocd_at_activation_and_recovery(self):
        # Accept complete evidence, then reject a disabled policy at either point.
        trial = self.gitops_fixture()
        self.assertEqual(f.evaluate(self.small, self.large, trial)["approach"], "gitops")
        for name in ("gitops-activation/application-after.json", "argocd-after.json"):
            path = self.small / "server" / name
            data = json.loads(path.read_text())
            data["spec"]["syncPolicy"]["automated"]["selfHeal"] = False
            path.write_text(json.dumps(data))
            (self.large / "server" / name).write_text(json.dumps(data))
            with self.assertRaisesRegex(ValueError, "GitOps Application"):
                f.evaluate(self.small, self.large, trial)
            # Restore the first checkpoint before testing the second.
            data["spec"]["syncPolicy"]["automated"]["selfHeal"] = True
            path.write_text(json.dumps(data))
            (self.large / "server" / name).write_text(json.dumps(data))

    def test_gitops_rejects_stopped_controller(self):
        # A Synced Application alone does not prove all controllers are running.
        trial = self.gitops_fixture()
        path = self.small / "server/gitops-activation/controllers-after.json"
        data = json.loads(path.read_text())
        data["items"][0]["status"]["readyReplicas"] = 0
        path.write_text(json.dumps(data))
        (self.large / "server/gitops-activation/controllers-after.json").write_text(json.dumps(data))
        with self.assertRaisesRegex(ValueError, "controllers"):
            f.evaluate(self.small, self.large, trial)

    # Refuse an invalid ID or a changed full-archive copy.
    def test_wrong_id_or_corrupt_archive_rejected(self):
        with self.assertRaisesRegex(ValueError, "Wrong formal"):
            f.evaluate(self.small, self.large, "baseline-worker-reboot-1m-11")
        (self.large / "server/trial.json").write_text("{}")
        with self.assertRaisesRegex(ValueError, "Full archive mismatch"):
            f.evaluate(self.small, self.large, self.trial)

    # Refuse a starting seed that differs from the agreed dataset.
    def test_bad_seed_and_missing_record_rejected(self):
        path = self.small / "server/seed-verification.json"
        data = json.loads(path.read_text())
        data["application_records"] = 999999
        path.write_text(json.dumps(data))
        shutil.copy2(path, self.large / "server/seed-verification.json")
        with self.assertRaisesRegex(ValueError, "seed"):
            f.evaluate(self.small, self.large, self.trial)

    # Exclude a reboot request outside the five-second limit.
    def test_late_fault_is_not_formal(self):
        path = self.small / "laptop/fault/result.json"
        data = json.loads(path.read_text())
        data["lateness_seconds"] = 6
        path.write_text(json.dumps(data))
        shutil.copy2(path, self.large / "laptop/fault/result.json")
        with self.assertRaisesRegex(ValueError, "timely"):
            f.evaluate(self.small, self.large, self.trial)

    # Even a punctual request is invalid if its deadline used the wrong reference.
    def test_wrong_backup_relative_schedule_is_not_formal(self):
        path = self.small / "laptop/fault/result.json"
        data = json.loads(path.read_text())
        data["scheduled_at_utc"] = "2026-11-05T22:46:12+00:00"
        path.write_text(json.dumps(data))
        shutil.copy2(path, self.large / "laptop/fault/result.json")
        with self.assertRaisesRegex(ValueError, "300 seconds"):
            f.evaluate(self.small, self.large, self.trial)

    # A missing snapshot timestamp cannot establish the formal schedule.
    def test_missing_snapshot_timestamp_is_not_formal(self):
        path = self.small / "server/backup/backup-metadata.json"
        data = json.loads(path.read_text())
        del data["snapshot_finished_at_utc"]
        path.write_text(json.dumps(data))
        shutil.copy2(path, self.large / "server/backup/backup-metadata.json")
        with self.assertRaisesRegex(ValueError, "schedule evidence is missing"):
            f.evaluate(self.small, self.large, self.trial)

    # A plausible lateness field cannot hide a request made outside the window.
    def test_command_start_outside_scheduled_window_is_not_formal(self):
        path = self.small / "laptop/fault/result.json"
        data = json.loads(path.read_text())
        data["command_started_at_utc"] = "2026-11-05T22:49:18+00:00"
        path.write_text(json.dumps(data))
        shutil.copy2(path, self.large / "laptop/fault/result.json")
        with self.assertRaisesRegex(ValueError, "scheduled fault window"):
            f.evaluate(self.small, self.large, self.trial)


if __name__ == "__main__":
    unittest.main()
