import copy
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from datetime import timedelta

spec = importlib.util.spec_from_file_location('control', Path(__file__).resolve().parents[1] / 'service_trial_control.py')
c = importlib.util.module_from_spec(spec)
spec.loader.exec_module(c)

# Simulate Kubernetes and S3 responses without contacting AWS.
class ControllerTest(unittest.TestCase):
    # Prepare temporary control files and simulated cluster responses.
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.control = patch.object(c, 'CONTROL', Path(self.tmp.name))
        self.control.start()
        self.addCleanup(self.control.stop)
        self.at = c.now()
        approach = patch.object(c, 'APPROACH', 'gitops')
        approach.start(); self.addCleanup(approach.stop)
        self.metadata = {'backup_uri': f's3://{c.BUCKET}/backups/{c.TRIAL_ID}/records-backup.sqlite3',
                         'backup_sha256': 'a'*64, 'sqlite_integrity_verified': True,
                         's3_download_verified': True, 's3_version_id': 'version',
                         'backup_records': 1000600,
                         'snapshot_finished_at_utc': (self.at-timedelta(seconds=301)).isoformat()}
        (c.CONTROL/'backup-metadata.json').write_text(json.dumps(self.metadata))
        self.state = {'trial_id': c.TRIAL_ID, 'published_at_utc': self.at.isoformat(),
                      'latest_ack_at': self.at.isoformat(), 'observer_active': True,
                      'writer_active': True, 'ready': {'backup_sha256':'a'*64},
                      'last_probe': {'event':'healthy','finished_at_utc': self.at.isoformat()}}
        self.app = {'spec': {'source': {'targetRevision': c.REVISION,
                    'repoURL': 'https://github.com/RKVIBHANSHU27/gitops-terraform-kubernetes-dr.git',
                    'path':'kubernetes','directory':{'include':'app.yaml'}},
                    'destination': {'server':'https://kubernetes.default.svc','namespace':'thesis-dr'},
                    'syncPolicy': {'automated': {'enabled':True,'selfHeal':True,'prune':False}}},
                    'status': {'sync': {'status':'Synced','revision':c.REVISION}, 'health':{'status':'Healthy'}}}
        self.good = {'metadata': {'uid':'same-service'}, 'spec': {'selector': c.GOOD_SELECTOR}}
        self.bad = {'metadata': {'uid':'same-service'}, 'spec': {'selector': c.FAULT_SELECTOR}}

    # Check that preview mode makes no external calls.
    def test_preview_never_calls_external_commands(self):
        with patch.object(c, 'configure'), patch('sys.argv',['control','--trial-id','gitops-service-selector-fault-1m-01','--approach','gitops']), patch.object(c,'command',side_effect=AssertionError), patch.object(c.subprocess,'run',side_effect=AssertionError):
            self.assertEqual(c.main(),0)

    # Reject an unexpected revision or unsuitable ArgoCD state.
    def test_application_requires_pinned_revision_automation_and_health(self):
        c.validate_application(self.app)
        for area, field, value in [('source','targetRevision','main'),('automated','selfHeal',False),('automated','prune',True)]:
            app=copy.deepcopy(self.app)
            target=app['spec']['source'] if area=='source' else app['spec']['syncPolicy']['automated']
            target[field]=value
            with self.assertRaises(RuntimeError): c.validate_application(app)
        app=copy.deepcopy(self.app);app['status']['sync']['revision']='wrong'
        with self.assertRaises(RuntimeError): c.validate_application(app)

    # Reject stale readiness or status belonging to another trial.
    def test_stale_or_wrong_observer_state_rejected(self):
        self.assertIsNone(c.ready_reason(self.state,self.metadata,self.at))
        for field,value in [('trial_id','baseline-service-selector-fault-1m-01'),('writer_active',False),('published_at_utc',(self.at-timedelta(seconds=60)).isoformat()),('first_failure',{'event':'unhealthy'})]:
            state={**self.state,field:value}
            self.assertIsNotNone(c.ready_reason(state,self.metadata,self.at))

    # GitOps injects one fault and lets ArgoCD repair it.
    def test_one_fault_patch_then_read_only_reconciliation(self):
        with patch.object(c,'gitops_preflight'),patch.object(c,'service',side_effect=[self.good,self.good]),patch.object(c,'application',return_value=self.app),patch.object(c,'remote_json',return_value=self.state),patch.object(c,'now',return_value=self.at),patch.object(c,'kubectl',return_value=json.dumps(self.bad)) as kube:
            c.inject_and_observe()
            self.assertEqual(kube.call_count,1)
            self.assertIn('patch',kube.call_args.args)
            self.assertNotIn('apply',kube.call_args.args)
        self.assertEqual(json.loads((c.CONTROL/'reconciliation-result.json').read_text())['imperative_repair_performed'],False)

    # Check that a late controller cannot inject the fault.
    def test_missed_deadline_prevents_fault(self):
        with patch.object(c,'gitops_preflight'),patch.object(c,'service',return_value=self.good),patch.object(c,'remote_json',return_value=self.state),patch.object(c,'now',return_value=self.at+timedelta(seconds=6)),patch.object(c,'kubectl') as kube:
            with self.assertRaisesRegex(RuntimeError,'deadline'): c.inject_and_observe()
            kube.assert_not_called()

    # Require a ready observer before changing the selector.
    def test_unready_observer_prevents_fault(self):
        with patch.object(c,'gitops_preflight'),patch.object(c,'service',return_value=self.good),patch.object(c,'remote_json',return_value=None),patch.object(c,'kubectl') as kube:
            with self.assertRaisesRegex(RuntimeError,'No fault'): c.inject_and_observe()
            kube.assert_not_called()

    # Do not retry a patch whose outcome is uncertain.
    def test_uncertain_patch_failure_not_retried(self):
        with patch.object(c,'gitops_preflight'),patch.object(c,'service',return_value=self.good),patch.object(c,'remote_json',return_value=self.state),patch.object(c,'now',return_value=self.at),patch.object(c,'kubectl',side_effect=RuntimeError('timeout')) as kube:
            with self.assertRaisesRegex(RuntimeError,'timeout'): c.inject_and_observe()
            self.assertEqual(kube.call_count,1)
            self.assertTrue((c.CONTROL/'fault-requested.json').exists())

    # Keep GitOps observation read-only even when it times out.
    def test_reconciliation_timeout_never_applies_repair(self):
        with patch.object(c,'kubectl') as kube:
            with self.assertRaisesRegex(RuntimeError,'no automatic cleanup'): c.observe_reconciliation('same-service',timeout=0)
            kube.assert_not_called()
        self.assertFalse(json.loads((c.CONTROL/'reconciliation-result.json').read_text())['imperative_repair_performed'])

    # Refuse to act on a replacement Service with a different UID.
    def test_changed_service_identity_is_rejected(self):
        other=copy.deepcopy(self.good);other['metadata']['uid']='replacement'
        with patch.object(c,'service',return_value=other),patch.object(c,'application') as app:
            with self.assertRaisesRegex(RuntimeError,'identity'): c.observe_reconciliation('same-service')
            app.assert_not_called()



    # Baseline repair waits for the observer failure signal.
    def test_baseline_waits_for_relay_and_repairs_once(self):
        signal = {**self.state, 'ready': {'backup_sha256': 'a'*64},
                  'first_failure': {'event': 'unhealthy', 'finished_at_utc': self.at.isoformat()}}
        with patch.object(c,'APPROACH','baseline'), patch.object(c,'baseline_preflight'), \
             patch.object(c,'gitops_preflight',side_effect=AssertionError), \
             patch.object(c,'service',return_value=self.good), \
             patch.object(c,'remote_json',side_effect=[self.state, signal]), \
             patch.object(c,'now',return_value=self.at), \
             patch.object(c,'kubectl',return_value=json.dumps(self.bad)) as kube, \
             patch.object(c,'restore') as restore:
            c.inject_and_observe()
            self.assertEqual(kube.call_count,1)
            restore.assert_called_once_with('same-service', 'observer_first_failed_probe_via_s3')

    # A failure from another trial or backup must not trigger repair.
    def test_repair_signal_rejects_wrong_trial_hash_and_old_failure(self):
        signal = {**self.state, 'first_failure': {'event':'unhealthy','finished_at_utc':self.at.isoformat()}}
        self.assertTrue(c.repair_signal_valid(signal,self.metadata,self.at,self.at))
        for key,value in [('trial_id','another-trial'),('ready',{'backup_sha256':'b'*64}),
                          ('first_failure',{'event':'unhealthy','finished_at_utc':(self.at-timedelta(seconds=10)).isoformat()})]:
            self.assertFalse(c.repair_signal_valid({**signal,key:value},self.metadata,self.at,self.at))

    # Check that a missing failure signal does not trigger fallback repair.
    def test_baseline_missing_signal_does_not_invent_a_repair(self):
        (c.CONTROL/'fault-requested.json').write_text(json.dumps({'at_utc':self.at.isoformat()}))
        with patch.object(c,'restore') as repair:
            with self.assertRaisesRegex(RuntimeError,'No valid observer failure'):c.wait_and_repair('same-service',timeout=0)
            repair.assert_not_called()

    # Reject the wrong dataset or verification from an older trial.
    def test_seed_proof_requires_exact_seed_and_new_trial_timestamp(self):
        proof={'backup_sha256':c.SEED_SHA256, 'backup_records':c.SEED_RECORDS,
               'application_records':c.SEED_RECORDS, 'backup_records_verified':True,
               'additional_records':0, 'checked_at_utc':self.at.isoformat()}
        with patch.object(c,'TRIAL',c.CONTROL):
            (c.TRIAL/'trial.json').write_text(json.dumps({'trial_id':c.TRIAL_ID,'approach':c.APPROACH,
                         'prepared_at_utc':(self.at-timedelta(seconds=1)).isoformat()}))
            for updates, valid in [({},True),({'application_records':1_000_960},False),
                                   ({'backup_sha256':'b'*64},False),
                                   ({'checked_at_utc':(self.at-timedelta(days=1)).isoformat()},False)]:
                (c.TRIAL/'seed-verification.json').write_text(json.dumps({**proof,**updates}))
                if valid:c.check_seed_evidence()
                else:
                    with self.assertRaises(RuntimeError):c.check_seed_evidence()

    # Repeating a trial command must not inject another fault.
    def test_duplicate_execution_cannot_inject_again(self):
        with patch.object(c,'TRIAL',c.CONTROL), patch.object(c,'configure'), \
             patch('sys.argv',['control','--trial-id','gitops-service-selector-fault-1m-01','--approach','gitops','--inject']), \
             patch.object(c,'inject_and_observe') as inject:
            self.assertEqual(c.main(),0)
            self.assertEqual(c.main(),1)
            inject.assert_called_once()

    # Require workload records above the starting seed count
    def test_zero_new_writes_backup_rejected(self):
        with self.assertRaises(ValueError): c.validate_backup({**self.metadata,'backup_records':c.SEED_RECORDS})

    # Limit baseline repair to the saved Service manifest.
    def test_baseline_repair_applies_only_the_saved_service(self):
        with patch.object(c,'service',side_effect=[self.bad,self.good]), patch.object(c,'kubectl',return_value='service configured') as kube:
            c.restore('same-service','observer_first_failed_probe_via_s3')
            kube.assert_called_once_with('apply','-f',str(c.CONTROL/'desired-service.json'))
            self.assertTrue(json.loads((c.CONTROL/'repair-result.json').read_text())['selector_restored'])

    # Detect a selector already restored by another actor.
    def test_baseline_repair_rejects_unexpected_prior_restoration(self):
        with patch.object(c,'service',return_value=self.good), patch.object(c,'kubectl') as kube:
            with self.assertRaisesRegex(RuntimeError,'another actor'):c.restore('same-service','test')
            kube.assert_not_called()


# Check generated files in temporary folders without starting service
class PreparationTest(unittest.TestCase):
    # Load the preparation tool for file-generation tests.
    @classmethod
    def setUpClass(cls):
        import sys
        sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
        import prepare_service_trial
        cls.prep=prepare_service_trial

    # Check that preparation preview leaves the filesystem unchanged.
    def test_preview_has_no_files_or_external_calls(self):
        import sys
        with tempfile.TemporaryDirectory() as d, patch.object(Path,'home',return_value=Path(d)), \
             patch.object(sys,'argv',['prepare','--trial-id','baseline-service-selector-fault-1m-01','--approach','baseline','--role','server']), \
             patch.object(c.subprocess,'run',side_effect=AssertionError):
            self.assertEqual(self.prep.main(),0)
            self.assertEqual(list(Path(d).iterdir()),[])

    # Check both host scripts, their syntax and protection of old folders.
    def test_prepare_both_roles_no_old_ids_and_refuses_existing_folder(self):
        import sys, subprocess, shutil, ast
        for role in ('server','observer'):
            with tempfile.TemporaryDirectory() as d, patch.object(Path,'home',return_value=Path(d)), \
                 patch.object(sys,'argv',['prepare','--trial-id','baseline-service-selector-fault-1m-01','--approach','baseline','--role',role,'--prepare']):
                self.assertEqual(self.prep.main(),0)
                trial=Path(d)/'recovery-evidence/baseline-service-selector-fault-1m-01'
                for path in trial.iterdir():
                    text=path.read_text()
                    self.assertNotIn('@@TRIAL@@',text)
                    self.assertNotIn('rehearsal-01',text)
                    if path.suffix=='.sh' and shutil.which('bash'):
                        # Bytes preserve Linux line endings on Windows.
                        syntax = subprocess.run(['bash', '-n'], input=text.encode('utf-8'), capture_output=True)
                        self.assertEqual(syntax.returncode, 0, f'{path.name}: {syntax.stderr.decode("utf-8", errors="replace")}')
                    if path.suffix=='.py':ast.parse(text)
                with self.assertRaises(FileExistsError):self.prep.main()

    # Reject unsafe trial paths or mismatched approach names.
    def test_trial_identity_rejects_path_traversal_and_wrong_approach(self):
        for trial in ('../baseline-service-selector-fault-1m-01','gitops-service-selector-fault-1m-01','baseline-service-selector-fault-1m-01;echo bad'):
            with self.assertRaises(ValueError):self.prep.control.configure(trial,'baseline')
        self.prep.control.configure('baseline-service-selector-fault-1m-01-attempt02','baseline')


    # Keep older trial names readable without renaming existing evidence.
    def test_previous_trial_names_remain_accepted(self):
        for approach in ('baseline', 'gitops'):
            self.prep.control.configure(f'{approach}-service-1m-01', approach)
            self.assertEqual(self.prep.control.TRIAL_ID, f'{approach}-service-1m-01')

    # Carry the scenario name into paths and S3 keys for either approach.
    def test_descriptive_name_sets_all_trial_paths(self):
        for approach in ('baseline', 'gitops'):
            trial = f'{approach}-service-selector-fault-1m-01'
            self.prep.control.configure(trial, approach)
            self.assertEqual(self.prep.control.TRIAL.name, trial)
            self.assertEqual(self.prep.control.BACKUP_KEY, f'backups/{trial}/backup-metadata.json')
            self.assertEqual(self.prep.control.STATE_KEY, f'backups/observer/{trial}/control-state.json')


if __name__ == '__main__': unittest.main()
