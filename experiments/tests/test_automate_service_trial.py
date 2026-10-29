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
    # Preview must have no AWS, Kubernetes, file creation or service side effects
    def test_preview_never_runs_commands_or_creates_trial(self):
        with patch('sys.argv', ['runner', '--trial-id', 'baseline-service-selector-fault-1m-04',
                                '--role', 'server']), patch.object(runner, 'run', side_effect=AssertionError), \
             patch.object(runner, 'publish', side_effect=AssertionError), \
             contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertEqual(runner.main(), 0)
            self.assertIn('PREVIEW', output.getvalue())

    # Accept GitOps preview without any side effects, still reject retries.
    def test_gitops_preview_and_invalid_ids(self):
        with patch('sys.argv', ['runner', '--trial-id', 'gitops-service-selector-fault-1m-01',
                                '--role', 'server']), patch.object(runner, 'run', side_effect=AssertionError), \
             contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertEqual(runner.main(), 0)
            self.assertIn('PREVIEW', output.getvalue())
        for trial in ('gitops-service-selector-fault-1m-01-attempt02',
                      'baseline-service-selector-fault-1m-04-attempt02',
                      'gitops-deployment-deletion-1m-01'):
            with patch('sys.argv', ['runner', '--trial-id', trial, '--role', 'server']):
                with self.assertRaises(SystemExit):
                    runner.main()

    # A wrong application count cannot be accepted as the common seed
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

    # Refuse an unexpected Application source before enabling ArgoCD.
    def test_activation_checks_pinned_application_before_patch(self):
        trial = 'gitops-service-selector-fault-1m-01'
        with tempfile.TemporaryDirectory() as folder:
            app = {'spec': {'source': {'targetRevision': 'wrong'},
                            'syncPolicy': {'automated': {'enabled': False, 'selfHeal': False}}}}
            commands = []
            def fake_run(*args, capture=False):
                commands.append(args)
                return json.dumps(app)
            with patch.object(runner, 'run', side_effect=fake_run):
                with self.assertRaisesRegex(RuntimeError, 'source or destination'):
                    runner.activate_gitops(Path(folder))
            self.assertEqual(len(commands), 1)
            self.assertNotIn('patch', commands[0])

    # An unexpected running controller stops activation before any patch or scale.
    def test_activation_rejects_running_controller(self):
        app = {'spec': {'source': {
            'targetRevision': runner.REVISION,
            'repoURL': 'https://github.com/RKVIBHANSHU27/gitops-terraform-kubernetes-dr.git',
            'path': 'kubernetes', 'directory': {'include': 'app.yaml'}},
            'destination': {'server': 'https://kubernetes.default.svc', 'namespace': 'thesis-dr'},
            'syncPolicy': {'automated': {'enabled': False, 'selfHeal': False}}}}
        resources = {'items': [{'kind': 'Deployment', 'metadata': {'name': name},
                                'spec': {'replicas': 1 if name == 'argocd-redis' else 0}}
                               for name in runner.ARGO_DEPLOYMENTS] +
                              [{'kind': 'StatefulSet', 'metadata': {'name': runner.ARGO_CONTROLLER},
                                'spec': {'replicas': 0}}]}
        commands = []
        def fake_run(*args, capture=False):
            commands.append(args)
            return json.dumps(app if 'application/dr-test-app' in args else resources)
        with tempfile.TemporaryDirectory() as folder, patch.object(runner, 'run', side_effect=fake_run):
            with self.assertRaisesRegex(RuntimeError, 'controllers must be stopped'):
                runner.activate_gitops(Path(folder))
        self.assertEqual(len(commands), 2)
        self.assertFalse(any('patch' in args or 'scale' in args for args in commands))

    # A GitOps reset must finish and ArgoCD must be ready before seed handoff.
    def test_gitops_server_enables_before_publishing_seed(self):
        trial = 'gitops-service-selector-fault-1m-01'
        with tempfile.TemporaryDirectory() as folder:
            directory = Path(folder)
            (directory / 'seed-verification.json').write_text(json.dumps({
                'backup_sha256': runner.SEED_HASH, 'backup_records': 1_000_000,
                'application_records': 1_000_000, 'backup_records_verified': True,
                'additional_records': 0}))
            events = []
            def fake_run(*args, **kwargs):
                events.append(args)
            with patch.object(runner, 'require_unused_key'), \
                 patch.object(runner, 'prepare', return_value=directory), \
                 patch.object(runner, 'run', side_effect=fake_run), \
                 patch.object(runner, 'activate_gitops', side_effect=lambda d: events.append(('activate',))), \
                 patch.object(runner, 'wait_marker'), \
                 patch.object(runner, 'unit_active', return_value=True), \
                 patch.object(runner, 'publish', side_effect=lambda *a: events.append(('publish',))):
                (directory / 'fault-control').mkdir()
                (directory / 'fault-control/desired-service.json').write_text('{}')
                runner.server(trial)
            self.assertLess(events.index(('activate',)), next(i for i, e in enumerate(events)
                            if e[:3] == ('aws', 's3api', 'put-object')))


if __name__ == '__main__':
    unittest.main()
