"""Offline rejection tests for pre-fault seed and completed backup gates."""

import json
from datetime import datetime, timedelta, timezone
from io import BytesIO
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import automate_full_cluster_trial as automation


class CoordinatorGateTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.directory = Path(self.temporary.name)
        self.trial = "baseline-full-cluster-100k-01"

    def test_seed_guard_uses_selected_size_and_checksum(self):
        # A 100k run must not accidentally accept a 1m proof or another hash.
        path = self.directory / "seed-verification.json"
        record = {"seed_records": 100_000, "seed_sha256": "a" * 64}
        proof = {"backup_records": 100_000, "application_records": 100_000,
                 "backup_sha256": "a" * 64, "additional_records": 0,
                 "backup_records_verified": True}
        path.write_text(json.dumps(proof))
        automation.check_seed(path, record)
        proof["application_records"] = 1_000_000
        path.write_text(json.dumps(proof))
        with self.assertRaisesRegex(RuntimeError, "frozen trial seed"):
            automation.check_seed(path, record)

    def test_backup_gate_reads_root_owned_metadata_and_rejects_seed_only(self):
        # The coordinator must use sudo cat after the backup unit stops.
        record = {"backup_uri": f"s3://{automation.BUCKET}/backups/{self.trial}/records-backup.sqlite3",
                  "backup_records": 100_000, "sqlite_integrity_verified": True,
                  "s3_download_verified": True, "s3_version_id": "v1"}
        with (patch.object(automation, "unit_active", return_value=False),
              patch.object(automation, "run", return_value=json.dumps(record)) as command):
            with self.assertRaisesRegex(RuntimeError, "metadata did not verify"):
                automation.wait_verified_backup(self.trial, self.directory, 100_000)
            self.assertEqual(command.call_args.args[:3], ("sudo", "-n", "cat"))
            record["backup_records"] += 1
            command.return_value = json.dumps(record)
            automation.wait_verified_backup(self.trial, self.directory, 100_000)


    def test_replacement_monitoring_targets(self):
        # Prepare the discovery file with the replacement nodes' IDs
        # and exporter addresses.
        discovery = self.directory / "thesis-monitoring/targets"
        discovery.mkdir(parents=True)
        (discovery / "nodes.json").write_text(json.dumps([
            {"labels": {"role": "server", "ec2_instance_id": "i-new-server"},
             "targets": ["10.0.0.1:9100"]},
            {"labels": {"role": "worker", "ec2_instance_id": "i-new-worker"},
             "targets": ["10.0.0.2:9100"]},
        ]))

        # Build Prometheus target records with controlled health
        # and last-scrape times.
        def target(role, instance_id, address, health="up", age=5):
            scrape = datetime.now(timezone.utc) - timedelta(seconds=age)
            return {
                "labels": {"job": "node-resources", "role": role,
                           "ec2_instance_id": instance_id},
                "scrapeUrl": f"http://{address}/metrics",
                "health": health,
                "lastScrape": scrape.isoformat(),
            }

        server = target("server", "i-new-server", "10.0.0.1:9100")
        worker = target("worker", "i-new-worker", "10.0.0.2:9100")

        # Return a Prometheus API response without contacting the network.
        def response(targets):
            payload = {"data": {"activeTargets": targets}}
            return BytesIO(json.dumps(payload).encode("utf-8"))

        # Accept two fresh replacement targets and save their identities
        # in the trial evidence.
        with (
            patch.object(automation.Path, "home", return_value=self.directory),
            patch.object(
                automation, "urlopen",
                side_effect=lambda *a, **k: response([server, worker])
            ),
        ):
            automation.wait_replacement_monitoring(self.directory)

        saved = json.loads(
            (self.directory / "monitoring-after.json").read_text()
        )
        self.assertEqual(saved["expected"]["server"][0], "i-new-server")
        self.assertEqual(saved["expected"]["worker"][0], "i-new-worker")

        # Reject a down server, a stale scrape, and an old instance ID.
        # Advance the mocked clock so each failure exits without waiting.
        invalid_servers = [
            target("server", "i-new-server", "10.0.0.1:9100",
                   health="down"),
            target("server", "i-new-server", "10.0.0.1:9100",
                   age=120),
            target("server", "i-old-server", "10.0.0.1:9100"),
        ]
        for index, invalid_server in enumerate(invalid_servers):
            with (
                self.subTest(case=index),
                patch.object(automation.Path, "home",
                             return_value=self.directory),
                patch.object(
                    automation, "urlopen",
                    side_effect=lambda *a, **k: response(
                        [invalid_server, worker]
                    ),
                ),
                patch.object(automation.time, "monotonic",
                             side_effect=[0, 0, 181]),
                patch.object(automation.time, "sleep"),
            ):
                with self.assertRaisesRegex(
                    RuntimeError, "monitoring was not verified"
                ):
                    automation.wait_replacement_monitoring(self.directory)


if __name__ == "__main__":
    unittest.main()
