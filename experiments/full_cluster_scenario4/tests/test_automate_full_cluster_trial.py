"""Offline rejection tests for pre-fault seed and completed backup gates."""

import json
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


if __name__ == "__main__":
    unittest.main()
