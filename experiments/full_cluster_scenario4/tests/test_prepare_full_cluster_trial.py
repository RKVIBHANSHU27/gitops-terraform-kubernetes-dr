"""Offline checks for trial identity, matching seed sizes, and committed code."""

import json
from contextlib import redirect_stdout
import io
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import prepare_full_cluster_trial as preparation


class TrialPreparationTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.manifest = Path(self.directory.name) / "seed-manifest.json"

    def seed(self, count):
        self.manifest.write_text(json.dumps({
            "seed_records": count,
            "seed_sha256": preparation.PINNED_1M if count == 1_000_000 else "a" * 64,
            "seed_uri": f"s3://{preparation.BUCKET}/backups/frozen-seed.sqlite3",
            "s3_version_id": "version-1",
            "application_revision": preparation.REVISION,
            "sqlite_integrity_verified": True,
            "s3_download_verified": True,
        }))

    def test_both_sizes_and_approaches_share_frozen_settings(self):
        for size, count in (("100k", 100_000), ("1m", 1_000_000)):
            self.seed(count)
            for approach in ("baseline", "gitops"):
                with self.subTest(size=size, approach=approach):
                    with patch.object(preparation.subprocess, "check_output",
                                      side_effect=["b" * 40, ""]):
                        trial = preparation.plan(
                            f"{approach}-full-cluster-{size}-01", "observer", self.manifest)
                    self.assertEqual(trial["seed_records"], count)
                    self.assertEqual(trial["backup_delay_seconds"], 60)
                    self.assertEqual(trial["fault_after_snapshot_seconds"], 300)
                    self.assertEqual(trial["observer_max_seconds"], 3600)

    def test_wrong_seed_size_or_unverified_manifest_stops_preparation(self):
        self.seed(100_000)
        with self.assertRaisesRegex(ValueError, "Seed manifest"):
            preparation.plan("baseline-full-cluster-1m-01", "server", self.manifest)
        record = json.loads(self.manifest.read_text())
        record["s3_download_verified"] = False
        self.manifest.write_text(json.dumps(record))
        with self.assertRaisesRegex(ValueError, "Seed manifest"):
            preparation.plan("baseline-full-cluster-100k-01", "server", self.manifest)

    def test_one_million_manifest_requires_the_pinned_seed(self):
        # An otherwise well-formed S3 manifest must not replace the original seed.
        self.seed(1_000_000)
        data = json.loads(self.manifest.read_text())
        data["seed_sha256"] = "a" * 64
        self.manifest.write_text(json.dumps(data))
        with self.assertRaisesRegex(ValueError, "Seed manifest"):
            preparation.plan("baseline-full-cluster-1m-01", "server", self.manifest)

    def test_generated_observer_helpers_use_the_100k_threshold(self):
        # Exercise preparation itself: old pilot IDs must disappear from every
        # generated helper, and the measurement threshold must change to 100k.
        self.seed(100_000)
        source = Path(self.directory.name) / "pilot/observer"
        source.mkdir(parents=True)
        pilot = preparation.PILOT_ID
        (source / "start-writer.sh").write_text(
            f"#!/usr/bin/env bash\n# Writer\necho {pilot} --duration 1200\n")
        (source / "wait-and-measure.sh").write_text(
            f"#!/usr/bin/env bash\n# Measurement\necho {pilot} '<= 1_000_000' --max-seconds 900\n")
        (source / "relay-status.py").write_text(
            f"# Relay\ntrial = '{pilot}'\n# deadline\ndeadline = time.monotonic() + 1800\n")
        target = Path(self.directory.name) / "prepared"
        argv = ["prepare_full_cluster_trial.py", "--trial-id",
                "baseline-full-cluster-100k-01", "--role", "observer",
                "--seed-manifest", str(self.manifest), "--output-dir", str(target),
                "--prepare"]
        with (patch.object(preparation, "PILOT_HELPERS", source.parent),
              patch.object(sys, "argv", argv),
              patch.object(preparation.subprocess, "check_output", side_effect=["b" * 40, ""]),
              patch.object(preparation.subprocess, "run") as syntax_check,
              redirect_stdout(io.StringIO())):
            preparation.main()
        # Linux performs bash -n during the real trial. This offline test checks
        # the requested command without sending a Windows temp path to Bash.
        self.assertEqual(syntax_check.call_count, 3)
        for name in ("start-writer.sh", "wait-and-measure.sh", "relay-status.py"):
            rendered = (target / name).read_text()
            self.assertNotIn(pilot, rendered)
            self.assertIn("# Trial-local", rendered)
        self.assertIn("<= 100000", (target / "wait-and-measure.sh").read_text())
        self.assertIn("--duration 4200", (target / "start-writer.sh").read_text())

    def test_dirty_controller_or_wrong_trial_id_stops_preparation(self):
        self.seed(1_000_000)
        with patch.object(preparation.subprocess, "check_output",
                          side_effect=["b" * 40, " M experiments/full_cluster_scenario4/foo.py"]):
            with self.assertRaisesRegex(ValueError, "committed"):
                preparation.plan("gitops-full-cluster-1m-01", "server", self.manifest)
        with self.assertRaisesRegex(ValueError, "Use approach"):
            preparation.plan("baseline-full-cluster-1m-06", "server", self.manifest)


if __name__ == "__main__":
    unittest.main()
