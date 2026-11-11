#!/usr/bin/env python3
"""Record recovery steps, then finish either host's full-cluster evidence."""

import argparse
import csv
from datetime import datetime, timezone
import json
from pathlib import Path
import subprocess
import sys
import time
from urllib.request import urlopen

from prepare_full_cluster_trial import PATTERN, BUCKET, REVISION

REPO = Path(__file__).resolve().parents[2]
REGION = "eu-west-1"


# Run an existing command and retain a nonzero exit as a failed step.
def call(*args):
    subprocess.run(args, check=True, cwd=REPO)


# Capture a fresh Kubernetes snapshot without overwriting prior evidence.
def capture(path, *cmd):
    with path.open("x", encoding="utf-8") as out:
        subprocess.run(cmd, cwd=REPO, stdout=out, check=True)


def step(args):
    """Keep one UTC record and log for each manual recovery command."""
    # A recovery step can install software or restore data. Require an explicit
    # opt-in, just as the host coordinator and laptop controller do.
    command = args.command[1:] if args.command[:1] == ["--"] else args.command
    if (not command or not args.name.replace("-", "").replace("_", "").isalnum()
            or len(args.name) > 50):
        raise ValueError("Provide a short step name and a command after --")
    if not args.execute:
        print(f"PREVIEW: recovery step {args.name}; command will not run")
        return 0
    # Reject duplicate step names so a retry cannot rewrite the action history.
    args.evidence_dir.mkdir(parents=True, exist_ok=True)
    journal = args.evidence_dir / "recovery-steps.jsonl"
    if journal.exists() and any(json.loads(line).get("name") == args.name
                                for line in journal.read_text().splitlines()):
        raise ValueError("Step already recorded; preserve the attempt")
    started = datetime.now(timezone.utc).isoformat()
    # Stream command output to the terminal and an evidence log at the same time.
    with (args.evidence_dir / f"step-{args.name}.log").open("x", encoding="utf-8") as log:
        with subprocess.Popen(command, stdout=subprocess.PIPE,
                              stderr=subprocess.STDOUT, text=True) as child:
            for line in child.stdout:
                sys.stdout.write(line)
                log.write(line)
            code = child.wait()
    event = {"name": args.name, "at_utc": started,
             "finished_at_utc": datetime.now(timezone.utc).isoformat(),
             "exit_code": code, "command_executable": command[0],
             "note": "No credentials or command arguments recorded in journal."}
    with journal.open("a", encoding="utf-8") as out:
        # Record timestamps and outcome, while leaving credentials out of the journal.
        out.write(json.dumps(event) + "\n")
    return code


def finish_server(args):
    # The new server must first hold the old server's archived trial identity.
    root = args.evidence_dir
    trial = json.loads((root / "trial.json").read_text())
    if (trial.get("trial_id") != args.trial_id or trial.get("role") != "server"
            or not (root / "recovery-steps.jsonl").is_file()):
        raise ValueError("Old server archive or recorded recovery steps missing")
    kube = ("sudo", "-n", "k3s", "kubectl")
    # Capture new node, application, and (for GitOps) Argo CD state.
    capture(root / "nodes-after.json", *kube, "get", "nodes", "-o", "json")
    capture(root / "configuration-after.json", *kube, "-n", "thesis-dr", "get",
            "deployment/dr-test-app", "service/dr-test-app", "pvc/dr-test-data-restored", "-o", "json")
    capture(root / "app-after.json", *kube, "-n", "thesis-dr", "get",
            "deployments,services,pvc,pods", "-o", "json")
    capture(root / "events-after.txt", *kube, "-n", "thesis-dr", "get",
            "events", "--sort-by=.lastTimestamp")
    if trial["approach"] == "gitops":
        capture(root / "argocd-after.json", *kube, "-n", "argocd", "get",
                "application/dr-test-app", "-o", "json")
        capture(root / "controllers-after.json", *kube, "-n", "argocd", "get",
                "deployments,statefulsets,pods", "-o", "json")
    # Compare live Kubernetes configuration with the pinned manifest.
    call(sys.executable, "experiments/verify_configuration.py", "--expected",
         str(root / "dataset-reset/expected.json"), "--actual",
         str(root / "configuration-after.json"), "--revision", REVISION,
         "--output", str(root / "configuration-verification.json"))
    checked = json.loads((root / "configuration-verification.json").read_text())
    if checked.get("configuration_matches") is not True:
        raise ValueError("Configuration verification failed; preserve evidence")
    # Upload both old and new server evidence after verification succeeds.
    call("aws", "s3", "cp", str(root) + "/",
         f"s3://{BUCKET}/backups/{args.trial_id}/server-evidence/",
         "--recursive", "--region", REGION, "--only-show-errors")
    print("Server configuration verified and archived")
    return 0


def finish_observer(args):
    # Finish only after the independent observer reports full recovery.
    root = args.evidence_dir
    trial = json.loads((root / "trial.json").read_text())
    timing = json.loads((root / "measurement/timing.json").read_text())
    if (trial.get("trial_id") != args.trial_id or trial.get("role") != "observer"
            or timing.get("outcome") != "recovered"):
        raise ValueError("Trial identity or measured recovery invalid")
    (root / "writer.stop").touch()
    # Stop further writes and require one complete acknowledgement journal.
    events_path = root / "acknowledgements.csv.attempts.jsonl"
    for _ in range(30):
        ends = [json.loads(line) for line in events_path.read_text().splitlines()
                if json.loads(line).get("event") == "run_end"]
        if len(ends) == 1:
            break
        time.sleep(2)
    else:
        raise ValueError("Writer did not complete exactly once")
    fault = root / "fault-result.json"
    # Use the actual Terraform request time as the RPO comparison cutoff.
    if fault.exists():
        raise ValueError("Fault result already downloaded; preserve the attempt")
    call("aws", "s3api", "get-object", "--bucket", BUCKET, "--key",
         f"backups/observer/{args.trial_id}/fault-result.json", "--region", REGION,
         str(fault))
    result = json.loads(fault.read_text())
    if result.get("outcome") != "command_succeeded":
        raise ValueError("Fault command failed; retain attempt for failure analysis")
    call(sys.executable, "experiments/compare.py", "--log", str(root / "acknowledgements.csv"),
         "--records", str(root / "measurement/recovered-records.json"),
         "--failure-at", result["command_started_at_utc"], "--output", str(root / "loss.json"))
    # Confirm the recovered app accepts and returns a separate new write.
    call(sys.executable, "experiments/write_load.py", "--url-file",
         str(Path.home() / "recovery-control/app-url.txt"), "--log",
         str(root / "post-recovery-write.csv"), "--count", "1", "--interval", "0", "--timeout", "5")
    url = (Path.home() / "recovery-control/app-url.txt").read_text().strip()
    with urlopen(url + "/latest", timeout=10) as response:
        latest = json.load(response)
    with (root / "post-recovery-read.json").open("x") as out:
        json.dump(latest, out, indent=2)
        out.write("\n")
    with (root / "post-recovery-write.csv").open(newline="") as stream:
        writes = list(csv.DictReader(stream))
    if len(writes) != 1 or any(str(latest.get("record", {}).get(k)) != writes[0].get(k)
                               for k in ("client_ref", "id", "stored_at", "value")):
        raise ValueError("Post recovery write/read mismatch")
    # Archive the completed observer record outside the replaced cluster.
    call("aws", "s3", "cp", str(root) + "/",
         f"s3://{BUCKET}/backups/observer/{args.trial_id}/archive/",
         "--recursive", "--region", REGION, "--only-show-errors")
    print("Observer recovery, loss comparison, write/read and archive completed")
    return 0


def main():
    # One entry point handles timestamped recovery actions and both host roles.
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="action", required=True)
    manual = sub.add_parser("step", help="Log one recovery command")
    manual.add_argument("--evidence-dir", required=True, type=Path)
    manual.add_argument("--name", required=True)
    manual.add_argument("--execute", action="store_true",
                        help="Run this recovery command and record its outcome")
    manual.add_argument("command", nargs=argparse.REMAINDER)
    for role in ("server", "observer"):
        p = sub.add_parser(role, help=f"Finish {role} evidence")
        p.add_argument("--trial-id", required=True)
        p.add_argument("--evidence-dir", required=True, type=Path)
        p.add_argument("--execute", action="store_true")
    args = parser.parse_args()
    if args.action == "step":
        try:
            return step(args)
        except (OSError, ValueError, subprocess.CalledProcessError) as exc:
            parser.exit(2, f"Recovery step stopped: {exc}\n")
    if not PATTERN.fullmatch(args.trial_id):
        parser.error("Invalid trial ID")
    if not args.execute:
        print(f"PREVIEW: finish {args.action} evidence for {args.trial_id}")
        return 0
    try:
        return (finish_server if args.action == "server" else finish_observer)(args)
    except (OSError, ValueError, KeyError, subprocess.CalledProcessError) as exc:
        parser.exit(2, f"Completion stopped: {exc}\n")


if __name__ == "__main__":
    raise SystemExit(main())
