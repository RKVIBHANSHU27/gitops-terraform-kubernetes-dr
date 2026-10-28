"""Safety checks for the two-host Service pilot runner."""
import contextlib
import importlib.util
import io
import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from subprocess import CompletedProcess
from unittest.mock import patch

# Load the runner directly from experiments, matching the repository test layout.
spec = importlib.util.spec_from_file_location(
    'automate_service_trial', Path(__file__).resolve().parents[1] / 'automate_service_trial.py')
runner = importlib.util.module_from_spec(spec)
spec.loader.exec_module(runner)


class SafetyChecks(unittest.TestCase):
    # Preview must have no AWS, Kubernetes, file creation or service side effects.
    def test_preview_never_runs_commands_or_creates_trial(self):
        with patch('sys.argv', ['runner', '--trial-id', 'baseline-service-selector-fault-1m-04',
                                '--role', 'server']), patch.object(runner, 'run', side_effect=AssertionError), \
             patch.object(runner, 'publish', side_effect=AssertionError), \
             contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertEqual(runner.main(), 0)
            self.assertIn('PREVIEW', output.getvalue())

    # Limit this first pilot to new baseline Service trial IDs.
    def test_rejects_gitops_and_attempt_id_in_pilot(self):
        for trial in ('gitops-service-selector-fault-1m-04',
                      'baseline-service-selector-fault-1m-04-attempt02'):
            with patch('sys.argv', ['runner', '--trial-id', trial, '--role', 'server']):
                with self.assertRaises(SystemExit):
                    runner.main()

    # A wrong application count cannot be accepted as the common seed.
    def test_rejects_incorrect_seed_without_starting_services(self):
        with tempfile.TemporaryDirectory() as folder:
            proof = Path(folder) / 'seed-verification.json'
            proof.write_text(json.dumps({'backup_sha256': runner.SEED_HASH,
                                         'backup_records': 1_000_000,
                                         'application_records': 999_999,
                                         'backup_records_verified': True,
                                         'additional_records': 0}))
            with self.assertRaises(RuntimeError):
                runner.check_seed(proof)

    # Never overwrite an earlier attempt or its partial evidence.
    def test_existing_trial_folder_is_preserved(self):
        with tempfile.TemporaryDirectory() as folder, \
             patch.object(Path, 'home', return_value=Path(folder)), \
             patch.object(runner, 'run', side_effect=AssertionError):
            (Path(folder) / 'recovery-evidence' / 'baseline-service-selector-fault-1m-04').mkdir(parents=True)
            with self.assertRaisesRegex(RuntimeError, 'exists'):
                runner.prepare('baseline-service-selector-fault-1m-04', 'server')

    # A marker from before this host's preparation cannot start its next phase.
    def test_stale_handoff_marker_is_rejected(self):
        trial = 'baseline-service-selector-fault-1m-04'
        with tempfile.TemporaryDirectory() as folder, patch.object(Path, 'home', return_value=Path(folder)):
            directory = Path(folder) / 'recovery-evidence' / trial
            directory.mkdir(parents=True)
            prepared = datetime.now(timezone.utc)
            (directory / 'trial.json').write_text(json.dumps({'prepared_at_utc': prepared.isoformat()}))

            def fake_download(command, **kwargs):
                Path(command[-1]).write_text(json.dumps({
                    'trial_id': trial, 'phase': 'server-started',
                    'at_utc': (prepared - timedelta(minutes=5)).isoformat()}))
                return CompletedProcess(command, 0, '', '')

            with patch.object(runner.subprocess, 'run', side_effect=fake_download):
                with self.assertRaisesRegex(RuntimeError, 'Stale'):
                    runner.wait_marker(trial, 'server-started', timeout=1)


if __name__ == '__main__':
    unittest.main()
