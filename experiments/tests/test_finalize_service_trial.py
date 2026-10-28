"""Safety checks for the post-run Service finalizer."""
import contextlib
import importlib.util
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

# Import the file directly so these checks work without installing a package.
spec = importlib.util.spec_from_file_location(
    'finalizer', Path(__file__).resolve().parents[1] / 'finalize_service_trial.py')
f = importlib.util.module_from_spec(spec)
spec.loader.exec_module(f)


class FinalizerChecks(unittest.TestCase):
    # Preview must never touch AWS, Git, live services, or trial files.
    def test_preview_is_read_only_and_rejects_wrong_scenario(self):
        with patch('sys.argv', ['finalizer', '--trial-id',
                                'baseline-service-selector-fault-1m-06', '--role', 'observer']), \
             patch.object(f, 'run', side_effect=AssertionError), \
             contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertEqual(f.main(), 0)
            self.assertIn('PREVIEW', output.getvalue())
        with patch('sys.argv', ['finalizer', '--trial-id',
                                'gitops-service-selector-fault-1m-06', '--role', 'server']):
            with self.assertRaises(SystemExit):
                f.main()

    # An earlier upload must be preserved instead of being overwritten.
    def test_archives_refuse_existing_prefix(self):
        with patch.object(f, 'run', return_value='1'):
            with self.assertRaisesRegex(RuntimeError, 'already contains'):
                f.unused_prefix('baseline-service-selector-fault-1m-06', 'observer')

    # The server must reject an incomplete repair before it writes any files.
    def test_server_stops_if_repair_was_not_confirmed(self):
        trial = 'baseline-service-selector-fault-1m-06'
        with tempfile.TemporaryDirectory() as tmp, patch.object(Path, 'home', return_value=Path(tmp)):
            fault = Path(tmp) / 'recovery-evidence' / trial / 'fault-control'
            fault.mkdir(parents=True)
            (fault / 'fault-requested.json').write_text(json.dumps({
                'at_utc': '2026-10-28T18:00:00+00:00', 'lateness_seconds': 1}))
            (fault / 'fault-confirmed.json').write_text(json.dumps({
                'response_received_at_utc': '2026-10-28T18:00:01+00:00'}))
            (fault / 'repair-result.json').write_text(json.dumps({'selector_restored': False}))
            with patch.object(f, 'run', side_effect=AssertionError):
                with self.assertRaisesRegex(RuntimeError, 'repair proof incomplete'):
                    f.server(trial)

    # A missing writer end event leaves the attempt count uncertain.
    def test_observer_waits_for_writer_end(self):
        trial = 'baseline-service-selector-fault-1m-06'
        with tempfile.TemporaryDirectory() as tmp, patch.object(Path, 'home', return_value=Path(tmp)):
            folder = Path(tmp) / 'recovery-evidence' / trial
            (folder / 'measurement').mkdir(parents=True)
            (folder / 'measurement/timing.json').write_text(json.dumps({'outcome': 'recovered'}))
            (folder / 'measurement/verification.json').write_text(json.dumps({
                'backup_records_verified': True}))
            (folder / 'acknowledgements.csv.attempts.jsonl').write_text(
                json.dumps({'event': 'ack'}) + '\n')
            with patch.object(f, 'run', side_effect=AssertionError):
                with self.assertRaisesRegex(RuntimeError, 'Writer has not finished'):
                    f.observer(trial)


if __name__ == '__main__':
    unittest.main()
