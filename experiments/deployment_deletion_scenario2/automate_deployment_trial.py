#!/usr/bin/env python3
"""Coordinate one Deployment-deletion trial across server and observer via S3.

Preview is the default. Run --execute once on each host, in separate terminals.
The existing scripts own the dataset reset, backup, fault, and recovery checks.
This runner never injects a fault directly or retries a failed trial.
"""
import argparse
import json
import re
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.request import urlopen

# Shared pinned paths and values used by the existing Service trial scripts
REPO = Path('/home/ubuntu/gitops-terraform-kubernetes-dr')
BUCKET = 'thesis-dr-backups-853377042744-eu-west-1'
REGION = 'eu-west-1'
SEED_HASH = 'cd395385b7a27a14c48fdffbf42669e7426973f0ab0bb2ad69e6c0eb8de0b617'
REVISION = '855a3412883f48306c9cdc10e1be07bf7ced99fa'
ARGO_DEPLOYMENTS = ('argocd-redis', 'argocd-repo-server', 'argocd-server',
                    'argocd-applicationset-controller', 'argocd-dex-server',
                    'argocd-notifications-controller')
ARGO_CONTROLLER = 'argocd-application-controller'


# Run a local trial command and stop immediately if that command fails
def run(*args, capture=False):
    result = subprocess.run(args, cwd=REPO, check=True, text=True,
                            stdout=subprocess.PIPE if capture else None)
    return result.stdout.strip() if capture else None


# Check an existing transient unit without changing its state
def unit_active(trial, role):
    return subprocess.run(['systemctl', 'is-active', '--quiet',
                           f'thesis-{trial}-{role}.service'], check=False).returncode == 0


# Keep coordination markers separate from backup and measurement evidences
def s3_key(trial, name):
    return f'backups/observer/{trial}/automation/{name}.json'


# Reject a previously used S3 key before creating trial evidence or resetting data.
def require_unused_key(key):
    result = subprocess.run(['aws', 's3api', 'head-object', '--bucket', BUCKET,
                             '--key', key, '--region', REGION],
                            stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
    if result.returncode == 0:
        raise RuntimeError(f'S3 key already exists: {key}; preserve the prior attempt')
    if '404' not in result.stderr and 'Not Found' not in result.stderr:
        raise RuntimeError(f'Cannot verify unused S3 key {key}: {result.stderr.strip()}')


# Publish a one-time local marker and require S3 to reject an overwrite.
def publish(trial, name):
    # Exclusive file creation also prevents a duplicate local invocation
    body = Path.home() / 'recovery-evidence' / trial / f'automation-{name}.json'
    with body.open('x') as file:
        json.dump({'trial_id': trial, 'phase': name,
                   'at_utc': datetime.now(timezone.utc).isoformat()}, file)
    run('aws', 's3api', 'put-object', '--bucket', BUCKET,
        '--key', s3_key(trial, name), '--body', str(body),
        '--if-none-match', '*', '--region', REGION)


# Wait for the other hosts marker, then reject wrong, stale or future handoffs
def wait_marker(trial, name, timeout=1800):
    destination = Path.home() / 'recovery-evidence' / trial / f'automation-{name}.json'
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        result = subprocess.run(
            ['aws', 's3api', 'get-object', '--bucket', BUCKET,
             '--key', s3_key(trial, name), '--region', REGION,
             str(destination) + '.partial'],
            stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
        if result.returncode == 0:
            # Retain only a marker matching this trial and its local preparation time.
            partial = Path(str(destination) + '.partial')
            state = json.loads(partial.read_text())
            if state.get('trial_id') != trial or state.get('phase') != name:
                raise RuntimeError(f'Wrong {name} marker; stop and inspect')
            prepared = json.loads((destination.parent / 'trial.json').read_text())
            marker_time = datetime.fromisoformat(state['at_utc'])
            prepared_time = datetime.fromisoformat(prepared['prepared_at_utc'])
            if (marker_time.tzinfo is None or marker_time < prepared_time
                    or marker_time > datetime.now(timezone.utc)):
                raise RuntimeError(f'Stale or future {name} marker; stop and inspect')
            partial.replace(destination)
            return
        # only an absent marker is a normal reason to keep waiting.
        if 'NoSuchKey' not in result.stderr and '404' not in result.stderr:
            raise RuntimeError(f'S3 {name} lookup failed: {result.stderr.strip()}')
        time.sleep(2)
    raise RuntimeError(f'Timed out waiting for {name}; do not restart this trial blindly')


# Require the complete 1 million record proof from the reset workflow.
def check_seed(path):
    proof = json.loads(path.read_text())
    if not (proof.get('backup_sha256') == SEED_HASH
            and proof.get('backup_records') == 1_000_000
            and proof.get('application_records') == 1_000_000
            and proof.get('backup_records_verified') is True
            and proof.get('additional_records') == 0):
        raise RuntimeError('Seed proof is incomplete or differs from the frozen protocol')


# Confirm the seed, application route and supporting monitoring before writes.
def live_observer_checks():
    # Check the currently discovered NodePort instead of a historical worker IP.
    url = (Path.home() / 'recovery-control' / 'app-url.txt').read_text().strip()
    if not re.fullmatch(r'http://(?:[0-9]{1,3}\.){3}[0-9]{1,3}:30080', url):
        raise RuntimeError('Unexpected application URL')
    for endpoint, expected in (('/healthz', {'status': 'ok'}),
                               ('/status', {'count': 1_000_000, 'latest_id': 1_000_000})):
        with urlopen(url + endpoint, timeout=10) as response:
            if response.status != 200 or json.load(response) != expected:
                raise RuntimeError(f'Application {endpoint} did not match seed readiness')
    # Require Prometheus, both node targets and the application health probe.
    with urlopen('http://127.0.0.1:9090/-/ready', timeout=10) as response:
        if response.status != 200:
            raise RuntimeError('Prometheus is not ready')
    with urlopen('http://127.0.0.1:9090/api/v1/query?query=up', timeout=10) as response:
        metrics = json.load(response)['data']['result']
    if not {'prometheus', 'application-health'} <= {m['metric'].get('job')
                                                     for m in metrics if m['value'][1] == '1'}:
        raise RuntimeError('Prometheus/application target is down')
    nodes = {m['metric'].get('role') for m in metrics
             if m['metric'].get('job') == 'node-resources' and m['value'][1] == '1'}
    if not {'server', 'worker'} <= nodes:
        raise RuntimeError('Server or worker monitoring target is down')
    with urlopen('http://127.0.0.1:9090/api/v1/query?query=probe_success', timeout=10) as response:
        probes = json.load(response)['data']['result']
    if not any(p['metric'].get('instance') == url + '/healthz' and p['value'][1] == '1'
               for p in probes):
        raise RuntimeError('Blackbox application health probe is not passing')


# Create only this host's trial scripts and refuse any existing evidence folder.
def prepare(trial, role):
    directory = Path.home() / 'recovery-evidence' / trial
    if directory.exists():
        raise RuntimeError(f'{directory} exists; never overwrite or resume automatically')
    run(sys.executable, 'experiments/deployment_deletion_scenario2/prepare_deployment_trial.py', '--trial-id', trial,
        '--approach', trial.split('-', 1)[0], '--role', role, '--prepare')
    return directory


# Check the Application identity before changing its sync policy.
def pinned_gitops_application(app):
    spec = app['spec']
    source = spec['source']
    if (source.get('targetRevision') != REVISION
            or source.get('repoURL') != 'https://github.com/RKVIBHANSHU27/gitops-terraform-kubernetes-dr.git'
            or source.get('path') != 'kubernetes'
            or source.get('directory', {}).get('include') != 'app.yaml'
            or spec.get('destination') != {'server': 'https://kubernetes.default.svc',
                                           'namespace': 'thesis-dr'}):
        raise RuntimeError('GitOps Application source or destination differs from the protocol')


# Check the pinned Application and every controller before admitting a GitOps trial
def gitops_ready():
    app = json.loads(run('sudo', 'k3s', 'kubectl', '-n', 'argocd', 'get',
                         'application/dr-test-app', '-o', 'json', capture=True))
    pinned_gitops_application(app)
    policy = app['spec'].get('syncPolicy', {}).get('automated', {})
    if (policy.get('enabled') is not True or policy.get('prune') is not False
            or policy.get('selfHeal') is not True):
        raise RuntimeError('GitOps Application policy differs from the protocol')
    status = app.get('status', {})
    if (status.get('sync', {}).get('status') != 'Synced'
            or status.get('sync', {}).get('revision') != REVISION
            or status.get('health', {}).get('status') != 'Healthy'
            or app.get('operation')
            or status.get('operationState', {}).get('phase') in ('Running', 'Terminating')
            or any(c.get('type', '').endswith('Error') for c in status.get('conditions', []))):
        raise RuntimeError('GitOps Application is not Synced and Healthy at the pinned revision')
    resources = json.loads(run('sudo', 'k3s', 'kubectl', '-n', 'argocd',
                               'get', 'deployments,statefulsets', '-o', 'json', capture=True))
    names = set(ARGO_DEPLOYMENTS) | {ARGO_CONTROLLER}
    controllers = {item['metadata']['name']: item for item in resources['items']}
    if not names <= controllers.keys():
        raise RuntimeError('An ArgoCD controller is missing')
    for name in names:
        item = controllers[name]
        if (item['spec'].get('replicas', 1) != 1
                or item.get('status', {}).get('readyReplicas', 0) != 1
                or item.get('status', {}).get('observedGeneration', 0)
                < item['metadata'].get('generation', 1)):
            raise RuntimeError(f'ArgoCD controller is not ready: {name}')
    return app, resources


# Keep ArgoCD stopped during the reset, then enable it before the writer starts
def activate_gitops(directory):
    activation = directory / 'gitops-activation'
    activation.mkdir(exist_ok=False)
    (activation / 'started-at.txt').write_text(datetime.now(timezone.utc).isoformat() + '\n')
    kube = ('sudo', 'k3s', 'kubectl', '-n', 'argocd')
    app = json.loads(run(*kube, 'get', 'application/dr-test-app', '-o', 'json', capture=True))
    pinned_gitops_application(app)
    policy = app['spec'].get('syncPolicy', {}).get('automated', {})
    if policy.get('enabled') is not False or policy.get('selfHeal') is not False:
        raise RuntimeError('ArgoCD was not disabled after the seed reset')
    (activation / 'application-before.json').write_text(json.dumps(app, indent=2) + '\n')
    resources = json.loads(run(*kube, 'get', 'deployments,statefulsets,pods', '-o', 'json', capture=True))
    (activation / 'controllers-before.json').write_text(json.dumps(resources, indent=2) + '\n')
    names = set(ARGO_DEPLOYMENTS) | {ARGO_CONTROLLER}
    controllers = {item['metadata']['name']: item for item in resources['items']
                   if item['kind'] in ('Deployment', 'StatefulSet')}
    if (not names <= controllers.keys()
            or any(item['kind'] == 'Pod' for item in resources['items'])
            or any(item['spec'].get('replicas', 1) != 0 for item in controllers.values())):
        raise RuntimeError('ArgoCD controllers must be stopped before activation')
    # Readiness still depends on the existing repo credential, not a new secret.
    run(*kube, 'get', 'secret/thesis-repo', '-o', 'name')
    # Apply only the intended sync policy, keep the pinned source and destination.
    patch = json.dumps({'spec': {'syncPolicy': {'automated': {
        'enabled': True, 'prune': False, 'selfHeal': True}}}})
    run(*kube, 'patch', 'application/dr-test-app', '--type=merge', '-p', patch)
    for name in ARGO_DEPLOYMENTS:
        run(*kube, 'scale', f'deployment/{name}', '--replicas=1')
    run(*kube, 'scale', f'statefulset/{ARGO_CONTROLLER}', '--replicas=1')
    # Wait for the same seven components required by the fault controller.
    deadline = time.monotonic() + 300
    last_error = 'ArgoCD has not become ready'
    while time.monotonic() < deadline:
        try:
            app, resources = gitops_ready()
            (activation / 'application-after.json').write_text(json.dumps(app, indent=2) + '\n')
            (activation / 'controllers-after.json').write_text(json.dumps(resources, indent=2) + '\n')
            (activation / 'completed-at.txt').write_text(datetime.now(timezone.utc).isoformat() + '\n')
            print('GitOps Synced/Healthy with seven ready controllers.', flush=True)
            return
        except (RuntimeError, subprocess.CalledProcessError) as exc:
            last_error = str(exc)
            time.sleep(2)
    raise RuntimeError(f'ArgoCD did not become ready in five minutes: {last_error}')


# Prepare and reset the server then arm the existing backup/fault controller.
def server(trial):
    # Stop before a destructive reset if this trial already has S3 evidence.
    require_unused_key(f'backups/{trial}/seed-verification.json')
    require_unused_key(s3_key(trial, 'server-started'))
    directory = prepare(trial, 'server')
    # The existing reset saves current data and verifies the common seed.
    run('bash', 'scripts/reset-service-dataset.sh', trial, '--execute')
    proof = directory / 'seed-verification.json'
    check_seed(proof)
    if trial.startswith('gitops-'):
        activate_gitops(directory)
    # The observer fetches this immutable proof before starting its services.
    run('aws', 's3api', 'put-object', '--bucket', BUCKET,
        '--key', f'backups/{trial}/seed-verification.json', '--body', str(proof),
        '--if-none-match', '*', '--region', REGION)
    print('Seed verified; waiting for observer services.', flush=True)
    # Start server units only after the observer has started its own units.
    wait_marker(trial, 'observer-started')
    run('bash', str(directory / 'start-server.sh'))
    # Publish the server handoff only while backup and controller units are active.
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        if ((directory / 'fault-control' / 'desired-deployment.json').exists()
                and unit_active(trial, 'backup')
                and unit_active(trial, 'control')):
            publish(trial, 'server-started')
            print('Server armed; observer may start writer. Fault remains scheduled.', flush=True)
            return
        time.sleep(1)
    raise RuntimeError('Server did not arm within 60 seconds; inspect units before any restart')


# Prepare the observer, wait for seed proof and start the writer last.
def observer(trial):
    require_unused_key(s3_key(trial, 'observer-started'))
    directory = prepare(trial, 'observer')
    print('Waiting for server seed verification.', flush=True)
    key = f'backups/{trial}/seed-verification.json'
    deadline = time.monotonic() + 1800
    proof = directory / 'seed-verification.json'
    # Download and check the servers immutable seed verification.
    while time.monotonic() < deadline:
        result = subprocess.run(['aws', 's3api', 'get-object', '--bucket', BUCKET,
                                 '--key', key, '--region', REGION, str(proof) + '.partial'],
                                stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
        if result.returncode == 0:
            partial = Path(str(proof) + '.partial')
            check_seed(partial)
            partial.replace(proof)
            break
        if 'NoSuchKey' not in result.stderr and '404' not in result.stderr:
            raise RuntimeError(f'Seed proof lookup failed: {result.stderr.strip()}')
        time.sleep(2)
    else:
        raise RuntimeError('Seed proof did not arrive; no workload started')
    # Fail before starting services if the observer clock or live targets are wrong.
    if run('timedatectl', 'show', '--property=NTPSynchronized', '--value', capture=True) != 'yes':
        raise RuntimeError('Observer clock is not synchronized')
    live_observer_checks()
    run('bash', str(directory / 'start-observer.sh'))
    for role in ('observer', 'relay'):
        if not unit_active(trial, role):
            raise RuntimeError(f'{role} unit is not active; no writer started')
    # Tell the server it can arm, wait for its response before any writes.
    publish(trial, 'observer-started')
    print('Observer running; waiting for server controller.', flush=True)
    wait_marker(trial, 'server-started')
    run('bash', str(directory / 'start-writer.sh'))
    print('Writer started. Watch for the pre-fault screenshot cue.', flush=True)
    # Give one pre-fault screenshot cue and report the measured outcome.
    deadline = time.monotonic() + 1500
    announced = False
    while time.monotonic() < deadline:
        timing = directory / 'measurement' / 'timing.json'
        if timing.exists():
            result = json.loads(timing.read_text())
            print(f"Measurement finished: {result.get('outcome')}; inspect timing and complete post-run verification.", flush=True)
            return
        state_file = directory / 'control-state.json'
        if not announced and state_file.exists():
            try:
                state = json.loads(state_file.read_text())
            except json.JSONDecodeError:
                state = {}
            if (state.get('ready') and state.get('writer_active')
                    and state.get('last_probe', {}).get('event') == 'healthy'
                    and not state.get('first_failure')):
                print('PRE-FAULT SCREENSHOT CUE: capture the healthy observer state and server resources now.', flush=True)
                announced = True
        time.sleep(2)
    raise RuntimeError('No timing result within 25 minutes; inspect services and keep all evidence')


# Keep preview as the default and accept only Deployment-deletion trial IDs.
def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--trial-id', required=True)
    parser.add_argument('--role', choices=('server', 'observer'), required=True)
    parser.add_argument('--execute', action='store_true')
    args = parser.parse_args()
    if not re.fullmatch(r'(?:baseline|gitops)-deployment-deletion-1m-(?:pilot-[0-9]{2}|[0-9]{2,3})', args.trial_id):
        parser.error('Only Deployment-deletion pilot or formal IDs without retries are supported')
    if not args.execute:
        print(f'PREVIEW: {args.role} for {args.trial_id}. No files, services, writes or faults started.')
        print('Server: prepare -> reset/verify seed -> enable ArgoCD for GitOps -> wait observer -> arm controller.')
        print('Observer: prepare -> wait seed -> start observer/relay -> wait server -> start writer -> report timing.')
        print('Run both roles in separate terminals; complete post-run checks and evidence archival afterward.')
        return 0
    # Execute one host role, preserve all partial evidence if it stops
    try:
        (server if args.role == 'server' else observer)(args.trial_id)
        return 0
    except (OSError, ValueError, RuntimeError, subprocess.CalledProcessError) as exc:
        print(f'STOP: {exc}. Preserve this trial folder; inspect before deciding on a new attempt.', file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())

