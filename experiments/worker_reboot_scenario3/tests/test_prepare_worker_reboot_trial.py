"""Offline checks for ONE worker-reboot trial preparation.

These tests do not reset data, use AWS, start units, or reboot a worker.
They cover preview, ID validation, archived pilot inputs and wrong-host refusal.
"""
import argparse
import contextlib
import importlib.util
import io
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

MODULE = Path(__file__).resolve().parents[1] / "prepare_worker_reboot_trial.py"
spec = importlib.util.spec_from_file_location("prepare_worker_reboot_trial", MODULE)
prepare = importlib.util.module_from_spec(spec)
spec.loader.exec_module(prepare)


class PreparationTests(unittest.TestCase):
    # Preview must remain safe even if an operator supplies a valid trial ID
    def test_preview_does_not_prepare_or_run_commands(self):
        with patch.object(prepare, "prepare", side_effect=AssertionError("prepared")), \
             patch.object(prepare.subprocess, "check_output",
                          side_effect=AssertionError("ran git")), \
             contextlib.redirect_stdout(io.StringIO()) as output:
            with patch("sys.argv", ["prepare_worker_reboot_trial.py",
                                    "--trial-id", "baseline-worker-reboot-1m-01",
                                    "--role", "server"]):
                prepare.main()
        self.assertIn("PREVIEW ONLY", output.getvalue())

    # Both numbered formal runs and a separate attempt are accepted.
    def test_accepts_both_approaches_and_formal_attempt_ids(self):
        for approach in ("baseline", "gitops"):
            for number in range(1, 11):
                trial = f"{approach}-worker-reboot-1m-{number:02d}"
                self.assertEqual(prepare.trial_id(trial), trial)
            attempt = f"{approach}-worker-reboot-1m-01-attempt02"
            self.assertEqual(prepare.trial_id(attempt), attempt)

    # Reject unsafe paths, pilot IDs, other approaches and invalid run numbers.
    def test_rejects_invalid_or_unsafe_ids(self):
        for name in ("baseline-worker-reboot-1m-00",
                     "baseline-worker-reboot-1m-11",
                     "gitops-worker-reboot-1m-00",
                     "other-worker-reboot-1m-01",
                     "baseline-worker-reboot-1m-01/../../other",
                     "baseline-worker-reboot-1m-pilot-01"):
            with self.subTest(name=name), self.assertRaises(argparse.ArgumentTypeError):
                prepare.trial_id(name)

    # The new file is intended to reuse the exact saved baseline pilot
    #  Missing templates would make preparation incomplete.
    def test_pilot_templates_are_present_and_named(self):
        self.assertEqual(prepare.FILES["server"], ("wait-and-backup.sh",))
        self.assertEqual(
            prepare.FILES["observer"],
            ("start-writer.sh", "wait-and-measure.sh", "relay-status.py"),
        )
        for role, filenames in prepare.FILES.items():
            for name in filenames:
                source = prepare.PILOT_EVIDENCE / role / name
                self.assertTrue(source.is_file(), str(source))
                self.assertIn(prepare.PILOT, source.read_text(encoding="utf-8"))

    # Refuse a wrong host before any evidence directory or git command.
    def test_wrong_host_refused_without_writing(self):
        with tempfile.TemporaryDirectory() as root:
            with patch.object(prepare, "REPO", Path(root)), \
                 patch.object(prepare.subprocess, "check_output",
                              side_effect=AssertionError("ran git")):
                with self.assertRaisesRegex(RuntimeError, "intended EC2 host"):
                    prepare.prepare("baseline-worker-reboot-1m-02", "server")
            self.assertEqual(list(Path(root).iterdir()), [])


if __name__ == "__main__":
    unittest.main()
