"""Read-only verification of a thesis analysis freeze and optional Git evidence."""
import argparse
import csv
import hashlib
import io
import json
from pathlib import Path
import statistics
import subprocess
import sys

def digest(data):
    return hashlib.sha256(data).hexdigest()

def fail(message):
    raise ValueError(message)

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--repository', type=Path, help='Optional existing local Git repository; only object reads are performed')
    args = parser.parse_args()
    root = Path(__file__).resolve().parent
    manifest = json.loads((root / 'manifest.json').read_text(encoding='utf-8'))
    verified = 0
    for line in (root / 'checksums.sha256').read_text(encoding='utf-8').splitlines():
        expected, name = line.split('  ', 1)
        relative = Path(name)
        if relative.is_absolute() or '..' in relative.parts:
            fail('Unsafe checksum path')
        if digest((root / relative).read_bytes()) != expected:
            fail('Package checksum mismatch: ' + name)
        verified += 1
    for name, expected in manifest['artifact_sha256'].items():
        if digest((root / name).read_bytes()) != expected:
            fail('Manifest artifact mismatch: ' + name)
    with (root / 'selected-results.csv').open(newline='', encoding='utf-8') as file:
        rows = list(csv.DictReader(file))
    if len(rows) != 80 or len({r['trial_id'] for r in rows}) != 80:
        fail('Selection must contain 80 unique trial IDs')
    if sum(r['approach']=='baseline' for r in rows) != 40 or sum(r['approach']=='gitops' for r in rows) != 40:
        fail('Expected 40 baseline and 40 GitOps results')
    with (root / 'recovery-statistics.csv').open(newline='', encoding='utf-8') as file:
        groups = list(csv.DictReader(file))
    for group in groups:
        selected = [r for r in rows if all(r[k]==group[k] for k in ('scenario','starting_seed_records','approach'))]
        values = [float(r['observed_recovery_seconds']) for r in selected]
        actual = dict(trials=len(values), mean_recovery_seconds=statistics.mean(values), median_recovery_seconds=statistics.median(values), sample_sd_seconds=statistics.stdev(values), minimum_recovery_seconds=min(values), maximum_recovery_seconds=max(values), trials_with_missing_acknowledged=sum(int(r['missing_acknowledged'])>0 for r in selected))
        for field, value in actual.items():
            if abs(float(group[field])-value)>1e-8:
                fail('Group statistic mismatch: '+field)
    with (root/'exclusions.csv').open(newline='',encoding='utf-8') as file:
        excluded=list(csv.DictReader(file))
    if {r['trial_id'] for r in rows} & {r['trial_id'] for r in excluded}:
        fail('Selected and excluded trial IDs overlap')
    provenance=json.loads((root/'trial-provenance.json').read_text(encoding='utf-8'))
    if {r['trial_id'] for r in rows}!={r['trial_id'] for r in provenance['trials']}:
        fail('Trial provenance does not match selection')
    print(f'PASS: {verified} package files, 80 unique selections, 10 group statistics, exclusion separation and provenance mapping')
    if args.repository:
        repository=args.repository.resolve()
        commit=manifest['source_commit']
        subprocess.run(['git','-C',str(repository),'cat-file','-e',commit+'^{commit}'],check=True,stdout=subprocess.DEVNULL)
        with (root/'evidence-inventory.csv').open(newline='',encoding='utf-8') as file:
            inventory=list(csv.DictReader(file))
        process=subprocess.Popen(['git','-C',str(repository),'cat-file','--batch'],stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.PIPE)
        count=0
        try:
            for item in inventory:
                process.stdin.write((commit+':'+item['path']+'\n').encode());process.stdin.flush()
                header=process.stdout.readline().decode().strip().split()
                if len(header)!=3 or header[1]!='blob':
                    fail('Missing evidence blob: '+item['path'])
                size=int(header[2]);remaining=size;sha=hashlib.sha256()
                while remaining:
                    block=process.stdout.read(min(1048576,remaining))
                    if not block:fail('Truncated Git object stream')
                    sha.update(block);remaining-=len(block)
                if process.stdout.read(1)!=b'\n':fail('Invalid Git object separator')
                if header[0]!=item['git_blob_sha1'] or size!=int(item['size_bytes']) or sha.hexdigest()!=item['sha256_git_bytes']:
                    fail('Evidence mismatch: '+item['path'])
                count+=1
            process.stdin.close()
            if process.wait()!=0:fail('Git evidence reader failed')
        finally:
            if process.poll() is None:
                process.terminate();process.wait()
        print(f'PASS: {count} exact committed evidence blobs at {commit}')
    else:
        print('Source evidence was not re-read. Supply --repository to verify it against the pinned Git commit.')
    return 0

if __name__=='__main__':
    try:
        sys.exit(main())
    except (OSError,ValueError,KeyError,subprocess.SubprocessError) as error:
        print('FAIL:',error,file=sys.stderr)
        sys.exit(1)
