"""Guarded Deployment-deletion trial for baseline or GitOps. Preview by default.
Run as ubuntu on the k3s server. Reuses the tested 60/300-second workflow.
Baseline repair follows the observer failure signal through S3. GitOps only
observes ArgoCD. Failed/uncertain faults are never retried automatically.
Dataset reset and application/configuration preflight must finish before arming.
"""

import argparse
import json
import re
import signal
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

REPO = Path("/home/ubuntu/gitops-terraform-kubernetes-dr")
APPROACH = "gitops"
TRIAL_ID = "gitops-deployment-deletion-1m-01"
SEED_RECORDS = 1_000_000
SEED_SHA256 = "cd395385b7a27a14c48fdffbf42669e7426973f0ab0bb2ad69e6c0eb8de0b617"
TRIAL = Path("/home/ubuntu/recovery-evidence") / TRIAL_ID
CONTROL = TRIAL / "fault-control"
REVISION = "855a3412883f48306c9cdc10e1be07bf7ced99fa"
BUCKET = "thesis-dr-backups-853377042744-eu-west-1"
BACKUP_KEY = f"backups/{TRIAL_ID}/backup-metadata.json"
STATE_KEY = f"backups/observer/{TRIAL_ID}/control-state.json"
GOOD_SELECTOR = {"app": "dr-test-app"}
KUBE = ["sudo", "-n", "k3s", "kubectl", "--request-timeout=15s"]


def now():
    return datetime.now(timezone.utc)


# Convert evidence timestamps to UTC
def parse_time(value):
    value = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if value.tzinfo is None:
        raise ValueError("Timezone is missing")
    return value.astimezone(timezone.utc)


# Create each control record once without overwriting it.
def save(name, value):
    with (CONTROL / name).open("x", encoding="utf-8") as file:
        json.dump(value, file, indent=2)
        file.write("\n")


# Run a command with a timeout and check its exit status
def command(arguments, timeout=30):
    result = subprocess.run(arguments, capture_output=True, text=True, timeout=timeout)
    if result.returncode:
        raise RuntimeError(f"Command failed ({result.returncode}): {result.stderr.strip()}")
    return result.stdout


# Use the same Kubernetes command options for every request.
def kubectl(*arguments):
    return command(KUBE + list(arguments))


# Fetch trial metadata from S3 and retain its download receipt.
def remote_json(key, filename):
    # Unique trial keys with S3 version metadata retained at each critical step.
    target = CONTROL / filename
    result = subprocess.run([
        "aws", "s3api", "get-object", "--bucket", BUCKET, "--key", key,
        "--region", "eu-west-1", "--cli-connect-timeout", "5",
        "--cli-read-timeout", "10", str(target)
    ], capture_output=True, text=True, timeout=25)
    if result.returncode:
        if "NoSuchKey" in result.stderr:
            return None
        raise RuntimeError(result.stderr.strip())
    target.with_suffix(".download.json").write_text(result.stdout)
    return json.loads(target.read_text())


# Require the correct trial backup, checksum and verification results.
def validate_backup(metadata):
    expected_uri = f"s3://{BUCKET}/backups/{TRIAL_ID}/records-backup.sqlite3"
    if metadata.get("backup_uri") != expected_uri:
        raise ValueError("Unexpected backup URI")
    if not re.fullmatch(r"[0-9a-f]{64}", metadata.get("backup_sha256", "")):
        raise ValueError("Invalid backup SHA-256")
    if metadata.get("sqlite_integrity_verified") is not True or metadata.get("s3_download_verified") is not True:
        raise ValueError("Backup verification is incomplete")
    if not metadata.get("s3_version_id") or metadata.get("backup_records", 0) <= SEED_RECORDS:
        raise ValueError("Backup version or record count is unexpected")
    return parse_time(metadata["snapshot_finished_at_utc"]) + timedelta(seconds=300)


# Require recent observer activity for this trial and backup.
def ready_reason(state, metadata, current):
    if not state or state.get("trial_id") != TRIAL_ID:
        return "no matching observer status"
    try:
        for field in ("published_at_utc", "latest_ack_at"):
            age = (current - parse_time(state[field])).total_seconds()
            if not -2 <= age <= 20:
                return f"stale or future {field}"
        if not state.get("observer_active") or not state.get("writer_active"):
            return "observer or writer is inactive"
        if state.get("timing") or state.get("first_failure"):
            return "observer already finished or observed a failure before the fault"
        if (state.get("ready") or {}).get("backup_sha256") != metadata["backup_sha256"]:
            return "observer has not verified this backup"
        probe = state.get("last_probe") or {}
        age = (current - parse_time(probe["finished_at_utc"])).total_seconds()
        if probe.get("event") != "healthy" or not -2 <= age <= 20:
            return "no recent healthy probe"
    except (KeyError, TypeError, ValueError, AttributeError):
        return "incomplete observer status"
    return None


# Read the current Service identity and selector.
def service():
    return json.loads(kubectl("-n", "thesis-dr", "get", "service", "dr-test-app", "-o", "json"))


def deployment():
    """Return None only if the named Deployment is absent."""
    output = kubectl("-n", "thesis-dr", "get", "deployment/dr-test-app",
                     "--ignore-not-found", "-o", "json")
    if not output.strip():
        return None
    result = json.loads(output)
    if result.get("kind") == "List":
        items = result.get("items", [])
        if len(items) > 1:
            raise RuntimeError("Unexpected multiple Deployments")
        return items[0] if items else None
    if result.get("kind") != "Deployment":
        raise RuntimeError("Unexpected Deployment API response")
    return result


def data_claim():
    return json.loads(kubectl("-n", "thesis-dr", "get",
                              "pvc/dr-test-data-restored", "-o", "json"))


def check_unchanged_dependencies(service_uid, pvc_uid):
    current_service = service()
    current_pvc = data_claim()
    if (current_service["metadata"]["uid"] != service_uid
            or current_service["spec"].get("selector") != GOOD_SELECTOR
            or current_pvc["metadata"]["uid"] != pvc_uid
            or current_pvc.get("status", {}).get("phase") != "Bound"):
        raise RuntimeError("Service or data claim changed; stop and preserve evidence")


# Read ArgoCD configuration and reconciliation status.
def application():
    return json.loads(kubectl("-n", "argocd", "get", "application", "dr-test-app", "-o", "json"))


# Require the pinned revision and intended GitOps settings.
def validate_application(app):
    spec = app["spec"]
    policy = spec.get("syncPolicy", {}).get("automated", {})
    if policy.get("enabled") is not True or policy.get("selfHeal") is not True or policy.get("prune") is not False:
        raise RuntimeError("Require automatic sync/self-heal enabled and pruning disabled")
    source = spec["source"]
    if (source.get("targetRevision") != REVISION
            or source.get("repoURL") != "https://github.com/RKVIBHANSHU27/gitops-terraform-kubernetes-dr.git"
            or source.get("path") != "kubernetes"
            or source.get("directory", {}).get("include") != "app.yaml"):
        raise RuntimeError("Unexpected ArgoCD source or pinned revision")
    if spec.get("destination") != {"server": "https://kubernetes.default.svc", "namespace": "thesis-dr"}:
        raise RuntimeError("Unexpected ArgoCD destination")
    status = app.get("status", {})
    if (status.get("sync", {}).get("status") != "Synced"
            or status.get("sync", {}).get("revision") != REVISION
            or status.get("health", {}).get("status") != "Healthy"):
        raise RuntimeError("ArgoCD has not confirmed Synced/Healthy at the pinned revision")
    if any(c.get("type", "").endswith("Error") for c in status.get("conditions", [])):
        raise RuntimeError("ArgoCD reports an error condition")
    if status.get("operationState", {}).get("phase") in ("Running", "Terminating") or app.get("operation"):
        raise RuntimeError("An ArgoCD operation is already in progress")


# Check clock synchronization and ready ArgoCD components.
def gitops_preflight():
    if command(["timedatectl", "show", "--property=NTPSynchronized", "--value"]).strip() != "yes":
        raise RuntimeError("Server clock is not synchronized")
    app = application()
    save("argocd-before.json", app)
    validate_application(app)
    resources = json.loads(kubectl("-n", "argocd", "get", "deployments,statefulsets", "-o", "json"))
    save("argocd-resources-before.json", resources)
    # Check the expected ArgoCD components before a GitOps fault.
    names = {"argocd-applicationset-controller", "argocd-dex-server",
             "argocd-notifications-controller", "argocd-redis",
             "argocd-repo-server", "argocd-server", "argocd-application-controller"}
    controllers = {r["metadata"]["name"]: r for r in resources["items"]}
    if not names <= controllers.keys():
        raise RuntimeError("An expected ArgoCD component is missing")
    for name in names:
        item = controllers[name]
        if (item["spec"].get("replicas", 1) != 1
                or item.get("status", {}).get("readyReplicas", 0) != 1
                or item.get("status", {}).get("observedGeneration", 0) < item["metadata"].get("generation", 1)):
            raise RuntimeError(f"ArgoCD component is not ready: {name}")


# Require ArgoCD automation and its controllers to be stopped.
def baseline_preflight():
    if command(["timedatectl", "show", "--property=NTPSynchronized", "--value"]).strip() != "yes":
        raise RuntimeError("Server clock is not synchronized")
    resources = json.loads(kubectl("-n", "argocd", "get", "applications.argoproj.io,deployments,statefulsets,pods", "-o", "json"))
    apps = [item for item in resources["items"] if item["kind"] == "Application" and item["metadata"]["name"] == "dr-test-app"]
    if len(apps) != 1:
        raise RuntimeError("Expected exactly one dr-test-app ArgoCD Application")
    app = apps[0]
    policy = app["spec"].get("syncPolicy", {}).get("automated", {})
    if policy.get("enabled") is not False or policy.get("selfHeal") is not False:
        raise RuntimeError("ArgoCD automation is not explicitly disabled")
    # Require every baseline ArgoCD controller to have zero replicas.
    controllers = [item for item in resources["items"] if item["kind"] in ("Deployment", "StatefulSet")]
    if any(item["spec"].get("replicas", 1) != 0 for item in controllers):
        raise RuntimeError("An ArgoCD component has nonzero desired replicas")
    if any(item["kind"] == "Pod" for item in resources["items"]):
        raise RuntimeError("ArgoCD pods are still present")
    save("argocd-before.json", app)
    save("argocd-resources-before.json", resources)


# Apply only the pinned Deployment after the observer has seen the outage.
def restore(original_uid, service_uid, pvc_uid, trigger):
    check_unchanged_dependencies(service_uid, pvc_uid)
    current = deployment()
    if current and current["metadata"]["uid"] != original_uid:
        raise RuntimeError("Another Deployment already exists; refusing baseline repair")
    if current:
        command(KUBE + ["-n", "thesis-dr", "wait",
                        "--for=delete", "deployment/dr-test-app",
                        "--timeout=90s"], timeout=105)
    if deployment() is not None:
        raise RuntimeError("Original Deployment has not disappeared")
    save("repair-requested.json", {"at_utc": now().isoformat(), "trigger": trigger})
    output = kubectl("apply", "-f", str(CONTROL / "desired-deployment.json"))
    (CONTROL / "repair-output.txt").write_text(output)
    current = deployment()
    if current is None or current["metadata"]["uid"] == original_uid:
        raise RuntimeError("New Deployment identity was not verified")
    check_unchanged_dependencies(service_uid, pvc_uid)
    save("deployment-after-repair.json", current)
    save("repair-result.json", {"at_utc": now().isoformat(),
         "deployment_recreated": True, "trigger": trigger})
    print(f"Deployment recreated. Trigger: {trigger}. Observer verification is separate.", flush=True)


# Wait for a valid observer failure signal before baseline repair
def wait_and_repair(uid, service_uid, pvc_uid, timeout=120):
    """Use only a fresh failure signal for this trial and this backup."""
    # Use this trial's actual fault request as the repair-signal cutoff.
    fault_at = parse_time(json.loads((CONTROL / "fault-requested.json").read_text())["at_utc"])
    metadata = json.loads((CONTROL / "backup-metadata.json").read_text())
    deadline = time.monotonic() + timeout
    # Wait within a bounded window for the required state.
    while time.monotonic() < deadline:
        state = remote_json(STATE_KEY, "state-latest.json")
        if repair_signal_valid(state, metadata, fault_at, now()):
            save("repair-trigger.json", {"received_at_utc": now().isoformat(), "state": state})
            restore(uid, service_uid, pvc_uid, "observer_first_failed_probe_via_s3")
            return
        time.sleep(2)
    raise RuntimeError("No valid observer failure received within 120 seconds. Inspect Deployment; no fallback repair or fault retry performed.")


# Reject stale signals or failures from another trial or backup.
def repair_signal_valid(state, metadata, fault_at, current):
    try:
        if state["trial_id"] != TRIAL_ID or state["ready"]["backup_sha256"] != metadata["backup_sha256"]:
            return False
        published = parse_time(state["published_at_utc"])
        failure = state["first_failure"]
        failed_at = parse_time(failure["finished_at_utc"])
        return (failure["event"] == "unhealthy" and fault_at <= failed_at <= current + timedelta(seconds=2)
                and -2 <= (current - published).total_seconds() <= 20)
    except (KeyError, TypeError, ValueError):
        return False


# Require fresh verification of the common starting dataset.
def check_seed_evidence():
    """Require the full seed verification copied into this new trial folder."""
    proof = json.loads((TRIAL / "seed-verification.json").read_text())
    if (proof.get("backup_sha256") != SEED_SHA256
            or proof.get("backup_records") != SEED_RECORDS
            or proof.get("application_records") != SEED_RECORDS
            or proof.get("backup_records_verified") is not True
            or proof.get("additional_records") != 0):
        raise RuntimeError("Starting-seed verification is missing or does not match the common seed")
    prepared = json.loads((TRIAL / "trial.json").read_text())
    if prepared.get("trial_id") != TRIAL_ID or prepared.get("approach") != APPROACH:
        raise RuntimeError("Prepared trial identity does not match controller arguments")
    if not parse_time(prepared["prepared_at_utc"]) <= parse_time(proof["checked_at_utc"]) <= now() + timedelta(seconds=2):
        raise RuntimeError("Seed proof predates this trial preparation or has a future timestamp")


# Watch ArgoCD recreate the Deployment without issuing a repair command.
def observe_reconciliation(uid, service_uid, pvc_uid, timeout=180):
    deadline = time.monotonic() + timeout
    replacement_seen = False
    with (CONTROL / "reconciliation-probes.jsonl").open("x") as journal:
        while time.monotonic() < deadline:
            check_unchanged_dependencies(service_uid, pvc_uid)
            current = deployment()
            observed_at = now().isoformat()
            app = application()
            row = {"at_utc": observed_at,
                   "deployment_uid": current["metadata"]["uid"] if current else None,
                   "ready_replicas": current.get("status", {}).get("readyReplicas", 0) if current else 0,
                   "sync": app.get("status", {}).get("sync", {}),
                   "health": app.get("status", {}).get("health", {})}
            journal.write(json.dumps(row) + "\n")
            journal.flush()
            if current and current["metadata"]["uid"] != uid:
                if not replacement_seen:
                    save("deployment-after-reconciliation.json", current)
                    save("deployment-recreated-observation.json", {
                        "observed_at_utc": observed_at,
                        "note": "API polling observation, not exact creation time or HTTP recovery."})
                    replacement_seen = True
                try:
                    validate_application(app)
                except RuntimeError:
                    pass
                else:
                    if current.get("status", {}).get("readyReplicas", 0) == 1:
                        save("argocd-after.json", app)
                        save("reconciliation-result.json", {
                            "outcome": "deployment_recreated_and_argocd_synced",
                            "at_utc": now().isoformat(), "imperative_repair_performed": False,
                            "note": "Observer HTTP/data verification is recorded separately."})
                        print("Deployment recreated and ArgoCD Synced/Healthy. No repair command was run by this script.", flush=True)
                        return
            time.sleep(2)
    save("reconciliation-result.json", {
        "outcome": "reconciliation_not_verified_within_observation_window",
        "at_utc": now().isoformat(), "deployment_recreation_seen": replacement_seen,
        "imperative_repair_performed": False})
    raise RuntimeError("Reconciliation was not verified within 180 seconds. Inspect Deployment; no automatic cleanup or fault retry performed.")


# Inject one guarded Deployment deletion and follow the chosen recovery method.
def inject_and_observe():
    def interrupted(signum, frame):
        raise RuntimeError("Controller interrupted; inspect Deployment state. No automatic repair performed.")
    signal.signal(signal.SIGTERM, interrupted)
    metadata = json.loads((CONTROL / "backup-metadata.json").read_text())
    due = validate_backup(metadata)
    # Use the checks and recovery behaviour for the selected approach.
    if APPROACH == "baseline":
        baseline_preflight()
    else:
        gitops_preflight()
    before = deployment()
    svc = service()
    pvc = data_claim()
    if (before is None or before["metadata"].get("deletionTimestamp")
            or before["spec"].get("replicas") != 1
            or before.get("status", {}).get("readyReplicas", 0) != 1
            or svc["spec"].get("selector") != GOOD_SELECTOR
            or pvc.get("status", {}).get("phase") != "Bound"):
        raise RuntimeError("Application dependencies are not ready; no fault injected")
    save("deployment-before.json", before)
    save("service-before.json", svc)
    save("pvc-before.json", pvc)
    state = remote_json(STATE_KEY, "state-before-fault.json")
    reason = ready_reason(state, metadata, now())
    if reason:
        raise RuntimeError("No fault injected: " + reason)
   # Check the schedule immediately before requesting the Deployment deletion.
    requested_at = now()
    lateness = (requested_at - due).total_seconds()
    if not 0 <= lateness <= 5:
        raise RuntimeError(f"Outside permitted fault deadline: {lateness:.3f}s; no fault injected")
    uid = before["metadata"]["uid"]
    save("fault-requested.json", {"at_utc": requested_at.isoformat(),
         "scheduled_at_utc": due.isoformat(), "lateness_seconds": lateness,
         "deployment_uid": uid, "command": "kubectl delete deployment/dr-test-app --cascade=foreground --wait=false"})
    output = kubectl("-n", "thesis-dr", "delete", "deployment/dr-test-app",
                     "--cascade=foreground", "--wait=false")
    (CONTROL / "delete-output.txt").write_text(output)
    if "dr-test-app" not in output:
        raise RuntimeError("Deployment delete response was unexpected; inspect, no retry")
    changed = deployment()
    save("deployment-after-delete-request.json", changed)
    if changed and changed["metadata"]["uid"] == uid and not changed["metadata"].get("deletionTimestamp"):
        raise RuntimeError("Original Deployment has no deletion timestamp; inspect, no retry")
    check_unchanged_dependencies(svc["metadata"]["uid"], pvc["metadata"]["uid"])
    save("fault-confirmed.json", {"response_received_at_utc": now().isoformat(),
         "original_deployment_uid": uid, "delete_response": output.strip(),
         "note": "Delete response confirms request acceptance, not exact pod loss or HTTP outage."})
    # Use the checks and recovery behaviour for the selected approach.
    if APPROACH == "baseline":
        print("Deployment deletion requested once; waiting for observer failure via S3.", flush=True)
        wait_and_repair(uid, svc["metadata"]["uid"], pvc["metadata"]["uid"])
    else:
        print("Deployment deletion requested once; watching ArgoCD without imperative repair.", flush=True)
        observe_reconciliation(uid, svc["metadata"]["uid"], pvc["metadata"]["uid"])


# Prepare the pinned manifest and wait for the backup and observer.
def arm():
    check_seed_evidence()
    CONTROL.mkdir(exist_ok=False)
    # Read the application manifest from the pinned Git revision.
    desired = command(["git", "-C", str(REPO), "show", REVISION + ":kubernetes/app.yaml"])
    (CONTROL / "desired.yaml").write_text(desired)
    rendered = kubectl("create", "--dry-run=client", "--validate=false", "-f", str(CONTROL / "desired.yaml"), "-o", "json")
    (CONTROL / "expected.json").write_text(rendered)
    sys.path.insert(0, str(REPO / "experiments"))
    
    from verify_configuration import objects
    resources = objects(rendered)
    services = [item for item in resources if item.get("kind") == "Service"]
    deployments = [item for item in resources if item.get("kind") == "Deployment"]
    if (len(services) != 1 or services[0]["metadata"]["name"] != "dr-test-app"
            or services[0]["metadata"].get("namespace") != "thesis-dr"
            or services[0]["spec"].get("selector") != GOOD_SELECTOR
            or len(deployments) != 1
            or deployments[0]["metadata"]["name"] != "dr-test-app"
            or deployments[0]["metadata"].get("namespace") != "thesis-dr"
            or deployments[0]["spec"].get("replicas") != 1):
        raise RuntimeError("Unexpected Service or Deployment in pinned manifest")
    save("desired-deployment.json", deployments[0])
    print("Controller armed: waiting for the backup and a ready observer. No fault injected yet.", flush=True)
    deadline = time.monotonic() + 1800
    metadata = None
    # Wait within a bounded window for the required state.
    while time.monotonic() < deadline:
        if metadata is None:
            metadata = remote_json(BACKUP_KEY, "backup-metadata.json")
        if metadata:
            due = validate_backup(metadata)
            if now() >= due:
                raise RuntimeError("Observer not armed before the fault deadline; no fault injected")
            state = remote_json(STATE_KEY, "state-when-armed.json")
            if ready_reason(state, metadata, now()) is None:
                # Hand the fixed deadline to the existing scheduler.
                arguments = [sys.executable, str(REPO / "experiments/run_scheduled_step.py"),
                             "--reference-json", str(CONTROL / "backup-metadata.json"),
                             "--time-field", "snapshot_finished_at_utc", "--delay", "300",
                             "--max-lateness", "5", "--output-dir", str(CONTROL / "schedule"),
                             "--execute", "--", sys.executable, str(Path(__file__).resolve()),
                             "--trial-id", TRIAL_ID, "--approach", APPROACH, "--inject"]
                result = subprocess.run(arguments)
                if result.returncode:
                    raise RuntimeError("Fault/reconciliation controller did not complete normally; inspect retained evidence")
                return
        time.sleep(2)
    raise RuntimeError("No complete prerequisites received within 30 minutes; no fault injected")


# Keep trial IDs safe for filenames, S3 keys and service names.
def configure(trial_id, approach):
    global TRIAL_ID, APPROACH, TRIAL, CONTROL, BACKUP_KEY, STATE_KEY
    if not re.fullmatch(re.escape(approach) + r"-deployment-deletion-1m-(?:pilot-[0-9]{2}|[0-9]{2,3})(?:-attempt[0-9]{2})?", trial_id):
        raise ValueError("Use baseline-deployment-deletion-1m-pilot-01 for a pilot, or ...-1m-01 for a formal run; use -attempt02 for a separately retained retry.")
    TRIAL_ID, APPROACH = trial_id, approach
    TRIAL = Path.home() / "recovery-evidence" / TRIAL_ID
    CONTROL = TRIAL / "fault-control"
    BACKUP_KEY = f"backups/{TRIAL_ID}/backup-metadata.json"
    STATE_KEY = f"backups/observer/{TRIAL_ID}/control-state.json"


# Select the trial and reserve a single controller execution.
def main():
    # Read command-line options for this operation.
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--trial-id", required=True)
    parser.add_argument("--approach", choices=("baseline", "gitops"), required=True)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--arm", action="store_true")
    mode.add_argument("--inject", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    try:
        configure(args.trial_id, args.approach)
    except ValueError as exc:
        parser.error(str(exc))
    # Default to preview so inspection cannot start a fault
    if not args.arm and not args.inject:
        print(f"PREVIEW: {TRIAL_ID}; approach={APPROACH}; seed={SEED_RECORDS}; fault=snapshot finish + 300s; maximum lateness=5s. No command run.")
        return 0
    # Claim the execution once. Never overwrite results or re-inject this trial.
    marker = TRIAL / ("controller-arm.started" if args.arm else "controller-inject.started")
    try:
        with marker.open("x") as file:
            file.write(now().isoformat() + "\n")
    except OSError as exc:
        print(f"STOP: cannot claim new controller execution: {exc}", file=sys.stderr)
        return 1
    try:
        if args.arm:
            arm()
        else:
            inject_and_observe()
        return 0
    except Exception as exc:
        print(f"STOP: {exc}", file=sys.stderr, flush=True)
        if CONTROL.is_dir():
            filename = "inject-error.json" if args.inject else "arm-error.json"
            if not (CONTROL / filename).exists():
                save(filename, {"at_utc": now().isoformat(), "error": str(exc)})
        return 1


if __name__ == "__main__":
    raise SystemExit(main())

