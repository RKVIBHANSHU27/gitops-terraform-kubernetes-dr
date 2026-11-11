"""Exercise the real SQLite reduction and independent seed registration offline."""

import argparse
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import prepare_full_cluster_seed as seed


class SeedPreparationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # Create one realistic million-row source so each test starts from the same file.
        cls.directory = tempfile.TemporaryDirectory()
        cls.source = Path(cls.directory.name) / "source.sqlite3"
        with closing(sqlite3.connect(cls.source)) as db:
            db.execute("CREATE TABLE records (id INTEGER PRIMARY KEY AUTOINCREMENT, "
                       "client_ref TEXT UNIQUE NOT NULL, value TEXT NOT NULL, stored_at TEXT)")
            db.executemany("INSERT INTO records(client_ref,value,stored_at) VALUES(?,?,?)",
                           ((f"setup-{i}", f"Record {i}", "2026-11-11")
                            for i in range(1, 1_000_001)))
            db.commit()
        cls.source_hash = seed.sha256(cls.source)

    @classmethod
    def tearDownClass(cls):
        cls.directory.cleanup()

    def setUp(self):
        self.output = Path(self.directory.name) / f"candidate-{self._testMethodName}.sqlite3"
        self.metadata = Path(self.directory.name) / f"candidate-{self._testMethodName}.json"

    def test_100k_candidate_then_verified_manifest(self):
        # Derive exactly 100k records and check the next application write ID.
        with patch.object(seed, "PINNED_1M", self.source_hash):
            candidate = seed.build(argparse.Namespace(
                source=self.source, output=self.output, metadata=self.metadata))
        self.assertEqual(candidate["seed_records"], 100_000)
        # sqlite3's context manager commits but does not close on Windows.
        with closing(sqlite3.connect(self.output)) as db:
            count, last = db.execute("SELECT COUNT(*), MAX(id) FROM records").fetchone()
            self.assertEqual((count, last), (100_000, 100_000))
            self.assertEqual(db.execute("SELECT seq FROM sqlite_sequence WHERE name='records'").fetchone()[0],
                             100_000)

        # Register only an independently downloaded exact version and checksum.
        manifest_path = Path(self.directory.name) / "verified-manifest.json"
        receipt_path = Path(self.directory.name) / "seed-download-receipt.json"
        receipt_path.write_text(json.dumps({
            "VersionId": "s3-version-1", "ContentLength": self.output.stat().st_size,
        }))
        args = argparse.Namespace(
            downloaded_sqlite=self.output, download_receipt=receipt_path,
            seed_records=100_000,
            expected_sha256=candidate["seed_sha256"],
            s3_uri=f"s3://{seed.BUCKET}/backups/unique-100k/seed.sqlite3",
            version_id="s3-version-1", output=manifest_path)
        manifest = seed.register(args)
        self.assertEqual(manifest["seed_sha256"], candidate["seed_sha256"])
        self.assertTrue(manifest["s3_download_verified"])
        with self.assertRaisesRegex(ValueError, "existing output"):
            seed.register(args)

    def test_receipt_must_identify_the_downloaded_version(self):
        # A typed version ID alone cannot establish which object was downloaded.
        receipt = Path(self.directory.name) / "wrong-receipt.json"
        receipt.write_text(json.dumps({"VersionId": "other-version", "ContentLength": 1}))
        with self.assertRaisesRegex(ValueError, "receipt does not match"):
            seed.register(argparse.Namespace(
                output=self.metadata, downloaded_sqlite=self.source,
                download_receipt=receipt, seed_records=1_000_000,
                expected_sha256=seed.PINNED_1M,
                s3_uri=f"s3://{seed.BUCKET}/backups/source/seed.sqlite3",
                version_id="expected-version"))
        self.assertFalse(self.metadata.exists())

    def test_wrong_source_hash_refuses_candidate(self):
        # A different seed must never silently become the 100k formal input.
        with self.assertRaisesRegex(ValueError, "pinned"):
            seed.build(argparse.Namespace(
                source=self.source, output=self.output, metadata=self.metadata))
        self.assertFalse(self.output.exists())


if __name__ == "__main__":
    unittest.main()
