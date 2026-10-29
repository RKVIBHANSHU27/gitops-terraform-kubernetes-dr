"""Safety checks for the post-run Service finalizer."""
import contextlib
import importlib.util
import io
import json
import tempfile
import unittest
from pathlib import Path
from subprocess import CompletedProcess
from unittest.mock import patch

# Import the file directly so these checks work without installing a package.
spec = importlib.util.spec_from_file_location(
    'finalizer', Path(__file__).resolve().parents[1] / 'finalize_service_trial.py')
f = importlib.util.module_from_spec(spec)
spec.loader.exec_module(f)


class FinalizerChecks(unittest.TestCase):
    # Both approaches preview without touching AWS, Git, live services or files.
    def test_preview_is_read_only_and_rejects_wrong_scenario(self):
        for approach in ('baseline', 'gitops'):
            with patch('sys.argv', ['finalizer', '--trial-id',
                                    f'{approach}-service-selector-fault-1m-06', '--role', 'observer']), \
                 patch.object(f, 'run', side_effect=AssertionError), \
                 contextlib.redirect_stdout(io.StringIO()) as output:
                self.assertEqual(f.main(), 0)
                self.assertIn('PREVIEW', output.getvalue())
        with patch('sys.argv', ['finalizer', '--trial-id',
                                'gitops-deployment-deletion-1m-06', '--role', 'server']):
            with self.assertRaises(SystemExit):
                f.main()

    # An earlier upload must be preserved instead of being overwritten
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

    # A missing writer end event leaves the attempt count uncertain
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

    # GitOps must have a confirmed ArgoCD observation, never a manual repair.
    def test_server_rejects_incomplete_gitops_reconciliation(self):
        trial = 'gitops-service-selector-fault-1m-01'
        with tempfile.TemporaryDirectory() as tmp, patch.object(Path, 'home', return_value=Path(tmp)):
            fault = Path(tmp) / 'recovery-evidence' / trial / 'fault-control'
            fault.mkdir(parents=True)
            (fault / 'fault-requested.json').write_text(json.dumps({
                'at_utc': '2026-10-29T10:00:00+00:00', 'lateness_seconds': 1}))
            (fault / 'fault-confirmed.json').write_text(json.dumps({
                'response_received_at_utc': '2026-10-29T10:00:01+00:00'}))
            (fault / 'reconciliation-result.json').write_text(json.dumps({
                'outcome': 'selector_restored_and_argocd_synced',
                'imperative_repair_performed': True}))
            (fault / 'selector-restored-observation.json').write_text(json.dumps({
                'observed_at_utc': '2026-10-29T10:00:02+00:00'}))
            (fault / 'argocd-after.json').write_text(json.dumps({
                'status': {'sync': {'status': 'Synced'}, 'health': {'status': 'Healthy'}}}))
            with patch.object(f, 'run', side_effect=AssertionError):
                with self.assertRaisesRegex(RuntimeError, 'GitOps reconciliation proof incomplete'):
                    f.server(trial)

    # Complete ArgoCD proof reaches configuration verification without a repair command.
    def test_server_accepts_gitops_reconciliation_proof(self):
        trial = 'gitops-service-selector-fault-1m-01'
        with tempfile.TemporaryDirectory() as tmp, patch.object(Path, 'home', return_value=Path(tmp)):
            directory = Path(tmp) / 'recovery-evidence' / trial
            fault = directory / 'fault-control'
            fault.mkdir(parents=True)
            for name, body in {
                'fault-requested.json': {'at_utc': '2026-10-29T10:00:00+00:00',
                                         'lateness_seconds': 1},
                'fault-confirmed.json': {'response_received_at_utc': '2026-10-29T10:00:01+00:00'},
                'reconciliation-result.json': {'outcome': 'selector_restored_and_argocd_synced',
                                               'imperative_repair_performed': False},
                'selector-restored-observation.json': {'observed_at_utc': '2026-10-29T10:00:02+00:00'},
                'argocd-after.json': {'status': {'sync': {'status': 'Synced',
                                                        'revision': f.REVISION},
                                                 'health': {'status': 'Healthy'}}},
            }.items():
                (fault / name).write_text(json.dumps(body))
            (fault / 'expected.json').write_text('{}')

            def fake_run(*args, capture=False):
                if args[:3] == ('systemctl', 'show', f'thesis-{trial}-control.service'):
                    return 'Result=success'
                if 'verify_configuration.py' in ' '.join(args):
                    (directory / 'configuration-verification.json').write_text(
                        json.dumps({'configuration_matches': True}))
                return None

            with patch.object(f, 'run', side_effect=fake_run), \
                 patch.object(f.subprocess, 'run', return_value=CompletedProcess([], 0, '{}')), \
                 patch.object(f, 'save_journal'), patch.object(f, 'save_revision'), \
                 patch.object(f, 'archive') as archive:
                f.server(trial)
            archive.assert_called_once_with(trial, 'server', directory, root=True)


if __name__ == '__main__':
    unittest.main()
