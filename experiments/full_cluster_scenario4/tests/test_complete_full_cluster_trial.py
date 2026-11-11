"""Verify that manual recovery steps require opt-in and keep one journal entry."""

import argparse
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import complete_full_cluster_trial as completion


class RecoveryStepTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.evidence = Path(self.temporary.name) / "evidence"

    def options(self, execute):
        return argparse.Namespace(
            evidence_dir=self.evidence, name="safe-check", execute=execute,
            command=["--", sys.executable, "-c", "print('checked')"],
        )

    def test_preview_does_not_run_or_write_evidence(self):
        # A mistyped recovery command in preview must not create a trial folder.
        self.assertEqual(completion.step(self.options(False)), 0)
        self.assertFalse(self.evidence.exists())

    def test_execute_records_one_step_and_rejects_duplicate(self):
        # Confirm the explicit command runs once and preserves its UTC journal.
        self.assertEqual(completion.step(self.options(True)), 0)
        self.assertIn("checked", (self.evidence / "step-safe-check.log").read_text())
        lines = (self.evidence / "recovery-steps.jsonl").read_text().splitlines()
        self.assertEqual(len(lines), 1)
        with self.assertRaisesRegex(ValueError, "already recorded"):
            completion.step(self.options(True))
        self.assertEqual(len((self.evidence / "recovery-steps.jsonl").read_text().splitlines()), 1)


if __name__ == "__main__":
    unittest.main()
