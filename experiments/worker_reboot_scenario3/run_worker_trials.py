#!/usr/bin/env python3
"""Sequential baseline worker-reboot trials. Preview by default; never retry faults.

Run one process on server, observer and Windows laptop. The laptop releases
each trial only after a screenshot pause, and the next only after archiving.
This coordinator reuses the repository's reset, backup, writer, observer,
comparison, configuration verifier, monitoring exporter and scheduled-step code.
"""
import argparse
import ast
import csv
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timedelta, timezone
from urllib.request import urlopen
import uuid

REPO = Path(__file__).resolve().parents[2]
BUCKET = 'thesis-dr-backups-853377042744-eu-west-1'
REGION = 'eu-west-1'
REVISION = '855a3412883f48306c9cdc10e1be07bf7ced99fa'
SEED = 'cd395385b7a27a14c48fdffbf42669e7426973f0ab0bb2ad69e6c0eb8de0b617'
SOURCE_FILES = (
    'experiments/worker_reboot_scenario3/run_worker_trials.py',
    'scripts/reset-service-dataset.sh', 'scripts/backup-data.sh',
    'scripts/restore-data.sh', 'experiments/measure_recovery.py',
    'experiments/write_load.py', 'experiments/compare.py',
    'experiments/verify_configuration.py', 'experiments/verify_backup.py',
    'experiments/record_io.py', 'experiments/run_scheduled_step.py',
    'experiments/export_monitoring.py',
    'experiments/deployment_deletion_scenario2/prepare_deployment_trial.py',
    'experiments/deployment_deletion_scenario2/automate_deployment_trial.py',
    'experiments/deployment_deletion_scenario2/deployment_trial_control.py')


def now():
    return datetime.now(timezone.utc)


def utc(value):
    value = datetime.fromisoformat(value.replace('Z', '+00:00'))
    if value.tzinfo is None:
        raise ValueError('Timestamp has no timezone')
    return value.astimezone(timezone.utc)


def read(path):
    return json.loads(Path(path).read_text(encoding='utf-8-sig'))


def save(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('x', encoding='utf-8', newline='\n') as f:
        json.dump(value, f, indent=2)
        f.write('\n')
        f.flush()
        os.fsync(f.fileno())


def digest(path):
    with Path(path).open('rb') as f:
        return hashlib.file_digest(f, 'sha256').hexdigest()


def run(args, timeout=120, env=None):
    r = subprocess.run([str(a) for a in args], cwd=REPO, capture_output=True,
                       text=True, timeout=timeout, env=env)
    if r.returncode:
        raise RuntimeError(f'Command failed: {args[0]}: {r.stderr[-3000:]} {r.stdout[-1000:]}')
    return r.stdout.strip()


def protocol():
    return {
        'scenario': 'worker-reboot', 'approach': 'baseline', 'formal_runs': 10,
        'k3s_version': 'v1.36.5+k3s1',
        'seed_records': 1_000_000, 'seed_sha256': SEED, 'application_revision': REVISION,
        'backup_delay_seconds': 60, 'fault_after_snapshot_seconds': 300,
        'max_fault_lateness_seconds': 5, 'observer_interval_seconds': 0.5,
        'observer_timeout_seconds': 5, 'healthy_probes_required': 3,
        'observer_max_seconds': 900, 'writer_interval_seconds': 1,
        'writer_max_seconds': 1200,
        'rto': 'First failed probe completion to full backup-record verification; monotonic observer clock.',
        'write_loss_cutoff': 'Scheduled EC2 reboot command start, using synchronized UTC clocks.',
        'rpo': 'Report acknowledged-write loss and unacknowledged attempts separately; do not infer RPO=0 seconds.',
        'recovery': 'Observe native Kubernetes recovery. No manual repair or backup restore during the outage.',
        'screenshots': 'Before writes and after final results; never pause a running fault schedule.',
        'failures': 'Stop batch and preserve partial trial; never overwrite, silently retry or replace a result.',
        'source_hash_definition': 'SHA-256 of UTF-8 source with BOM removed and LF newlines; permits Windows checkout line endings.',
        'sources_sha256': {p: hashlib.sha256((REPO / p).read_text(encoding='utf-8-sig').encode()).hexdigest()
                           for p in SOURCE_FILES}}


def protocol_hash(p):
    return hashlib.sha256(json.dumps(p, sort_keys=True).encode()).hexdigest()


def trial_name(number):
    if not 1 <= number <= 10:
        raise ValueError('Formal run number must be 1 through 10')
    return f'baseline-worker-reboot-1m-{number:02d}'


def small_file(path):
    return (path.stat().st_size <= 5 * 1024**2 and
            not re.search(r'\.(sqlite3?|db)(-wal|-shm|-journal)?$|recovered-records|\.(zip|tar|tgz|gz)$',
                          path.name, re.I))


def check_seed(p):
    if not (p.get('backup_sha256') == SEED and p.get('backup_records') == 1_000_000
            and p.get('application_records') == 1_000_000
            and p.get('additional_records') == 0 and p.get('backup_records_verified') is True):
        raise RuntimeError('Seed proof does not establish the exact common starting dataset')


def backup_deadline(p, trial):
    if (p.get('backup_uri') != f's3://{BUCKET}/backups/{trial}/records-backup.sqlite3'
            or not re.fullmatch('[0-9a-f]{64}', p.get('backup_sha256', ''))
            or not p.get('s3_version_id') or p.get('backup_records', 0) <= 1_000_000
            or p.get('sqlite_integrity_verified') is not True
            or p.get('s3_download_verified') is not True):
        raise RuntimeError('Wrong or unverified trial backup')
    return utc(p['snapshot_finished_at_utc']) + timedelta(seconds=300)


def readiness(state, backup, trial, current, expected_url=None):
    if not state or state.get('trial_id') != trial:
        raise RuntimeError('Wrong or missing observer state')
    for name in ('published_at_utc', 'latest_ack_at'):
        age = (current - utc(state[name])).total_seconds()
        if not -2 <= age <= 20:
            raise RuntimeError(f'Stale/future observer {name}')
    probe = state.get('last_probe') or {}
    if expected_url and ((state.get('ready') or {}).get('url') != expected_url
                         or probe.get('url') != expected_url):
        raise RuntimeError('Observer is not probing the identified worker endpoint')
    if (not state.get('observer_active') or not state.get('writer_active')
            or state.get('first_failure') or state.get('timing')
            or (state.get('ready') or {}).get('backup_sha256') != backup['backup_sha256']
            or (state.get('ready') or {}).get('backup_records') != backup['backup_records']
            or probe.get('event') != 'healthy'
            or not -2 <= (current - utc(probe['finished_at_utc'])).total_seconds() <= 20):
        raise RuntimeError('Observer is not ready for this fault')


def require_baseline(app, controllers):
    source = app['spec']['source']
    policy = app['spec'].get('syncPolicy', {}).get('automated', {})
    if (source.get('targetRevision') != REVISION
            or source.get('repoURL') != 'https://github.com/RKVIBHANSHU27/gitops-terraform-kubernetes-dr.git'
            or source.get('path') != 'kubernetes'
            or source.get('directory', {}).get('include') != 'app.yaml'
            or policy.get('enabled') is not False or policy.get('selfHeal') is not False
            or policy.get('prune') is not False or app.get('operation')):
        raise RuntimeError('Baseline Application source/policy/operation is incorrect')
    items = controllers['items']
    if not any(x['kind'] == 'StatefulSet' and x['metadata']['name'] == 'argocd-application-controller'
               for x in items):
        raise RuntimeError('Expected ArgoCD controller object is absent')
    if any(x['kind'] == 'Pod' or x.get('spec', {}).get('replicas', 1) != 0 for x in items):
        raise RuntimeError('ArgoCD is not fully stopped')


def same_pvc(before, after):
    def get(items):
        return next(x['metadata']['uid'] for x in items['items']
                    if x['kind'] == 'PersistentVolumeClaim'
                    and x['metadata']['name'] == 'dr-test-data-restored')
    if get(before) != get(after):
        raise RuntimeError('Application PVC was replaced during reboot recovery')


def build_templates(directory, trial, side):
    names = ({'WAIT_AND_BACKUP_SH': 'wait-and-backup.sh'} if side == 'server' else
             {'WAIT_AND_MEASURE_SH': 'wait-and-measure.sh', 'WRITER_SH': 'start-writer.sh',
              'RELAY_STATUS_PY': 'relay-status.py'})
    source = REPO / 'experiments/deployment_deletion_scenario2/prepare_deployment_trial.py'
    found = {}
    for node in ast.parse(source.read_text()).body:
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name) and target.id in names:
                    found[target.id] = ast.literal_eval(node.value)
    if set(found) != set(names):
        raise RuntimeError('Existing workflow templates are missing')
    for name, filename in names.items():
        text = found[name].replace('@@TRIAL@@', trial)
        with (directory / filename).open('x', encoding='utf-8', newline='\n') as f:
            f.write(text)
        if filename.endswith('.sh'):
            run(['bash', '-n', directory / filename])
        else:
            ast.parse(text)


class Trial:
    def __init__(self, args, number, not_before=None):
        self.args, self.number, self.trial = args, number, trial_name(number)
        self.protocol = protocol()
        self.phash = protocol_hash(self.protocol)
        self.token = None
        self.prepared_at = now()
        self.not_before = not_before or self.prepared_at
        self.completed = False
        if args.role == 'laptop':
            disk_parent = Path(args.archive_root)
            while not disk_parent.exists() and disk_parent != disk_parent.parent:
                disk_parent = disk_parent.parent
            if shutil.disk_usage(disk_parent).free < 2 * 1024**3:
                raise RuntimeError('Less than 2 GiB free on the laptop archive drive')
            self.small = REPO / f'evidence/worker-reboot-scenario3/baseline/formal-{number:02d}'
            self.large = Path(args.archive_root) / f'baseline/formal-{number:02d}'
            if self.large.exists() or self.small.exists():
                raise RuntimeError('Formal evidence destination exists; preserve it, never reuse this ID')
            self.large.mkdir(parents=True)
            self.dir = self.small / 'laptop'
        else:
            if os.name == 'nt' or Path.home() != Path('/home/ubuntu'):
                raise RuntimeError('Server/observer roles must run as ubuntu on their respective EC2 hosts')
            if shutil.disk_usage(Path.home()).free < 2 * 1024**3:
                raise RuntimeError('Less than 2 GiB disk free; preserve files and inspect storage')
            self.dir = Path.home() / 'recovery-evidence' / self.trial
        self.dir.mkdir(parents=True, exist_ok=False)
        (self.dir / 'coord-cache').mkdir()
        self.write('trial.json', {'trial_id': self.trial, 'role': args.role,
                   'approach': 'baseline', 'seed_records': 1_000_000, 'seed_sha256': SEED,
                   'application_revision': REVISION, 'protocol_sha256': self.phash,
                   'prepared_at_utc': now().isoformat(), 'code_revision': run(['git', 'rev-parse', 'HEAD'])})
        self.write('protocol.json', self.protocol)

    def write(self, filename, value):
        save(self.dir / filename, value)

    def aws(self, *args, timeout=120):
        command = ['aws', *args, '--region', REGION, '--no-cli-pager',
                   '--cli-connect-timeout', '5', '--cli-read-timeout', '30']
        if self.args.role == 'laptop':
            command += ['--profile', self.args.profile]
        return run(command, timeout=timeout)

    def get(self, key, label):
        path = self.dir / 'coord-cache' / (label + '.json')
        command = ['aws', 's3api', 'get-object', '--bucket', BUCKET, '--key', key,
                   '--region', REGION, '--no-cli-pager', '--cli-connect-timeout', '5',
                   '--cli-read-timeout', '10', str(path)]
        if self.args.role == 'laptop':
            command += ['--profile', self.args.profile]
        r = subprocess.run(command, cwd=REPO, capture_output=True, text=True, timeout=25)
        if r.returncode:
            if 'NoSuchKey' in r.stderr or '404' in r.stderr:
                return None
            raise RuntimeError(r.stderr.strip())
        return read(path)

    def key(self, phase):
        return f'backups/observer/{self.trial}/worker-automation/{phase}.json'

    def put(self, phase, **payload):
        body = {'trial_id': self.trial, 'phase': phase, 'run_token': self.token,
                'protocol_sha256': self.phash, 'at_utc': now().isoformat(), **payload}
        name = f'coord-{phase}.json'
        self.write(name, body)
        self.aws('s3api', 'put-object', '--bucket', BUCKET, '--key', self.key(phase),
                 '--body', str(self.dir / name), '--if-none-match', '*')
        return body

    def validate_marker(self, marker, phase):
        if (marker.get('trial_id') != self.trial or marker.get('phase') != phase
                or marker.get('protocol_sha256') != self.phash
                or not marker.get('run_token')
                or (self.token and marker['run_token'] != self.token)):
            raise RuntimeError('Coordination marker/code/protocol does not match this trial')
        if not -2 <= (now() - utc(marker['at_utc'])).total_seconds() <= 7200:
            raise RuntimeError('Stale/future coordination marker')

    def failures(self):
        for role in ('server', 'observer', 'laptop'):
            marker = self.get(self.key(role + '-failed'), 'failure-' + role)
            if marker:
                self.validate_marker(marker, role + '-failed')
                raise RuntimeError(f"{role} stopped: {marker.get('error')}")

    def wait(self, phase, timeout=1800):
        deadline, checked = time.monotonic() + timeout, 0
        while time.monotonic() < deadline:
            marker = self.get(self.key(phase), phase)
            if marker:
                self.validate_marker(marker, phase)
                return marker
            if time.monotonic() - checked >= 10:
                self.failures()
                checked = time.monotonic()
            time.sleep(2)
        raise RuntimeError('Timed out waiting for ' + phase)

    def start(self):
        if self.args.role == 'laptop':
            self.token = str(uuid.uuid4())
            self.put('laptop-started')
        else:
            marker = self.wait('laptop-started')
            if utc(marker['at_utc']) < self.not_before - timedelta(seconds=2):
                raise RuntimeError('Laptop start predates this local preparation; do not resume old S3 evidence')
            self.token = marker['run_token']
        self.put(self.args.role + '-prepared')

    def unit(self, role, command):
        run(['sudo', '-n', 'systemd-run', '--unit=thesis-' + self.trial + '-' + role,
             '--uid=ubuntu', '--property=Type=exec', *command])

    def active(self, role):
        return subprocess.run(['systemctl', 'is-active', '--quiet',
                               f'thesis-{self.trial}-{role}.service'], capture_output=True).returncode == 0

    def clock(self):
        if run(['timedatectl', 'show', '--property=NTPSynchronized', '--value']) != 'yes':
            raise RuntimeError('EC2 clock is not synchronized')

    def host_preflight(self):
        self.clock()
        processes = run(['ps', '-eo', 'args'])
        if re.search(r'(?:write_load|measure_recovery|run_scheduled_step|service_trial_control|deployment_trial_control)\.py(?:\s|$)', processes):
            raise RuntimeError('An earlier workload/measurement/controller is still running on this host')
        if self.args.role == 'server':
            if not shutil.which('k3s'):
                raise RuntimeError('Server role requires the k3s server host')
            nodes = self.kube('get', 'nodes')['items']
            server = next(n for n in nodes if n['metadata']['name'] == 'k3s-server-1')
            worker = next(n for n in nodes if n['metadata']['name'] == 'k3s-worker-1')
            ip = lambda n: next(a['address'] for a in n['status']['addresses'] if a['type'] == 'InternalIP')
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
                s.connect((ip(worker), 9))
                if s.getsockname()[0] != ip(server):
                    raise RuntimeError('Server role is running on the wrong host')
        else:
            with urlopen('http://127.0.0.1:9090/-/ready', timeout=10) as r:
                if r.status != 200:
                    raise RuntimeError('Observer Prometheus is not ready on this host')

    def kube(self, *args):
        return json.loads(run(['sudo', '-n', 'k3s', 'kubectl', '--request-timeout=15s',
                               *args, '-o', 'json'], timeout=30))

    def baseline(self, label):
        self.clock()
        app = self.kube('-n', 'argocd', 'get', 'application/dr-test-app')
        controllers = self.kube('-n', 'argocd', 'get', 'deployments,statefulsets,pods')
        require_baseline(app, controllers)
        nodes = self.kube('get', 'nodes')
        worker = next(n for n in nodes['items'] if n['metadata']['name'] == 'k3s-worker-1')
        server = next(n for n in nodes['items'] if n['metadata']['name'] == 'k3s-server-1')
        for node in (worker, server):
            if node['status']['nodeInfo']['kubeletVersion'] != self.protocol['k3s_version']:
                raise RuntimeError('Kubernetes version differs from the pilot/frozen protocol')
            if not any(c['type'] == 'Ready' and c['status'] == 'True' for c in node['status']['conditions']):
                raise RuntimeError('Cluster node is not Ready')
        actual = self.kube('-n', 'thesis-dr', 'get', 'deployment/dr-test-app',
                           'service/dr-test-app', 'pvc/dr-test-data-restored')
        pods = self.kube('-n', 'thesis-dr', 'get', 'pods', '-l', 'app=dr-test-app')
        if (len(pods['items']) != 1 or pods['items'][0]['spec'].get('nodeName') != 'k3s-worker-1'
                or not any(c['type'] == 'Ready' and c['status'] == 'True'
                           for c in pods['items'][0]['status'].get('conditions', []))):
            raise RuntimeError('Expected one ready app pod on the experiment worker')
        for name, obj in [('argocd', app), ('controllers', controllers), ('nodes', nodes),
                          ('configuration', actual), ('pods', pods)]:
            self.write(f'{label}/{name}.json', obj)
        if label != 'before':
            same_pvc(read(self.dir / 'before/configuration.json'), actual)
        expected = self.dir / 'dataset-reset/expected.json'
        run([sys.executable, 'experiments/verify_configuration.py', '--expected', expected,
             '--actual', self.dir / f'{label}/configuration.json', '--revision', REVISION,
             '--output', self.dir / f'{label}/configuration-verification.json'])
        def ip(node):
            return next(a['address'] for a in node['status']['addresses'] if a['type'] == 'InternalIP')
        return {'server_ip': ip(server), 'worker_ip': ip(worker),
                'worker_boot_id': worker['status']['nodeInfo']['bootID'],
                'app_pod_uid': pods['items'][0]['metadata']['uid'],
                'container_restarts': {c['name']: c['restartCount']
                                       for c in pods['items'][0]['status']['containerStatuses']}}

    def journal(self, roles):
        command = ['sudo', '-n', 'journalctl', '--no-pager', '-o', 'short-iso-precise']
        for role in roles:
            command += ['-u', f'thesis-{self.trial}-{role}']
        text = run(command)
        if not text:
            raise RuntimeError('Empty trial service log')
        with (self.dir / 'services.log').open('x', encoding='utf-8') as f:
            f.write(text + '\n')

    def archive(self, side):
        entries = []
        # Root backup/reset files can be root-owned. Hash/upload through sudo on server.
        for p in sorted(self.dir.rglob('*')):
            if p.is_symlink():
                raise RuntimeError('Unexpected symbolic link in trial evidence')
            if p.is_file() and 'coord-cache' not in p.relative_to(self.dir).parts:
                entries.append({'file': p.relative_to(self.dir).as_posix(),
                                'bytes': p.stat().st_size, 'sha256': digest(p)})
        self.write('archive-manifest.json', {'trial_id': self.trial, 'role': side, 'files': entries})
        prefix = (f'backups/{self.trial}/server/' if side == 'server'
                  else f'backups/observer/{self.trial}/archive/')
        count = self.aws('s3api', 'list-objects-v2', '--bucket', BUCKET,
                         '--prefix', prefix, '--max-keys', '1', '--query', 'KeyCount', '--output', 'text')
        if count != '0':
            raise RuntimeError('Archive prefix already contains evidence; do not overwrite')
        self.aws('s3', 'cp', str(self.dir) + '/', f's3://{BUCKET}/{prefix}',
                 '--recursive', '--exclude', 'coord-cache/*', '--only-show-errors', timeout=1800)
        self.put(side + '-archived', prefix=prefix,
                 manifest_sha256=digest(self.dir / 'archive-manifest.json'))

    def server(self):
        print('Checking server host, clock and inactive trial processes.', flush=True)
        self.host_preflight()
        self.start()
        self.wait('observer-prepared')
        self.clock()
        # Guard the mode before the reset; the existing reset repeats the checks.
        require_baseline(self.kube('-n', 'argocd', 'get', 'application/dr-test-app'),
                         self.kube('-n', 'argocd', 'get', 'deployments,statefulsets,pods'))
        for role in ('writer', 'observer', 'backup', 'control'):
            if self.active(role):
                raise RuntimeError('A unit with this trial ID is already running')
        print('Resetting to the common seed; current data is backed up first.', flush=True)
        run(['bash', 'scripts/reset-service-dataset.sh', self.trial, '--execute'], timeout=1800)
        # Backup tool deliberately creates root-only directories. Make this trial's
        # finished evidence readable by ubuntu for manifests and upload; not app data.
        run(['sudo', '-n', 'chown', '-R', 'ubuntu:ubuntu', self.dir])
        check_seed(read(self.dir / 'seed-verification.json'))
        self.write('before/status.json', {'count': 1_000_000, 'latest_id': 1_000_000,
                   'source': 'Full seed verification, repeated by observer before writes.'})
        before = self.baseline('before')
        build_templates(self.dir, self.trial, 'server')
        self.aws('s3api', 'put-object', '--bucket', BUCKET,
                 '--key', f'backups/{self.trial}/seed-verification.json',
                 '--body', self.dir / 'seed-verification.json', '--if-none-match', '*')
        self.put('seed-ready', **before)
        print('PASS: full 1,000,000-record seed verified; waiting for laptop screenshot release.', flush=True)
        self.wait('start-workload')
        self.unit('backup', ['/bin/bash', str(self.dir / 'wait-and-backup.sh')])
        if not self.active('backup'):
            raise RuntimeError('Backup waiting service did not start')
        self.put('server-armed')
        arm = self.wait('fault-arm')
        due = utc(arm['due_at_utc'])
        while (due - now()).total_seconds() > 20:
            self.failures()
            time.sleep(min(5, max(0.1, (due - now()).total_seconds() - 20)))
        fresh = self.baseline('pre-fault')
        if fresh['worker_boot_id'] != before['worker_boot_id']:
            raise RuntimeError('Worker rebooted before the controlled fault')
        if (fresh['app_pod_uid'] != before['app_pod_uid']
                or fresh['container_restarts'] != before['container_restarts']):
            raise RuntimeError('Application restarted/replaced before the controlled fault')
        result = read(self.dir / 'backup-command/result.json')
        if result['outcome'] != 'command_succeeded':
            raise RuntimeError('Scheduled backup failed')
        self.put('server-fault-ready', **fresh)
        fault = self.wait('fault-completed', timeout=120)
        self.write('fault-result.json', fault['result'])
        self.wait('measurement-finished', timeout=1200)
        after = self.baseline('after')
        if after['worker_boot_id'] == before['worker_boot_id']:
            raise RuntimeError('Worker boot ID did not change')
        self.write('boot-id-verification.json', {'before': before['worker_boot_id'],
                   'after': after['worker_boot_id'], 'changed': True})
        run(['sudo', '-n', 'chown', '-R', 'ubuntu:ubuntu', self.dir])
        self.journal(('backup',))
        self.archive('server')
        self.wait('trial-complete', timeout=3600)
        self.completed = True

    def observer(self):
        print('Checking observer host and waiting for server seed proof.', flush=True)
        self.host_preflight()
        self.start()
        seed_ready = self.wait('seed-ready')
        proof = self.get(f'backups/{self.trial}/seed-verification.json', 'seed')
        check_seed(proof or {})
        self.write('seed-verification.json', proof)
        self.clock()
        # Reuse existing pre-write health/status and monitoring checks unchanged.
        sys.path.insert(0, str(REPO / 'experiments/deployment_deletion_scenario2'))
        import automate_deployment_trial as shared
        shared.live_observer_checks()
        self.write('before-status.json', {'count': 1_000_000, 'latest_id': 1_000_000})
        build_templates(self.dir, self.trial, 'observer')
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect((seed_ready['server_ip'], 9))
            observer_ip = s.getsockname()[0]
        self.put('observer-ready', observer_ip=observer_ip)
        self.wait('start-workload')
        self.wait('server-armed')
        self.unit('observer', ['/bin/bash', str(self.dir / 'wait-and-measure.sh')])
        self.unit('relay', [sys.executable, '-u', str(self.dir / 'relay-status.py')])
        if not self.active('observer') or not self.active('relay'):
            raise RuntimeError('Observer/relay did not start')
        run(['bash', self.dir / 'start-writer.sh'])
        print('Writer started; waiting for the controlled outage and full recovery verification.', flush=True)
        deadline = time.monotonic() + 1500
        while not (self.dir / 'measurement/timing.json').exists():
            if time.monotonic() > deadline:
                raise RuntimeError('Observer did not finish')
            self.failures()
            time.sleep(2)
        timing = read(self.dir / 'measurement/timing.json')
        if timing['outcome'] != 'recovered':
            raise RuntimeError('Recovery outcome is ' + timing['outcome'] + '; retain trial, review before continuing')
        if not read(self.dir / 'measurement/verification.json')['backup_records_verified']:
            raise RuntimeError('Backup records did not verify')
        # Relay stops the writer after measurement. Never make the final write while it runs.
        for _ in range(45):
            if not self.active('writer') and not self.active('relay'):
                break
            time.sleep(1)
        else:
            raise RuntimeError('Writer/relay has not stopped')
        attempts = [json.loads(line) for line in
                    (self.dir / 'acknowledgements.csv.attempts.jsonl').read_text().splitlines()]
        if not attempts or attempts[-1].get('event') != 'run_end':
            raise RuntimeError('Writer run_end evidence missing')
        fault = self.wait('fault-completed', timeout=60)['result']
        self.write('fault-result.json', fault)
        run([sys.executable, 'experiments/compare.py', '--log', self.dir / 'acknowledgements.csv',
             '--records', self.dir / 'measurement/recovered-records.json',
             '--failure-at', fault['command_started_at_utc'], '--output', self.dir / 'loss.json'], timeout=300)
        loss = read(self.dir / 'loss.json')
        if loss['outcome'] not in ('no_observed_loss', 'trailing_records_lost',
                                   'non_contiguous_loss', 'no_logged_records_recovered', 'integrity_issue'):
            raise RuntimeError('Acknowledgement comparison was inconclusive')
        run([sys.executable, 'experiments/write_load.py', '--url-file',
             Path.home() / 'recovery-control/app-url.txt', '--log', self.dir / 'post-recovery-write.csv',
             '--count', '1', '--interval', '1', '--timeout', '5'])
        with (self.dir / 'post-recovery-write.csv').open(newline='') as f:
            writes = list(csv.DictReader(f))
        url = (Path.home() / 'recovery-control/app-url.txt').read_text().strip()
        with urlopen(url + '/latest', timeout=10) as response:
            body = json.load(response)
        self.write('post-recovery-read.json', body)
        if len(writes) != 1 or not all(str(body['record'][k]) == writes[0][k]
                                      for k in ('client_ref', 'id', 'stored_at', 'value')):
            raise RuntimeError('Post-recovery write/read did not match')
        worker_ip = seed_ready['worker_ip']
        with urlopen(f'http://{worker_ip}:9100/metrics', timeout=10) as response:
            lines = response.read().decode().splitlines()
        metric = next(line for line in lines if line.startswith('node_boot_time_seconds '))
        self.write('worker-boot-evidence.json', {'raw_metric': metric,
                   'boot_time_utc': datetime.fromtimestamp(float(metric.split()[1]), timezone.utc).isoformat(),
                   'captured_at_utc': now().isoformat(), 'source_url': f'http://{worker_ip}:9100/metrics'})
        start = utc(read(self.dir / 'writer-start.json')['at']) - timedelta(seconds=60)
        finish = max(utc(timing['recovery_verified_at_utc']), now()) + timedelta(seconds=60)
        self.put('measurement-finished', timing=timing, loss=loss, writer_totals=attempts[-1],
                 monitoring_start=start.isoformat(), monitoring_end=finish.isoformat())
        while now() < finish:
            time.sleep(min(5, (finish - now()).total_seconds()))
        run([sys.executable, 'experiments/export_monitoring.py', 'prometheus', '--start', start.isoformat(),
             '--end', finish.isoformat(), '--step', '10', '--output-dir', self.dir / 'monitoring/prometheus'], timeout=600)
        self.journal(('observer', 'relay', 'writer'))
        self.archive('observer')
        self.wait('trial-complete', timeout=3600)
        self.completed = True

    def instances(self, seed, observer):
        result = {}
        for role, ip in [('server', seed['server_ip']), ('worker', seed['worker_ip']),
                         ('observer', observer['observer_ip'])]:
            data = json.loads(self.aws('ec2', 'describe-instances', '--filters',
                             f'Name=private-ip-address,Values={ip}', 'Name=instance-state-name,Values=running',
                             '--output', 'json'))
            matches = [i for r in data['Reservations'] for i in r['Instances']]
            if len(matches) != 1 or not re.fullmatch('i-[0-9a-f]+', matches[0]['InstanceId']):
                raise RuntimeError('Cannot uniquely resolve running EC2 instance for ' + role)
            result[role] = matches[0]['InstanceId']
        if len(set(result.values())) != 3:
            raise RuntimeError('Server/observer/worker must be different instances')
        self.write('instance-mapping.json', result)
        return result

    def local_clock(self):
        if os.name != 'nt':
            raise RuntimeError('Laptop execution is intended for Windows PowerShell')
        text = run(['w32tm', '/query', '/status'], timeout=30)
        with (self.dir / 'windows-time-status.txt').open('x', encoding='utf-8') as f:
            f.write(text + '\n')
        leap = re.search(r'(?m)^Leap Indicator:\s*(\d+)', text)
        if (not leap or leap.group(1) != '0' or 'Local CMOS Clock' in text
                or 'Free-running System Clock' in text):
            raise RuntimeError('Windows is reporting an unsynchronized clock')

    def laptop(self):
        self.local_clock()
        self.start()
        seed = self.wait('seed-ready')
        observer = self.wait('observer-ready')
        mapping = self.instances(seed, observer)
        print(f'\nSCREENSHOT 1 — {self.trial}: 1,000,000 verified seed records; '
              'ArgoCD disabled/controllers stopped; nodes/app ready.', flush=True)
        print(json.dumps({'trial': self.trial, 'protocol_sha256': self.phash,
                          'seed_records': 1_000_000, 'seed_sha256': SEED,
                          'application_revision': REVISION,
                          'argocd': 'automation disabled; controllers zero; verified by server',
                          'cluster_and_application': 'ready; checked by server',
                          'independent_observer': 'exact seed count and monitoring checked',
                          'instances': mapping}, indent=2), flush=True)
        input('Save screenshot in your Word evidence document. Press Enter to START WRITES: ')
        self.put('start-workload')
        deadline = time.monotonic() + 600
        backup = None
        while time.monotonic() < deadline:
            backup = self.get(f'backups/{self.trial}/backup-metadata.json', 'backup-metadata')
            state = self.get(f'backups/observer/{self.trial}/control-state.json', 'observer-state')
            if backup and state and state.get('ready'):
                readiness(state, backup, self.trial, now(), f"http://{seed['worker_ip']}:30080")
                break
            self.failures()
            time.sleep(2)
        else:
            raise RuntimeError('Backup/observer did not become ready')
        due = backup_deadline(backup, self.trial)
        if (due - now()).total_seconds() < 30:
            raise RuntimeError('Too little time remains for a guarded fault; stop without rebooting')
        self.write('backup-metadata.json', backup)
        self.write('observer-ready.json', state)
        self.put('fault-arm', due_at_utc=due.isoformat(), backup_sha256=backup['backup_sha256'])
        print(f'PRE-FAULT SCREENSHOT CUE: backup verified, healthy probes; reboot due {due.isoformat()}. '
              'Do not pause or stop the scheduler.', flush=True)
        print(json.dumps(state, indent=2), flush=True)
        fence = self.wait('server-fault-ready', timeout=max(1, (due - now()).total_seconds()))
        origin, clock = now(), time.monotonic()
        while (due - now()).total_seconds() > 3:
            drift = (now() - origin).total_seconds() - (time.monotonic() - clock)
            if abs(drift) > 1:
                raise RuntimeError('Laptop clock changed while awaiting fault')
            time.sleep(min(0.2, max(0.01, (due - now()).total_seconds() - 3)))
        if not -2 <= (now() - utc(fence['at_utc'])).total_seconds() <= 30:
            raise RuntimeError('Server pre-fault readiness is stale')
        state = self.get(f'backups/observer/{self.trial}/control-state.json', 'fault-ready')
        readiness(state, backup, self.trial, now(), f"http://{seed['worker_ip']}:30080")
        self.write('pre-fault-readiness.json', state)
        env = dict(os.environ, AWS_MAX_ATTEMPTS='1')
        # Existing scheduler records exact command start. Never retry an uncertain request.
        args = [sys.executable, 'experiments/run_scheduled_step.py', '--at', due.isoformat(),
                '--max-lateness', '5', '--output-dir', self.dir / 'fault', '--execute', '--',
                'aws', 'ec2', 'reboot-instances', '--instance-ids', mapping['worker'],
                '--profile', self.args.profile, '--region', REGION, '--no-cli-pager',
                '--cli-connect-timeout', '5', '--cli-read-timeout', '20']
        run(args, timeout=90, env=env)
        result = read(self.dir / 'fault/result.json')
        if result['outcome'] != 'command_succeeded' or not 0 <= result['lateness_seconds'] <= 5:
            raise RuntimeError('Fault request failed or was late; preserve outcome and do not repeat')
        self.put('fault-completed', result=result)
        print('SCREENSHOT 2 — reboot request result:\n' + json.dumps(result, indent=2), flush=True)
        measured = self.wait('measurement-finished', timeout=1200)
        archives = {side: self.wait(side + '-archived', timeout=1800) for side in ('server', 'observer')}
        self.write('archive-completion-markers.json', archives)
        start, finish = measured['monitoring_start'], measured['monitoring_end']
        args = [sys.executable, 'experiments/export_monitoring.py', 'cloudwatch', '--start', start,
                '--end', finish, '--profile', self.args.profile, '--region', REGION,
                '--output-dir', self.dir / 'monitoring/cloudwatch']
        for role, instance in mapping.items():
            args += ['--instance', f'{role}={instance}']
        run(args, timeout=300)
        self.finish_local(measured, archives)
        self.put('trial-complete')
        shutil.copy2(self.dir / 'coord-trial-complete.json', self.large / 'laptop/coord-trial-complete.json')
        shutil.rmtree(self.dir / 'coord-cache')
        self.completed = True
        summary = read(self.small / 'analysis/summary.json')
        screen = {key: value for key, value in summary.items() if key != 'timing_breakdown'}
        screen['full_archive'] = str(self.large)
        print(f'\nSCREENSHOT 3 — formal-{self.number:02d}: verified result and archive\n' +
              json.dumps(screen, indent=2), flush=True)
        if self.number < self.args.last:
            input('Save results screenshot and review the trial. Press Enter to proceed to the next trial: ')
        else:
            input('Save the final results screenshot. Press Enter to finish: ')

    def finish_local(self, measured, archives):
        for side, prefix in [('server', f'backups/{self.trial}/server/'),
                             ('observer', f'backups/observer/{self.trial}/archive/')]:
            target = self.large / side
            target.mkdir()
            self.aws('s3', 'cp', f's3://{BUCKET}/{prefix}', str(target) + '/',
                     '--recursive', '--only-show-errors', timeout=1800)
            manifest = read(target / 'archive-manifest.json')
            if digest(target / 'archive-manifest.json') != archives[side]['manifest_sha256']:
                raise RuntimeError('Archive manifest SHA-256 differs from the host completion marker')
            expected_role = side
            if manifest.get('trial_id') != self.trial or manifest.get('role') != expected_role:
                raise RuntimeError('Archive manifest belongs to another trial/role')
            for entry in manifest['files']:
                relative = Path(entry['file'])
                if relative.is_absolute() or '..' in relative.parts or ':' in entry['file'] or '\\' in entry['file']:
                    raise RuntimeError('Unsafe archive path')
                path = target / relative
                if (not path.is_file() or path.is_symlink()
                        or path.stat().st_size != entry['bytes'] or digest(path) != entry['sha256']):
                    raise RuntimeError('Downloaded archive mismatch: ' + str(relative))
            for path in target.rglob('*'):
                if path.is_file() and small_file(path):
                    dest = self.small / side / path.relative_to(target)
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    if dest.exists():
                        raise RuntimeError('Small evidence destination already exists')
                    shutil.copy2(path, dest)
        # Keep local command evidence in both locations, including readiness and CloudWatch.
        shutil.copytree(self.dir, self.large / 'laptop', ignore=shutil.ignore_patterns('coord-cache'))
        summary = summarize(self.small, self.trial, measured)
        for root in (self.small, self.large):
            save(root / 'analysis/summary.json', summary)
            save(root / 'analysis/timing-breakdown.json', summary['timing_breakdown'])


def summarize(root, trial, measured):
    timing = read(root / 'observer/measurement/timing.json')
    loss = read(root / 'observer/loss.json')
    boot = read(root / 'observer/worker-boot-evidence.json')['boot_time_utc']
    nodes = read(root / 'server/after/nodes.json')['items']
    worker = next(n for n in nodes if n['metadata']['name'] == 'k3s-worker-1')
    ready = next(c['lastTransitionTime'] for c in worker['status']['conditions']
                 if c['type'] == 'Ready' and c['status'] == 'True')
    pod = read(root / 'server/after/pods.json')['items'][0]
    started = next(c['state']['running']['startedAt'] for c in pod['status']['containerStatuses'] if c['name'] == 'app')
    first = None
    with (root / 'observer/measurement/probes.jsonl').open() as f:
        for line in f:
            row = json.loads(line)
            if row.get('event') == 'healthy' and utc(row['finished_at_utc']) > utc(timing['failure_detected_at_utc']):
                first = row['finished_at_utc']
                break
    if not first:
        raise RuntimeError('Missing recovered healthy probe')
    fault = read(root / 'laptop/fault/result.json')
    milestones = {'reboot_request': fault['command_started_at_utc'],
                  'last_healthy_probe': timing['last_healthy_probe_finished_at_utc'],
                  'first_failed_probe': timing['failure_detected_at_utc'], 'worker_new_boot': boot,
                  'kubernetes_node_ready': ready, 'app_container_started': started,
                  'first_healthy_http': first, 'backup_records_verified': timing['recovery_verified_at_utc']}
    for name in ('worker_new_boot', 'kubernetes_node_ready', 'app_container_started'):
        if not utc(milestones['reboot_request']) <= utc(milestones[name]) <= utc(milestones['backup_records_verified']):
            raise RuntimeError('Boot/recovery milestone lies outside the controlled recovery window')
    def gap(a, b):
        return round((utc(b) - utc(a)).total_seconds(), 6)
    breakdown = {'trial_id': trial, 'milestones_utc': milestones,
                 'observed_intervals_seconds': {
                     'first_failed_probe_to_worker_boot_approx': gap(milestones['first_failed_probe'], boot),
                     'worker_boot_to_first_healthy_http_approx': gap(boot, first),
                     'first_healthy_http_to_record_verification': gap(first, milestones['backup_records_verified']),
                     'official_recovery_measure': timing['observed_recovery_seconds']},
                 'limitations': ['UTC intervals across hosts and one-second OS boot timestamps are approximate.',
                                 'Official recovery uses the observer monotonic clock and includes full data verification.',
                                 'The EC2 request timestamp is not exact outage onset.']}
    return {'trial_id': trial, 'classification': 'formal', 'approach': 'baseline',
            'starting_seed_records': 1_000_000, 'observed_recovery_seconds': timing['observed_recovery_seconds'],
            'acknowledged_before_fault_request': loss['acknowledged_before_failure'],
            'verified_pre_fault_records': loss['verified_pre_failure_records'],
            'missing_acknowledged': loss['missing_records'], 'loss_outcome': loss['outcome'],
            'unacknowledged_attempts': measured['writer_totals']['unacknowledged'],
            'configuration_matches': read(root / 'server/after/configuration-verification.json')['configuration_matches'],
            'post_recovery_write_read': 'passed', 'boot_id_changed': True,
            'prometheus': read(root / 'observer/monitoring/prometheus/metadata.json')['outcome'],
            'cloudwatch': read(root / 'laptop/monitoring/cloudwatch/metadata.json')['outcome'],
            'small_evidence': str(root), 'timing_breakdown': breakdown}


def await_laptop(number, phash, not_before):
    """Wait without reserving the next formal ID while the user reviews screenshots."""
    trial = trial_name(number)
    prefix = f'backups/observer/{trial}/worker-automation/'
    print('Waiting for the laptop to release ' + trial + '; no trial folder/reset yet.', flush=True)
    with tempfile.TemporaryDirectory(prefix='thesis-worker-wait-') as temporary:
        target = Path(temporary) / 'marker.json'
        deadline = time.monotonic() + 7200
        while time.monotonic() < deadline:
            for name in ('laptop-started', 'laptop-failed'):
                command = ['aws', 's3api', 'get-object', '--bucket', BUCKET,
                           '--key', prefix + name + '.json', '--region', REGION,
                           '--no-cli-pager', '--cli-connect-timeout', '5',
                           '--cli-read-timeout', '10', str(target)]
                r = subprocess.run(command, capture_output=True, text=True, timeout=25)
                if r.returncode:
                    if 'NoSuchKey' in r.stderr or '404' in r.stderr:
                        continue
                    raise RuntimeError(r.stderr.strip())
                marker = read(target)
                if (marker.get('trial_id') != trial or marker.get('phase') != name
                        or marker.get('protocol_sha256') != phash
                        or utc(marker['at_utc']) < not_before - timedelta(seconds=2)
                        or utc(marker['at_utc']) > now() + timedelta(seconds=2)):
                    raise RuntimeError('Existing/stale/wrong start marker; preserve that trial ID')
                if name == 'laptop-failed':
                    raise RuntimeError('Laptop stopped before starting trial: ' + str(marker.get('error')))
                return marker
            time.sleep(2)
    raise RuntimeError('No laptop start within two hours; no trial folder was reserved')


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--role', choices=('server', 'observer', 'laptop'), required=True)
    parser.add_argument('--first', type=int, default=1)
    parser.add_argument('--last', type=int, default=10)
    parser.add_argument('--profile', default='thesis-dr')
    parser.add_argument('--archive-root', default=r'D:\Thesis\recovery-large-artifacts\worker-reboot-scenario3')
    parser.add_argument('--execute', action='store_true')
    args = parser.parse_args(argv)
    if not 1 <= args.first <= args.last <= 10:
        parser.error('Choose an inclusive range within 1..10')
    if not args.execute:
        print('PREVIEW ONLY. No files, AWS calls, reset, workload or reboot.')
        print(json.dumps({'role': args.role, 'trials': [trial_name(n) for n in range(args.first, args.last + 1)],
                          'evidence': 'evidence/worker-reboot-scenario3/baseline/formal-01 .. formal-10',
                          'protocol': protocol()}, indent=2))
        return 0
    if args.role in ('server', 'observer') and REPO != Path('/home/ubuntu/gitops-terraform-kubernetes-dr'):
        parser.error('Unexpected EC2 repository path')
    if args.role == 'laptop' and not sys.stdin.isatty():
        parser.error('Laptop needs an interactive terminal for screenshot/review pauses')
    ctx = None
    try:
        # Reject an existing formal ID anywhere in the requested range before starting it.
        for number in range(args.first, args.last + 1):
            candidates = ([REPO / f'evidence/worker-reboot-scenario3/baseline/formal-{number:02d}',
                           Path(args.archive_root) / f'baseline/formal-{number:02d}'] if args.role == 'laptop'
                          else [Path.home() / 'recovery-evidence' / trial_name(number)])
            if any(p.exists() for p in candidates):
                raise RuntimeError(f'Existing evidence for {trial_name(number)}; do not reuse or overwrite the ID')
        for number in range(args.first, args.last + 1):
            print(f'\n=== {trial_name(number)} / {args.role} ===', flush=True)
            ctx = None
            not_before = now()
            start_marker = None
            if args.role != 'laptop':
                start_marker = await_laptop(number, protocol_hash(protocol()), not_before)
            ctx = Trial(args, number, not_before=not_before)
            if start_marker:
                ctx.token = start_marker['run_token']
            getattr(ctx, args.role)()
        print('Requested trial range completed. Review evidence before git add/commit.', flush=True)
        return 0
    except (Exception, KeyboardInterrupt) as exc:
        print(f'STOP: {exc}. Preserve all files. Do not rerun or reuse this trial ID.', file=sys.stderr, flush=True)
        if ctx:
            try:
                if not ctx.completed:
                    if args.role == 'observer':
                        (ctx.dir / 'writer.stop').touch()
                    ctx.put(args.role + '-failed', error=str(exc))
            except Exception as notify_error:
                print('Could not publish stop marker: ' + str(notify_error), file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
