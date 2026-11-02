#!/usr/bin/env python3
"""Finish a baseline or GitOps Deployment-deletion trial using existing tools.

Preview is the default. Run server, then observer with --execute.
Download, CloudWatch export, Git review and commit remain manual on Windows.
No fault is injected here, and failed or partially archived runs are preserved.
"""
import argparse
import csv
import json
import re
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.request import urlopen

# These values identify the experiment we already agreed to run.
BUCKET = 'thesis-dr-backups-853377042744-eu-west-1'
REGION = 'eu-west-1'
REVISION = '855a3412883f48306c9cdc10e1be07bf7ced99fa'
REPO = Path(__file__).resolve().parents[1]


# Run an existing command and let a failure stop the finalizer immediately.
def run(*args, capture=False):
    result = subprocess.run(args, cwd=REPO, check=True, text=True,
                            stdout=subprocess.PIPE if capture else None)
    return result.stdout.strip() if capture else None


# Read the JSON evidence saved by the trial scripts.
def read(path):
    return json.loads(path.read_text(encoding='utf-8-sig'))


# Never silently replace evidence from an earlier or partial attempt.
def fresh(path):
    if path.exists():
        raise RuntimeError(f'Already exists; preserve and inspect: {path}')


# Give the server and observer their own archive locations in S3.
def s3(trial, side):
    return f's3://{BUCKET}/backups/' + (
        f'{trial}/server/' if side == 'server' else f'observer/{trial}/archive/')


# Refuse an archive destination that already holds any files.
def unused_prefix(trial, side, root=False):
    prefix = s3(trial, side).split(f'{BUCKET}/', 1)[1]
    args = ['aws', 's3api', 'list-objects-v2', '--bucket', BUCKET,
            '--prefix', prefix, '--max-keys', '1', '--query', 'KeyCount',
            '--output', 'text', '--region', REGION]
    if root:
        args.insert(0, 'sudo')
    if run(*args, capture=True) != '0':
        raise RuntimeError(f'Archive prefix already contains objects: {prefix}')


# Upload the trials small evidence files after the checks have passed.
def archive(trial, side, directory, root=False):
    # Keep archives away from the live handoff keys, never overwrite a prior archive.
    unused_prefix(trial, side, root)
    args = ['aws', 's3', 'cp', str(directory) + '/', s3(trial, side),
            '--recursive', '--exclude', '*.sqlite3',
            '--exclude', '*recovered-records.json', '--exclude', '*.tar.gz',
            '--region', REGION, '--no-progress', '--only-show-errors']
    run(*(['sudo'] + args if root else args))


# Record the complete code revision used on this host.
def save_revision(directory):
    path = directory / 'code-revision.txt'
    fresh(path)
    path.write_text(run('git', 'rev-parse', 'HEAD', capture=True) + '\n')


# Keep the relevant service logs with this trials other evidence.
def save_journal(trial, directory, side):
    path = directory / f'{side}-services.log'
    fresh(path)
    roles = ('backup', 'control') if side == 'server' else ('observer', 'relay', 'writer')
    command = ['sudo', 'journalctl', '--no-pager', '-o', 'short-iso']
    for role in roles:
        command += ['-u', f'thesis-{trial}-{role}']
    result = subprocess.run(command, check=True, text=True, stdout=subprocess.PIPE)
    if not result.stdout.strip():
        raise RuntimeError(f'Empty {side} journal; inspect before archiving')
    path.write_text(result.stdout)


# Confirm the fault and the approach specific recovery before checking configuration.
def server(trial):
    directory = Path.home() / 'recovery-evidence' / trial
    fault = directory / 'fault-control'
    requested = read(fault / 'fault-requested.json')
    confirmed = read(fault / 'fault-confirmed.json')
    lateness = requested.get('lateness_seconds', 99)
    if (not requested.get('at_utc') or not confirmed.get('response_received_at_utc')
            or not isinstance(lateness, (int, float)) or not 0 <= lateness <= 5):
        raise RuntimeError('Fault or schedule proof incomplete')
    if trial.startswith('gitops-'):
        # Require the controllers observation of ArgoCD reconciliation.
        result = read(fault / 'reconciliation-result.json')
        observation = read(fault / 'deployment-recreated-observation.json')
        app = read(fault / 'argocd-after.json')
        if (result.get('outcome') != 'deployment_recreated_and_argocd_synced'
                or result.get('imperative_repair_performed') is not False
                or not observation.get('observed_at_utc')
                or (fault / 'repair-result.json').exists()
                or app.get('status', {}).get('sync', {}).get('revision') != REVISION
                or app.get('status', {}).get('sync', {}).get('status') != 'Synced'
                or app.get('status', {}).get('health', {}).get('status') != 'Healthy'):
            raise RuntimeError('GitOps reconciliation proof incomplete')
    else:
        repair = read(fault / 'repair-result.json')
        if repair.get('deployment_recreated') is not True:
            raise RuntimeError('Baseline repair proof incomplete')
    # A new Deployment alone is insufficient if the controller exited with an error
    unit = f'thesis-{trial}-control.service'
    result = run('systemctl', 'show', unit, '-p', 'Result', capture=True)
    if result != 'Result=success':
        raise RuntimeError(f'Controller not successful: {result}')
    # Compare live Kubernetes objects with the configuration saved before the fault.
    actual = directory / 'configuration-after.json'
    output = directory / 'configuration-verification.json'
    fresh(actual)
    fresh(output)
    command = ['sudo', 'k3s', 'kubectl', '-n', 'thesis-dr', 'get',
               'deployment/dr-test-app', 'service/dr-test-app',
               'pvc/dr-test-data-restored', '-o', 'json']
    result = subprocess.run(command, check=True, text=True, stdout=subprocess.PIPE)
    actual.write_text(result.stdout)
    run(sys.executable, str(REPO / 'experiments/verify_configuration.py'),
        '--expected', str(fault / 'expected.json'), '--actual', str(actual),
        '--revision', REVISION, '--output', str(output))
    if read(output).get('configuration_matches') is not True:
        raise RuntimeError('Configuration mismatch; preserve evidence')
    # Archive only after the server checks have completed successfully
    save_journal(trial, directory, 'server')
    save_revision(directory)
    archive(trial, 'server', directory, root=True)
    print('Server checks passed and evidence archived; run observer finalizer.')


# Check recovered data and client writes from outside the clusters
def observer(trial):
    directory = Path.home() / 'recovery-evidence' / trial
    timing = read(directory / 'measurement/timing.json')
    verification = read(directory / 'measurement/verification.json')
    if (timing.get('outcome') not in ('recovered', 'no_outage_observed')
            or not verification.get('backup_records_verified')):
        raise RuntimeError('Measurement or backup-record verification did not pass')
    # A no-outage run has no RTO, but its end-of-window data can still be checked.
    if (timing['outcome'] == 'no_outage_observed'
            and (timing.get('observed_recovery_seconds') is not None
                 or verification.get('verification_context') != 'end_of_observation_window')):
        raise RuntimeError('No-outage measurement lacks an end-of-window verification')
    # Wait for the writer's final event before interpreting acknowledgement counts.
    attempts = directory / 'acknowledgements.csv.attempts.jsonl'
    end = json.loads(attempts.read_text().splitlines()[-1])
    if end.get('event') != 'run_end':
        raise RuntimeError('Writer has not finished; wait for the attempt journal')
    # Use the servers recorded fault request as the same comparison cutoff.
    fault_path = directory / 'fault-requested.json'
    fresh(fault_path)
    run('aws', 's3', 'cp', s3(trial, 'server') + 'fault-control/fault-requested.json',
        str(fault_path), '--region', REGION, '--only-show-errors')
    fault = read(fault_path)
    loss = directory / 'data-loss.json'
    fresh(loss)
    run(sys.executable, str(REPO / 'experiments/compare.py'),
        '--log', str(directory / 'acknowledgements.csv'),
        '--records', str(directory / 'measurement/recovered-records.json'),
        '--failure-at', fault['at_utc'], '--output', str(loss))
    loss_outcome = read(loss).get('outcome')
    if loss_outcome not in ('no_observed_loss', 'trailing_records_lost',
                            'non_contiguous_loss', 'no_logged_records_recovered',
                            'integrity_issue'):
        raise RuntimeError('Write comparison was inconclusive; preserve evidence')
    print(f'Acknowledged-write comparison: {loss_outcome}; '
          f"missing={read(loss)['missing_records']}.", flush=True)

    # This new write/read checks usability after recovery, it does not alter RTO.
    logfile = directory / 'post-recovery-write.csv'
    readfile = directory / 'post-recovery-read.json'
    fresh(logfile)
    fresh(readfile)
    run(sys.executable, str(REPO / 'experiments/write_load.py'),
        '--url-file', str(Path.home() / 'recovery-control/app-url.txt'),
        '--log', str(logfile), '--count', '1', '--timeout', '5')
    with logfile.open(newline='') as file:
        writes = list(csv.DictReader(file))
    if len(writes) != 1:
        raise RuntimeError('Post-recovery write not acknowledged')
    url = (Path.home() / 'recovery-control/app-url.txt').read_text().strip()
    with urlopen(url + '/latest', timeout=10) as response:
        if response.status != 200:
            raise RuntimeError('Post-recovery read failed')
        body = response.read()
    readfile.write_bytes(body)
    record = read(readfile)['record']
    if not all(str(record[key]) == writes[0][key]
               for key in ('client_ref', 'id', 'stored_at', 'value')):
        raise RuntimeError('Post-recovery read did not match the write')

    # Export a window around the whole fault including before and after samples.
    start = datetime.fromisoformat(read(directory / 'writer-start.json')['at']) - timedelta(seconds=60)
    finished_at = (timing['recovery_verified_at_utc'] if timing['outcome'] == 'recovered'
                   else timing['observer_finished_at_utc'])
    finish = datetime.fromisoformat(finished_at) + timedelta(seconds=60)
    # The finalizer starts after measurement, so a short monitoring tail may
    # still be in the future. Wait without changing the measurement result.
    while finish > datetime.now(timezone.utc):
        time.sleep(min(10, max(0.1, (finish - datetime.now(timezone.utc)).total_seconds())))
    output = directory / 'monitoring/prometheus'
    fresh(output)
    run(sys.executable, str(REPO / 'experiments/export_monitoring.py'), 'prometheus',
        '--start', start.isoformat(), '--end', finish.isoformat(), '--step', '10',
        '--output-dir', str(output))
    if read(output / 'metadata.json').get('outcome') != 'exported':
        raise RuntimeError('Prometheus export has issues; preserve its output')
    # The observer archive includes the raw attempts and measured recovery result.
    save_journal(trial, directory, 'observer')
    save_revision(directory)
    archive(trial, 'observer', directory)
    print('Observer checks passed and evidence archived; run laptop finalizer.')


# Preview first, execution requires an explicit flag on each host.
def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--trial-id', required=True)
    parser.add_argument('--role', choices=('server', 'observer'), required=True)
    parser.add_argument('--execute', action='store_true')
    args = parser.parse_args()
    if not re.fullmatch(r'(?:baseline|gitops)-deployment-deletion-1m-(?:pilot-[0-9]{2}|[0-9]{2,3})', args.trial_id):
        parser.error('Only Deployment-deletion pilot or formal IDs without retries are supported')
    if not args.execute:
        print(f'PREVIEW: {args.role} for {args.trial_id}; no files, writes or uploads.')
        print('Server: verify repair/reconciliation and configuration, capture logs, archive to S3.')
        print('Observer: compare writes, verify new write/read, export Prometheus, archive to S3.')
        print('Download, CloudWatch export, staging and commit are manual on Windows.')
        return 0
    # Execute only this host's post-run checks, preserving evidence on failure.
    try:
        (server if args.role == 'server' else observer)(args.trial_id)
        return 0
    except (OSError, ValueError, KeyError, RuntimeError, subprocess.CalledProcessError) as exc:
        print(f'STOP: {exc}. Preserve all evidence; inspect before retrying.', file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())

