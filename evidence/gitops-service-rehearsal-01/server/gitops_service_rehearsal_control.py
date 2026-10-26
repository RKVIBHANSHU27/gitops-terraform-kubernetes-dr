"""GitOps Service-selector rehearsal; preview by default.

Run as ubuntu on the k3s server. Injects one guarded selector change after
backup/readiness checks, then only reads Kubernetes while ArgoCD reconciles.
No imperative repair or automatic retry is performed. If observation fails,
retain the evidence and inspect the Service before any manual cleanup.
This is a rehearsal controller, not a general formal-trial runner.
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
TRIAL_ID = "gitops-service-rehearsal-01"
TRIAL = Path("/home/ubuntu/recovery-evidence") / TRIAL_ID
CONTROL = TRIAL / "fault-control"
REVISION = "855a3412883f48306c9cdc10e1be07bf7ced99fa"
BUCKET = "thesis-dr-backups-853377042744-eu-west-1"
BACKUP_KEY = f"backups/{TRIAL_ID}/backup-metadata.json"
STATE_KEY = f"backups/observer/{TRIAL_ID}/control-state.json"
GOOD_SELECTOR = {"app": "dr-test-app"}
FAULT_SELECTOR = {"app": "dr-test-app-rehearsal-fault"}
KUBE = ["sudo", "-n", "k3s", "kubectl", "--request-timeout=15s"]


def now():
    return datetime.now(timezone.utc)


def parse_time(value):
    value = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if value.tzinfo is None:
        raise ValueError("Timezone is missing")
    return value.astimezone(timezone.utc)


def save(name, value):
    with (CONTROL / name).open("x", encoding="utf-8") as file:
        json.dump(value, file, indent=2)
        file.write("\n")


def command(arguments, timeout=30):
    result = subprocess.run(arguments, capture_output=True, text=True, timeout=timeout)
    if result.returncode:
        raise RuntimeError(f"Command failed ({result.returncode}): {result.stderr.strip()}")
    return result.stdout


def kubectl(*arguments):
    return command(KUBE + list(arguments))


def remote_json(key, filename):
    # Unique trial keys, with S3 version metadata retained at each critical step.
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


def validate_backup(metadata):
    expected_uri = f"s3://{BUCKET}/backups/{TRIAL_ID}/records-backup.sqlite3"
    if metadata.get("backup_uri") != expected_uri:
        raise ValueError("Unexpected backup URI")
    if not re.fullmatch(r"[0-9a-f]{64}", metadata.get("backup_sha256", "")):
        raise ValueError("Invalid backup SHA-256")
    if metadata.get("sqlite_integrity_verified") is not True or metadata.get("s3_download_verified") is not True:
        raise ValueError("Backup verification is incomplete")
    if not metadata.get("s3_version_id") or metadata.get("backup_records", 0) < 1_000_569:
        raise ValueError("Backup version or record count is unexpected")
    return parse_time(metadata["snapshot_finished_at_utc"]) + timedelta(seconds=300)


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


def service():
    return json.loads(kubectl("-n", "thesis-dr", "get", "service", "dr-test-app", "-o", "json"))


def application():
    return json.loads(kubectl("-n", "argocd", "get", "application", "dr-test-app", "-o", "json"))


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


def gitops_preflight():
    if command(["timedatectl", "show", "--property=NTPSynchronized", "--value"]).strip() != "yes":
        raise RuntimeError("Server clock is not synchronized")
    app = application()
    save("argocd-before.json", app)
    validate_application(app)
    resources = json.loads(kubectl("-n", "argocd", "get", "deployments,statefulsets", "-o", "json"))
    save("argocd-resources-before.json", resources)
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


def observe_reconciliation(uid, timeout=180):
    deadline = time.monotonic() + timeout
    selector_seen = False
    with (CONTROL / "reconciliation-probes.jsonl").open("x") as journal:
        while time.monotonic() < deadline:
            current = service()
            observed_at = now().isoformat()
            if current["metadata"]["uid"] != uid:
                raise RuntimeError("Service identity changed; observation stopped")
            selector = current["spec"].get("selector")
            app = application()
            row = {"at_utc": observed_at, "selector": selector,
                   "sync": app.get("status", {}).get("sync", {}),
                   "health": app.get("status", {}).get("health", {})}
            journal.write(json.dumps(row) + "\n")
            journal.flush()
            if selector == GOOD_SELECTOR:
                if not selector_seen:
                    save("service-after-reconciliation.json", current)
                    save("selector-restored-observation.json", {
                        "observed_at_utc": observed_at,
                        "note": "API polling observation, not exact repair time or HTTP recovery."})
                    selector_seen = True
                try:
                    validate_application(app)
                except RuntimeError:
                    pass
                else:
                    save("argocd-after.json", app)
                    save("reconciliation-result.json", {
                        "outcome": "selector_restored_and_argocd_synced",
                        "at_utc": now().isoformat(), "imperative_repair_performed": False,
                        "note": "Observer HTTP/data verification is recorded separately."})
                    print("Selector restored and ArgoCD Synced/Healthy. No repair command was run by this script.", flush=True)
                    return
            time.sleep(2)
    save("reconciliation-result.json", {
        "outcome": "reconciliation_not_verified_within_observation_window",
        "at_utc": now().isoformat(), "selector_restoration_seen": selector_seen,
        "imperative_repair_performed": False})
    raise RuntimeError("Reconciliation was not verified within 180 seconds. Inspect the Service; no automatic cleanup or fault retry performed.")


def inject_and_observe():
    def interrupted(signum, frame):
        raise RuntimeError("Controller interrupted; inspect Service state. No automatic repair performed.")
    signal.signal(signal.SIGTERM, interrupted)
    metadata = json.loads((CONTROL / "backup-metadata.json").read_text())
    due = validate_backup(metadata)
    gitops_preflight()
    before = service()
    if before["spec"].get("selector") != GOOD_SELECTOR:
        raise RuntimeError("Service selector was already changed; no fault injected")
    save("service-before.json", before)
    state = remote_json(STATE_KEY, "state-before-fault.json")
    reason = ready_reason(state, metadata, now())
    if reason:
        raise RuntimeError("No fault injected: " + reason)
    requested_at = now()
    lateness = (requested_at - due).total_seconds()
    if not 0 <= lateness <= 5:
        raise RuntimeError(f"Outside permitted fault deadline: {lateness:.3f}s; no fault injected")
    uid = before["metadata"]["uid"]
    patch = [
        {"op": "test", "path": "/metadata/uid", "value": uid},
        {"op": "test", "path": "/spec/selector", "value": GOOD_SELECTOR},
        {"op": "replace", "path": "/spec/selector", "value": FAULT_SELECTOR},
    ]
    save("fault-requested.json", {"at_utc": requested_at.isoformat(),
         "scheduled_at_utc": due.isoformat(), "lateness_seconds": lateness, "patch": patch})
    changed = json.loads(kubectl("-n", "thesis-dr", "patch", "service", "dr-test-app",
                                "--type=json", "-p", json.dumps(patch), "-o", "json"))
    save("service-after-fault.json", changed)
    if changed["metadata"]["uid"] != uid or changed["spec"].get("selector") != FAULT_SELECTOR:
        raise RuntimeError("Fault selector was not confirmed; no fault retry performed")
    save("fault-confirmed.json", {"response_received_at_utc": now().isoformat(),
         "note": "API patch response confirmed the wrong selector; this is not proof of an HTTP outage."})
    print("Service selector changed once. Watching for ArgoCD reconciliation; no imperative repair will run.", flush=True)
    observe_reconciliation(uid)


def arm():
    CONTROL.mkdir(exist_ok=False)
    desired = command(["git", "-C", str(REPO), "show", REVISION + ":kubernetes/app.yaml"])
    (CONTROL / "desired.yaml").write_text(desired)
    rendered = kubectl("create", "--dry-run=client", "--validate=false", "-f", str(CONTROL / "desired.yaml"), "-o", "json")
    (CONTROL / "expected.json").write_text(rendered)
    sys.path.insert(0, str(REPO / "experiments"))
    from verify_configuration import objects
    services = [item for item in objects(rendered) if item.get("kind") == "Service"]
    if len(services) != 1 or services[0]["metadata"]["name"] != "dr-test-app" or services[0]["metadata"].get("namespace") != "thesis-dr" or services[0]["spec"].get("selector") != GOOD_SELECTOR:
        raise RuntimeError("Unexpected Service in pinned manifest")
    save("desired-service.json", services[0])
    print("Controller armed: waiting for the backup and a ready observer. No fault injected yet.", flush=True)
    deadline = time.monotonic() + 1800
    metadata = None
    while time.monotonic() < deadline:
        if metadata is None:
            metadata = remote_json(BACKUP_KEY, "backup-metadata.json")
        if metadata:
            due = validate_backup(metadata)
            if now() >= due:
                raise RuntimeError("Observer not armed before the fault deadline; no fault injected")
            state = remote_json(STATE_KEY, "state-when-armed.json")
            if ready_reason(state, metadata, now()) is None:
                arguments = [sys.executable, str(REPO / "experiments/run_scheduled_step.py"),
                             "--reference-json", str(CONTROL / "backup-metadata.json"),
                             "--time-field", "snapshot_finished_at_utc", "--delay", "300",
                             "--max-lateness", "5", "--output-dir", str(CONTROL / "schedule"),
                             "--execute", "--", sys.executable, str(Path(__file__).resolve()), "--inject"]
                result = subprocess.run(arguments)
                if result.returncode:
                    raise RuntimeError("Fault/reconciliation controller did not complete normally; inspect retained evidence")
                return
        time.sleep(2)
    raise RuntimeError("No complete prerequisites received within 30 minutes; no fault injected")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--arm", action="store_true")
    mode.add_argument("--inject", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if not args.arm and not args.inject:
        print("PREVIEW: gitops-service-rehearsal-01 only. Change Service selector once at snapshot finish + 300s; observe ArgoCD repair without applying a repair command. No command run.")
        return 0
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
