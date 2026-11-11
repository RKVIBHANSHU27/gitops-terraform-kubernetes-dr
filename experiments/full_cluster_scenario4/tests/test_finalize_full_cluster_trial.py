"""Offline acceptance and rejection tests for RTO, RPO, and archive evidence."""

import json
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import finalize_full_cluster_trial as finalizer


class FinalizationTests(unittest.TestCase):
    trial = "baseline-full-cluster-1m-01"

    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.small = Path(self.directory.name) / "small"
        self.large = Path(self.directory.name) / "large"
        self._fixture()

    def save(self, relative, data):
        path = self.small / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data) + "\n", encoding="utf-8")

    def change_both(self, relative, update):
        # Keep archive hashes equal while testing a semantic validation failure.
        for root in (self.small, self.large):
            path = root / relative
            data = json.loads(path.read_text())
            update(data)
            path.write_text(json.dumps(data) + "\n")

    def _fixture(self):
        # Two roles share the same frozen seed and revision.
        for role in ("server", "observer"):
            self.save(f"{role}/trial.json", {
                "trial_id": self.trial, "role": role, "approach": "baseline",
                "seed_records": 1_000_000, "seed_sha256": "f" * 64,
                "seed_s3_version_id": "seed-version", "code_revision": "b" * 40,
                "application_revision": finalizer.REVISION,
            })
            self.save(f"{role}/seed-verification.json", {
                "backup_sha256": "f" * 64, "backup_records": 1_000_000,
                "application_records": 1_000_000, "additional_records": 0,
                "backup_records_verified": True,
            })
        self.save("server/backup/backup-metadata.json", {
            "backup_records": 1_000_005, "backup_sha256": "a" * 64,
            "sqlite_integrity_verified": True, "s3_download_verified": True,
            "s3_version_id": "backup-version", "snapshot_finished_at_utc": "2026-11-11T22:44:12+00:00",
        })
        self.save("observer/measurement/timing.json", {
            "outcome": "recovered", "observed_recovery_seconds": 517.25,
            "backup_sha256": "a" * 64,
        })
        self.save("observer/measurement/verification.json", {
            "backup_sha256": "a" * 64, "backup_records_verified": True,
            "backup_records": 1_000_005,
        })
        self.save("laptop/fault/result.json", {
            "outcome": "command_succeeded", "scheduled_at_utc": "2026-11-11T22:49:12+00:00",
            "command_started_at_utc": "2026-11-11T22:49:12+00:00",
        })
        self.save("observer/loss.json", {
            "failure_at_utc": "2026-11-11T22:49:12+00:00", "outcome": "no_observed_loss",
            "acknowledged_before_failure": 10, "verified_pre_failure_records": 10,
            "missing_records": 0, "changed_client_refs": [], "duplicate_reference_count": 0,
            "has_gaps_before_later_verified_records": False,
            "latest_verified_ack_gap_seconds": 1.3, "verified_prefix_ack_gap_seconds": 1.3,
        })
        self.save("server/configuration-verification.json", {"configuration_matches": True})
        self.save("laptop/terraform-before.json", {
            "instance_id": {"value": "server-old"},
            "worker_instance_id": {"value": "worker-old"},
            "observer_instance_id": {"value": "observer-same"},
        })
        self.save("laptop/terraform-after.json", {
            "instance_id": {"value": "server-new"},
            "worker_instance_id": {"value": "worker-new"},
            "observer_instance_id": {"value": "observer-same"},
        })
        self.save("laptop/plan-summary.json", {
            "trial_id": self.trial,
            "addresses": ["aws_instance.server", "aws_instance.worker"],
            "actions": "delete,create", "observer_instance_id": "observer-same",
        })
        self.save("server/nodes-after.json", {"items": [
            {"metadata": {"name": name}, "status": {"conditions": [
                {"type": "Ready", "status": "True"},
            ]}} for name in ("k3s-server-1", "k3s-worker-1")
        ]})
        self.save("observer/post-recovery-read.json", {
            "record": {"client_ref": "after", "id": 1_000_006,
                       "stored_at": "2026-11-11T23:00:00Z", "value": "ok"},
        })
        self.save("server/recovery-steps.jsonl", {"name": "restore-application",
                                                   "at_utc": "2026-11-11T22:55:00Z"})
        journal = self.small / "observer/acknowledgements.csv.attempts.jsonl"
        journal.parent.mkdir(parents=True, exist_ok=True)
        journal.write_text("".join(json.dumps(item) + "\n" for item in (
            {"event": "attempt", "client_ref": "before"},
            {"event": "ack", "client_ref": "before"},
            {"event": "run_end", "acknowledged": 10},
        )))
        (self.small / "observer/post-recovery-write.csv").write_text(
            "client_ref,id,stored_at,value\nafter,1000006,2026-11-11T23:00:00Z,ok\n")
        shutil.copytree(self.small, self.large)

    def test_valid_no_loss_and_positive_recovery_point_gap(self):
        # A positive time gap is compatible with zero lost acknowledged writes.
        result = finalizer.evaluate(self.small, self.large, self.trial)
        self.assertEqual(result["observed_recovery_seconds"], 517.25)
        self.assertEqual(result["missing_acknowledged"], 0)
        self.assertEqual(result["latest_verified_ack_gap_seconds"], 1.3)

    def test_trailing_acknowledged_loss_is_reported(self):
        # Do not discard a valid run solely because its recovery point lost trailing writes.
        def lose_tail(loss):
            loss.update(outcome="trailing_records_lost", verified_pre_failure_records=8,
                        missing_records=2, latest_verified_ack_gap_seconds=4.4)
        self.change_both("observer/loss.json", lose_tail)
        result = finalizer.evaluate(self.small, self.large, self.trial)
        self.assertEqual(result["missing_acknowledged"], 2)
        self.assertEqual(result["latest_verified_ack_gap_seconds"], 4.4)

    def test_late_fault_or_unreplaced_worker_is_rejected(self):
        # Both scheduling and the Terraform outputs must prove the intended fault.
        self.change_both("laptop/fault/result.json",
                         lambda fault: fault.update(command_started_at_utc="2026-11-11T22:49:18+00:00"))
        with self.assertRaisesRegex(ValueError, "fault window"):
            finalizer.evaluate(self.small, self.large, self.trial)
        self.change_both("laptop/fault/result.json",
                         lambda fault: fault.update(command_started_at_utc="2026-11-11T22:49:12+00:00"))
        self.change_both("laptop/terraform-after.json",
                         lambda output: output["worker_instance_id"].update(value="worker-old"))
        with self.assertRaisesRegex(ValueError, "Both cluster nodes"):
            finalizer.evaluate(self.small, self.large, self.trial)

    def test_missing_recovery_point_or_changed_archive_is_rejected(self):
        # Require a measurable gap when acknowledged writes are missing.
        self.change_both("observer/loss.json", lambda loss: loss.update(
            outcome="trailing_records_lost", verified_pre_failure_records=8,
            missing_records=2, latest_verified_ack_gap_seconds=None))
        with self.assertRaisesRegex(ValueError, "recovery point"):
            finalizer.evaluate(self.small, self.large, self.trial)
        # The two archives must also contain matching evidence bytes.
        (self.large / "server/trial.json").write_text("{}")
        with self.assertRaisesRegex(ValueError, "archive mismatch"):
            finalizer.evaluate(self.small, self.large, self.trial)

    def test_declared_seed_without_matching_reset_proof_is_rejected(self):
        # Trial metadata alone cannot establish the database's starting state.
        self.change_both("server/seed-verification.json",
                         lambda proof: proof.update(application_records=999_999))
        with self.assertRaisesRegex(ValueError, "verified starting seed"):
            finalizer.evaluate(self.small, self.large, self.trial)

    def test_pilot_cannot_be_finalized_as_formal(self):
        with self.assertRaisesRegex(ValueError, "Pilot"):
            finalizer.evaluate(self.small, self.large, "baseline-full-cluster-1m-pilot-04")

    def test_wrong_plan_or_unready_replacement_node_is_rejected(self):
        # Output IDs alone cannot prove what Terraform planned or node health.
        self.change_both("laptop/plan-summary.json",
                         lambda p: p.update(addresses=["aws_instance.server", "aws_instance.observer"]))
        with self.assertRaisesRegex(ValueError, "replacement plan"):
            finalizer.evaluate(self.small, self.large, self.trial)
        self.change_both("laptop/plan-summary.json",
                         lambda p: p.update(addresses=["aws_instance.server", "aws_instance.worker"]))
        self.change_both("server/nodes-after.json",
                         lambda n: n["items"][1]["status"]["conditions"][0].update(status="False"))
        with self.assertRaisesRegex(ValueError, "not Ready"):
            finalizer.evaluate(self.small, self.large, self.trial)

    def test_existing_large_summary_never_creates_small_summary(self):
        # A repeated finalization must not leave only one archive updated.
        existing = self.large / "analysis/summary.json"
        existing.parent.mkdir()
        existing.write_text("{}")
        argv = ["finalize_full_cluster_trial.py", "--trial-id", self.trial,
                "--small", str(self.small), "--large", str(self.large), "--finalize"]
        with patch.object(sys, "argv", argv), self.assertRaises(SystemExit):
            finalizer.main()
        self.assertFalse((self.small / "analysis/summary.json").exists())


if __name__ == "__main__":
    unittest.main()
