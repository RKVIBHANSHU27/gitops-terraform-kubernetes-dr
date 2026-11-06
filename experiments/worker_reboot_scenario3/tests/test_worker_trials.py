"""Offline checks for the baseline worker-reboot formal runner."""
import argparse
import contextlib
from datetime import timedelta
import importlib.util
import io
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

MODULE = Path(__file__).resolve().parents[1] / 'run_worker_trials.py'
spec = importlib.util.spec_from_file_location('worker_trials', MODULE)
w = importlib.util.module_from_spec(spec)
spec.loader.exec_module(w)


class WorkerTrialTests(unittest.TestCase):
    def setUp(self):
        self.trial = w.trial_name(1)
        self.current = w.now()
        self.backup = {
            'backup_uri': f's3://{w.BUCKET}/backups/{self.trial}/records-backup.sqlite3',
            'backup_sha256': 'a' * 64, 'backup_records': 1000060,
            's3_version_id': 'immutable-version', 'sqlite_integrity_verified': True,
            's3_download_verified': True,
            'snapshot_finished_at_utc': self.current.isoformat()}
        self.state = {
            'trial_id': self.trial, 'published_at_utc': self.current.isoformat(),
            'latest_ack_at': self.current.isoformat(), 'observer_active': True,
            'writer_active': True, 'timing': None, 'first_failure': None,
            'ready': {'backup_sha256': 'a' * 64, 'backup_records': 1000060},
            'last_probe': {'event': 'healthy', 'finished_at_utc': self.current.isoformat()}}

    def test_exactly_ten_formal_ids(self):
        self.assertEqual(w.trial_name(1), 'baseline-worker-reboot-1m-01')
        self.assertEqual(w.trial_name(10), 'baseline-worker-reboot-1m-10')
        for n in (0, 11, -1):
            with self.assertRaises(ValueError):
                w.trial_name(n)

    def test_preview_has_no_external_effects(self):
        with patch.object(w, 'protocol', return_value={'formal_runs': 10}), \
             patch.object(w, 'run', side_effect=AssertionError('External command')), \
             patch.object(w, 'save', side_effect=AssertionError('File write')), \
             contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertEqual(w.main(['--role', 'laptop', '--first', '1', '--last', '10']), 0)
        self.assertIn('formal-01 .. formal-10', output.getvalue())

    def test_seed_must_match_exact_dataset(self):
        proof = {'backup_sha256': w.SEED, 'backup_records': 1000000,
                 'application_records': 1000000, 'additional_records': 0,
                 'backup_records_verified': True}
        w.check_seed(proof)
        for key, value in [('application_records', 1000001), ('additional_records', 1),
                           ('backup_sha256', 'b' * 64), ('backup_records_verified', False)]:
            with self.assertRaises(RuntimeError):
                w.check_seed(dict(proof, **{key: value}))

    def test_backup_verification_and_reboot_deadline(self):
        self.assertEqual(w.backup_deadline(self.backup, self.trial),
                         self.current + timedelta(seconds=300))
        for key, value in [('backup_uri', 's3://wrong'), ('s3_version_id', ''),
                           ('backup_records', 1000000), ('s3_download_verified', False)]:
            with self.assertRaises(RuntimeError):
                w.backup_deadline(dict(self.backup, **{key: value}), self.trial)

    def test_readiness_refuses_stale_or_failed_observer(self):
        w.readiness(self.state, self.backup, self.trial, self.current)
        for key, value in [('observer_active', False), ('writer_active', False),
                           ('first_failure', {'event': 'unhealthy'}), ('trial_id', 'wrong'),
                           ('published_at_utc', (self.current - timedelta(seconds=21)).isoformat())]:
            with self.assertRaises(RuntimeError):
                w.readiness(dict(self.state, **{key: value}), self.backup, self.trial, self.current)

    def test_baseline_requires_stopped_argocd(self):
        app = {'spec': {'source': {'targetRevision': w.REVISION,
               'repoURL': 'https://github.com/RKVIBHANSHU27/gitops-terraform-kubernetes-dr.git',
               'path': 'kubernetes', 'directory': {'include': 'app.yaml'}},
               'syncPolicy': {'automated': {'enabled': False, 'selfHeal': False, 'prune': False}}}}
        controllers = {'items': [{'kind': 'StatefulSet',
                       'metadata': {'name': 'argocd-application-controller'}, 'spec': {'replicas': 0}}]}
        w.require_baseline(app, controllers)
        app['spec']['syncPolicy']['automated']['enabled'] = True
        with self.assertRaises(RuntimeError):
            w.require_baseline(app, controllers)

    def test_evidence_is_not_overwritten(self):
        with tempfile.TemporaryDirectory() as tmp:
            args = argparse.Namespace(role='laptop', archive_root=str(Path(tmp) / 'archives'))
            with patch.object(w, 'REPO', Path(tmp)), patch.object(w, 'protocol', return_value={}), \
                 patch.object(w, 'run', return_value='revision'):
                w.Trial(args, 1)
                with self.assertRaises(RuntimeError):
                    w.Trial(args, 1)

    def test_large_data_is_excluded_from_small_evidence(self):
        with tempfile.TemporaryDirectory() as tmp:
            for name in ('records.sqlite3', 'records.sqlite3-wal',
                         'recovered-records.json', 'full.tar.gz'):
                file = Path(tmp) / name
                file.write_bytes(b'x')
                self.assertFalse(w.small_file(file), name)
            file = Path(tmp) / 'verification.json'
            file.write_text('{}')
            self.assertTrue(w.small_file(file))

    @unittest.skipIf(os.name == 'nt', 'Bash reset preview is checked on the EC2 hosts')
    def test_reset_accepts_only_planned_formal_ids(self):
        script = w.REPO / 'scripts/reset-service-dataset.sh'
        if not script.is_file():
            self.skipTest('Full repository is not present in this workspace')
        for trial in ('baseline-worker-reboot-1m-01', 'baseline-worker-reboot-1m-10',
                      'gitops-worker-reboot-1m-pilot-02'):
            result = subprocess.run(['bash', str(script), trial, '--preview'], capture_output=True)
            self.assertEqual(result.returncode, 0, trial)
        for trial in ('baseline-worker-reboot-1m-00', 'baseline-worker-reboot-1m-11'):
            result = subprocess.run(['bash', str(script), trial, '--preview'], capture_output=True)
            self.assertNotEqual(result.returncode, 0, trial)


if __name__ == '__main__':
    unittest.main()
