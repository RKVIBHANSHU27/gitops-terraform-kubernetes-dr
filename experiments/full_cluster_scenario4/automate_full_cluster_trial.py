#!/usr/bin/env python3
"""Coordinate ONE baseline or GitOps full-cluster trial on both hosts.

Run one --execute process per host, with the same fresh trial ID. Preview is
the default. This program prepares the existing pilot helpers, resets and
verifies the seed, starts the backup, observer, relay and writer, then watches
for the measurement. It NEVER requests cluster replacement, restores data after a fault,
finalizes evidence, or starts a second trial. The separate laptop control file
requests cluster replacement only after its own live readiness checks.

An interrupted attempt keeps its evidence. Give any retry a new attempt ID.
"""

import argparse
from datetime import datetime, timezone
import getpass
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time
from urllib.request import urlopen

from prepare_full_cluster_trial import plan, PATTERN


# Shared trial settings: both approaches use the same repository, S3 bucket, and app revision.
REPO = Path(__file__).resolve().parents[2]
BUCKET = "thesis-dr-backups-853377042744-eu-west-1"
REGION = "eu-west-1"
REVISION = "855a3412883f48306c9cdc10e1be07bf7ced99fa"
ARGO_DEPLOYMENTS = ("argocd-redis", "argocd-repo-server", "argocd-server",
                    "argocd-applicationset-controller", "argocd-dex-server",
                    "argocd-notifications-controller")
ARGO_CONTROLLER = "argocd-application-controller"


# S3 markers coordinate the old server and independent observer without SSH coupling.
def run(*args, capture=False):
    """Run one existing command and stop this role if it fails."""
    result = subprocess.run(args, cwd=REPO, check=True, text=True,
                            stdout=subprocess.PIPE if capture else None)
    return result.stdout.strip() if capture else None


def unit_active(trial, role):
    """Read the state of one trial-specific systemd service."""
    unit = f"thesis-{trial}-{role}.service"
    return subprocess.run(["systemctl", "is-active", "--quiet", unit],
                          check=False).returncode == 0


def s3_key(trial, phase):
    """Keep coordination markers separate from backup and archive objects."""
    return f"backups/observer/{trial}/automation/{phase}.json"


def require_fresh_attempt(trial, role):
    """Refuse old evidence, allowing the server's seed proof on the observer."""
    # The server owns all three prefixes; the observer only owns its prefix.
    prefixes = ((f"backups/{trial}/", f"backups/observer/{trial}/",
                 f"backups/before-reset/{trial}/") if role == "server"
                else (f"backups/observer/{trial}/",))
    # One existing object is enough to reject reuse of this formal ID.
    for prefix in prefixes:
        raw = run("aws", "s3api", "list-objects-v2", "--bucket", BUCKET,
                  "--prefix", prefix, "--max-keys", "1", "--region", REGION,
                  "--output", "json", capture=True)
        if json.loads(raw).get("KeyCount", 0):
            raise RuntimeError(f"S3 evidence already exists under {prefix}; use a fresh ID")


def publish(trial, phase, directory):
    """Write one local marker and publish it without replacing any S3 object."""
    # Exclusive local creation retains the time of the original handoff.
    path = directory / f"automation-{phase}.json"
    with path.open("x", encoding="utf-8") as stream:
        json.dump({"trial_id": trial, "phase": phase,
                   "at_utc": datetime.now(timezone.utc).isoformat()}, stream)
        stream.write("\n")
    # S3 also refuses a duplicate marker so a second process cannot re-arm.
    run("aws", "s3api", "put-object", "--bucket", BUCKET,
        "--key", s3_key(trial, phase), "--body", str(path),
        "--if-none-match", "*", "--region", REGION)


def wait_marker(trial, phase, directory, timeout=1800):
    """Accept only this trial's fresh marker from the other host."""
    target = directory / f"automation-{phase}.json"
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        # Download to a partial path until validation accepts the handoff.
        partial = Path(str(target) + ".partial")
        result = subprocess.run(
            ["aws", "s3api", "get-object", "--bucket", BUCKET,
             "--key", s3_key(trial, phase), "--region", REGION, str(partial)],
            stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
        if result.returncode == 0:
            # Compare ID, phase and time against this host's preparation.
            marker = json.loads(partial.read_text(encoding="utf-8"))
            prepared = json.loads((directory / "trial.json").read_text(encoding="utf-8"))
            when = datetime.fromisoformat(marker["at_utc"])
            started = datetime.fromisoformat(prepared["prepared_at_utc"])
            if (marker.get("trial_id") != trial or marker.get("phase") != phase
                    or when.tzinfo is None or when < started
                    or when > datetime.now(timezone.utc)):
                raise RuntimeError(f"Wrong, stale or future {phase} marker")
            partial.replace(target)
            return
        # An absent key means the other host has not reached this phase yet.
        if "NoSuchKey" not in result.stderr and "404" not in result.stderr:
            raise RuntimeError(f"Cannot read {phase} marker: {result.stderr.strip()}")
        time.sleep(2)
    raise RuntimeError(f"Timed out waiting for {phase}; preserve this attempt")


def check_seed(path, record):
    """Require both the frozen seed hash and complete record-count proof."""
    proof = json.loads(path.read_text(encoding="utf-8"))
    if not (proof.get("backup_sha256") == record["seed_sha256"]
            and proof.get("backup_records") == record["seed_records"]
            and proof.get("application_records") == record["seed_records"]
            and proof.get("additional_records") == 0
            and proof.get("backup_records_verified") is True):
        raise RuntimeError("The frozen trial seed was not verified")


# Readiness checks run before the writer and fault can start.
def live_observer_checks(seed_count):
    """Check the post-reset app route and monitoring before any writes."""
    # The discovery file supplies the current worker NodePort address.
    url = (Path.home() / "recovery-control/app-url.txt").read_text().strip()
    if not re.fullmatch(r"http://(?:[0-9]{1,3}\.){3}[0-9]{1,3}:30080", url):
        raise RuntimeError("Unexpected application URL")
    # Health and database status must agree with the verified initial seed.
    for endpoint, expected in (("/healthz", {"status": "ok"}),
                               ("/status", {"count": seed_count,
                                            "latest_id": seed_count})):
        with urlopen(url + endpoint, timeout=10) as response:
            if response.status != 200 or json.load(response) != expected:
                raise RuntimeError(f"Application {endpoint} does not match seed readiness")
    # Require Prometheus itself before checking its application and node targets.
    with urlopen("http://127.0.0.1:9090/-/ready", timeout=10) as response:
        if response.status != 200:
            raise RuntimeError("Prometheus is not ready")
    with urlopen("http://127.0.0.1:9090/api/v1/query?query=up", timeout=10) as response:
        rows = json.load(response)["data"]["result"]
    up = {row["metric"].get("job") for row in rows if row["value"][1] == "1"}
    if not {"prometheus", "application-health"} <= up:
        raise RuntimeError("Prometheus or application health target is down")
    # Both server and worker monitoring must be up before the fault.
    node_roles = {row["metric"].get("role") for row in rows
                  if row["metric"].get("job") == "node-resources"
                  and row["value"][1] == "1"}
    if not {"server", "worker"} <= node_roles:
        raise RuntimeError("A node monitoring target is down")
    # The external blackbox probe must see the same healthy endpoint.
    with urlopen("http://127.0.0.1:9090/api/v1/query?query=probe_success",
                 timeout=10) as response:
        probes = json.load(response)["data"]["result"]
    if not any(row["metric"].get("instance") == url + "/healthz"
               and row["value"][1] == "1" for row in probes):
        raise RuntimeError("The application blackbox probe is down")


def wait_replacement_monitoring(directory):
    """Verify fresh Prometheus scrapes from both replacement nodes."""
    # Wait for target discovery and Prometheus to observe the new cluster.
    # The observer timing file is already complete before this check runs.
    discovery = Path.home() / "thesis-monitoring/targets/nodes.json"
    deadline = time.monotonic() + 180
    last_error = "targets not ready"

    while time.monotonic() < deadline:
        try:
            # Bind each node role to its discovered EC2 ID and exporter address.
            groups = json.loads(discovery.read_text(encoding="utf-8"))
            expected = {
                group["labels"]["role"]: (
                    group["labels"]["ec2_instance_id"], group["targets"][0]
                )
                for group in groups
            }
            if set(expected) != {"server", "worker"} or len(groups) != 2:
                raise ValueError("Discovery does not identify two nodes")

            # Read active scrape targets rather than relying on an old `up` sample.
            with urlopen("http://127.0.0.1:9090/api/v1/targets?state=active",
                         timeout=10) as response:
                targets = json.load(response)["data"]["activeTargets"]

            # Require one healthy target with the discovered ID and address
            # for each replacement node.
            matched = {}
            for role, (instance_id, address) in expected.items():
                candidates = [
                    target for target in targets
                    if target["labels"].get("job") == "node-resources"
                    and target["labels"].get("role") == role
                    and target["labels"].get("ec2_instance_id") == instance_id
                    and target.get("scrapeUrl") == f"http://{address}/metrics"
                    and target.get("health") == "up"
                ]
                if len(candidates) != 1:
                    raise ValueError(f"{role} replacement target is not up")

                # Reject a scrape that was successful earlier but is now stale.
                scrape = datetime.fromisoformat(
                    candidates[0]["lastScrape"].replace("Z", "+00:00")
                )
                age = (datetime.now(timezone.utc) - scrape).total_seconds()
                if not 0 <= age <= 45:
                    raise ValueError(f"{role} scrape is not fresh")
                matched[role] = candidates[0]

            # Save the identities and target state for this trial's evidence.
            with (directory / "monitoring-after.json").open("x", encoding="utf-8") as out:
                json.dump(
                    {"checked_at_utc": datetime.now(timezone.utc).isoformat(),
                     "expected": expected, "targets": matched},
                    out, indent=2
                )
                out.write("\n")
            return
        except (OSError, ValueError, KeyError, IndexError) as exc:
            last_error = str(exc)
            time.sleep(5)

    raise RuntimeError(f"Replacement monitoring was not verified: {last_error}")


# Trial-specific systemd units keep long-running work independent of the shell.
def start_unit(trial, role, command):
    """Use the pilot's transient service names and leave logs in journald."""
    # Prevent two services from collecting overlapping evidence for one role.
    if unit_active(trial, role):
        raise RuntimeError(f"{role} unit already active; preserve this attempt")
    run("sudo", "-n", "systemd-run", "--unit", f"thesis-{trial}-{role}",
        "--uid=ubuntu", "--property=Type=exec", *command)
    # A launched process that immediately exits cannot be treated as ready.
    if not unit_active(trial, role):
        raise RuntimeError(f"{role} unit did not stay active; inspect its journal")


def wait_verified_backup(trial, directory, seed_count):
    """Read the root-owned backup metadata only after its service finishes."""
    deadline = time.monotonic() + 900
    metadata = directory / "backup/backup-metadata.json"
    while time.monotonic() < deadline:
        # The backup service may still be taking or verifying its snapshot.
        if unit_active(trial, "backup"):
            time.sleep(2)
            continue
        # backup-data.sh creates backup/ as root:root 700. Do not call
        # Path.exists or read_text here as the ubuntu coordinator.
        try:
            record = json.loads(run("sudo", "-n", "cat", str(metadata), capture=True))
        except subprocess.CalledProcessError as exc:
            raise RuntimeError("Backup unit stopped without readable metadata") from exc
        # Require the correct S3 version, extra workload writes and both checks.
        if (record.get("backup_uri") !=
                f"s3://{BUCKET}/backups/{trial}/records-backup.sqlite3"
                or record.get("backup_records", 0) <= seed_count
                or record.get("sqlite_integrity_verified") is not True
                or record.get("s3_download_verified") is not True
                or not record.get("s3_version_id")):
            raise RuntimeError("Trial backup metadata did not verify")
        return
    raise RuntimeError("Backup metadata did not arrive; preserve this attempt")


# Only the GitOps arm reactivates Argo CD; it must use the pinned source revision.
def pinned_gitops_application(app):
    """Require the same immutable application source and destination as baseline."""
    spec = app.get("spec", {})
    source = spec.get("source", {})
    if (source.get("targetRevision") != REVISION
            or source.get("repoURL") !=
            "https://github.com/RKVIBHANSHU27/gitops-terraform-kubernetes-dr.git"
            or source.get("path") != "kubernetes"
            or source.get("directory", {}).get("include") != "app.yaml"
            or spec.get("destination") != {"server": "https://kubernetes.default.svc",
                                           "namespace": "thesis-dr"}):
        raise RuntimeError("GitOps Application source or destination differs from protocol")


def gitops_ready():
    """Read live ArgoCD state; require the pinned app and seven ready controllers."""
    kube = ("sudo", "-n", "k3s", "kubectl", "-n", "argocd")
    app = json.loads(run(*kube, "get", "application/dr-test-app", "-o", "json",
                         capture=True))
    pinned_gitops_application(app)

    # Check automated self-healing and the controller's current sync result.
    policy = app["spec"].get("syncPolicy", {}).get("automated", {})
    status = app.get("status", {})
    if (policy.get("enabled") is not True or policy.get("selfHeal") is not True
            or policy.get("prune") is not False
            or status.get("sync", {}).get("status") != "Synced"
            or status.get("sync", {}).get("revision") != REVISION
            or status.get("health", {}).get("status") != "Healthy"
            or app.get("operation")
            or status.get("operationState", {}).get("phase") in ("Running", "Terminating")
            or any(c.get("type", "").endswith("Error")
                   for c in status.get("conditions", []))):
        raise RuntimeError("GitOps Application is not Synced and Healthy at pinned revision")

    # Require exactly one desired and one ready replica for each component.
    resources = json.loads(run(*kube, "get", "deployments,statefulsets", "-o", "json",
                               capture=True))
    controllers = {item["metadata"]["name"]: item for item in resources["items"]}
    for name in (*ARGO_DEPLOYMENTS, ARGO_CONTROLLER):
        item = controllers.get(name)
        if (item is None or item.get("spec", {}).get("replicas", 1) != 1
                or item.get("status", {}).get("readyReplicas", 0) != 1
                or item.get("status", {}).get("observedGeneration", 0)
                < item["metadata"].get("generation", 1)):
            raise RuntimeError(f"ArgoCD controller is not ready: {name}")
    return app, resources


def enable_gitops(directory):
    """Restore the pinned ArgoCD configuration after the dataset reset."""
    activation = directory / "gitops-activation"
    activation.mkdir(exist_ok=False)
    (activation / "started-at.txt").write_text(datetime.now(timezone.utc).isoformat() + "\n")
    kube = ("sudo", "-n", "k3s", "kubectl", "-n", "argocd")

    # Preserve the disabled state created by reset before changing the policy.
    app = json.loads(run(*kube, "get", "application/dr-test-app", "-o", "json",
                         capture=True))
    pinned_gitops_application(app)
    policy = app["spec"].get("syncPolicy", {}).get("automated", {})
    if policy.get("enabled") is not False or policy.get("selfHeal") is not False:
        raise RuntimeError("ArgoCD was not disabled after the seed reset")
    (activation / "application-before.json").write_text(json.dumps(app, indent=2) + "\n")
    resources = json.loads(run(*kube, "get", "deployments,statefulsets,pods",
                               "-o", "json", capture=True))
    (activation / "controllers-before.json").write_text(
        json.dumps(resources, indent=2) + "\n")
    controllers = {item["metadata"]["name"]: item for item in resources["items"]
                   if item["kind"] in ("Deployment", "StatefulSet")}
    names = set(ARGO_DEPLOYMENTS) | {ARGO_CONTROLLER}
    if (not names <= controllers.keys()
            or any(item["kind"] == "Pod" for item in resources["items"])
            or any(item.get("spec", {}).get("replicas", 1) != 0
                   for item in controllers.values())):
        raise RuntimeError("ArgoCD controllers must be stopped before activation")

    # Use the existing repository credential; enable self-heal without pruning.
    run(*kube, "get", "secret/thesis-repo", "-o", "name")
    patch = json.dumps({"spec": {"syncPolicy": {"automated": {
        "enabled": True, "prune": False, "selfHeal": True}}}})
    run(*kube, "patch", "application/dr-test-app", "--type=merge", "-p", patch)
    for name in ARGO_DEPLOYMENTS:
        run(*kube, "scale", f"deployment/{name}", "--replicas=1")
    run(*kube, "scale", f"statefulset/{ARGO_CONTROLLER}", "--replicas=1")

    # Gate writer handoff on a live Synced/Healthy application and all pods.
    deadline = time.monotonic() + 300
    last_error = "ArgoCD has not become ready"
    while time.monotonic() < deadline:
        try:
            app, resources = gitops_ready()
        except (RuntimeError, subprocess.CalledProcessError) as exc:
            last_error = str(exc)
            time.sleep(2)
            continue
        (activation / "application-after.json").write_text(json.dumps(app, indent=2) + "\n")
        (activation / "controllers-after.json").write_text(
            json.dumps(resources, indent=2) + "\n")
        (activation / "completed-at.txt").write_text(datetime.now(timezone.utc).isoformat() + "\n")
        print("GitOps Synced/Healthy with seven ready controllers.", flush=True)
        return
    raise RuntimeError(f"ArgoCD did not become ready in five minutes: {last_error}")


def prepare_old_cluster():
    """Restore the same stopped GitOps and monitoring precondition for each run."""
    kube = ("sudo", "-n", "k3s", "kubectl")
    run(*kube, "apply", "-f", "monitoring/node-exporter.yaml")
    run(*kube, "-n", "monitoring", "rollout", "status", "daemonset/node-exporter",
        "--timeout=180s")
    namespace = run(*kube, "get", "namespace", "argocd", "--ignore-not-found",
                    "-o", "name", capture=True)
    if not namespace:
        run("sudo", "-n", "bash", "scripts/install-argocd.sh")
    existing = run(*kube, "-n", "argocd", "get", "secret/thesis-repo",
                   "--ignore-not-found", "-o", "name", capture=True)
    if existing:
        run("sudo", "-n", "bash", "scripts/prepare-argocd-repo.sh")
    else:
        control = Path.home() / "recovery-control"
        control.mkdir(mode=0o700, exist_ok=True)
        os.chmod(control, 0o700)
        token_file = control / ".pretrial-repo-token"
        token = getpass.getpass("Repository read token for pretrial Argo CD setup: ")
        if not token or any(c.isspace() for c in token):
            raise RuntimeError("Invalid repository token")
        fd = os.open(token_file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as out:
                out.write(token)
            token = None
            run("sudo", "-n", "bash", "scripts/prepare-argocd-repo.sh", str(token_file))
        finally:
            token = None
            token_file.unlink(missing_ok=True)
    name = run(*kube, "-n", "argocd", "get", "application/dr-test-app",
               "--ignore-not-found", "-o", "name", capture=True)
    if name:
        pinned_gitops_application(json.loads(run(*kube, "-n", "argocd", "get",
                                              "application/dr-test-app", "-o", "json", capture=True)))
    else:
        app = json.loads(run(*kube, "create", "--dry-run=client", "-f",
                             "argocd/application.yaml", "-o", "json", capture=True))
        pinned_gitops_application(app)
        app["spec"]["syncPolicy"]["automated"].update(enabled=False, selfHeal=False)
        subprocess.run([*kube, "create", "-f", "-"], input=json.dumps(app),
                       text=True, check=True, cwd=REPO)
    patch = json.dumps({"spec": {"syncPolicy": {"automated": {
        "enabled": False, "selfHeal": False, "prune": False}}}})
    run(*kube, "-n", "argocd", "patch", "application/dr-test-app", "--type=merge", "-p", patch)
    run(*kube, "-n", "argocd", "scale", "deployment", "--all", "--replicas=0")
    run(*kube, "-n", "argocd", "scale", "statefulset", "--all", "--replicas=0")
    for _ in range(90):
        if not run(*kube, "-n", "argocd", "get", "pods", "-o", "name", capture=True):
            return
        time.sleep(2)
    raise RuntimeError("Argo CD pods remained after stop; preserve this attempt")



# Each host prepares only its own files from the shared trial metadata.
def prepare_files(trial, role, manifest, directory):
    """Render immutable trial helpers from templates after all gates passed."""
    run(sys.executable, "experiments/full_cluster_scenario4/prepare_full_cluster_trial.py",
        "--trial-id", trial, "--role", role, "--seed-manifest", str(manifest),
        "--output-dir", str(directory), "--prepare")


# Old server: reset, verify, take the snapshot, and archive evidence before deletion.
def server(trial, manifest):
    # Check the target host and unused ID before the reset can modify data.
    if not Path("/etc/rancher/k3s/k3s.yaml").is_file():
        raise RuntimeError("Run the server role on the k3s server")
    directory = Path.home() / "recovery-evidence" / trial
    if directory.exists():
        raise RuntimeError(f"Existing attempt: {directory}")
    require_fresh_attempt(trial, "server")
    record = plan(trial, "server", manifest)
    prepare_files(trial, "server", manifest, directory)
    prepare_old_cluster()

    # The existing reset backs up current data and verifies the selected frozen seed.
    run("bash", "scripts/reset_full_cluster_dataset.sh", trial, "--execute")
    proof = directory / "seed-verification.json"
    check_seed(proof, record)
    # Reset stops ArgoCD. GitOps runs restore and verify it before handoff;
    # baseline runs retain the stopped-controller condition.
    if trial.startswith("gitops-"):
        enable_gitops(directory)
    # Publishing this seed proof releases the observer to start its services.
    run("aws", "s3api", "put-object", "--bucket", BUCKET,
        "--key", f"backups/{trial}/seed-verification.json",
        "--body", str(proof), "--if-none-match", "*", "--region", REGION)
    print("Seed verified; waiting for the observer services.", flush=True)

    # Arm the backup helper before the writer supplies its start timestamp.
    wait_marker(trial, "observer-started", directory)
    start_unit(trial, "backup", ("/bin/bash", str(directory / "wait-and-backup.sh")))
    publish(trial, "server-armed", directory)
    print("Backup service armed; observer may start the writer.", flush=True)

    # The backup helper schedules its snapshot 60 s after writer start.
    # The old server disappears during replacement. Preserve its full evidence first.
    wait_verified_backup(trial, directory, record["seed_records"])
    # New nodes need this exact committed source even when private Git is unreachable.
    archive = directory / "repository.tar.gz"
    run("git", "archive", "--format=tar.gz", "--output", str(archive), "HEAD")
    with archive.open("rb") as stream:
        archive_hash = hashlib.file_digest(stream, "sha256").hexdigest()
    (directory / "repository-archive.json").write_text(json.dumps({
        "code_revision": record["code_revision"], "sha256": archive_hash,
        "s3_uri": f"s3://{BUCKET}/backups/{trial}/recovery-prerequisite/repository.tar.gz"
    }, indent=2) + "\n")
    run("aws", "s3api", "put-object", "--bucket", BUCKET,
        "--key", f"backups/{trial}/recovery-prerequisite/repository.tar.gz",
        "--body", str(archive), "--if-none-match", "*", "--region", REGION)
    archive.unlink()
    # Fresh nodes fetch this committed entry point before extracting the repo.
    run("aws", "s3api", "put-object", "--bucket", BUCKET,
        "--key", f"backups/{trial}/recovery-prerequisite/start_fresh_node.sh",
        "--body", str(REPO / "experiments/full_cluster_scenario4/start_fresh_node.sh"),
        "--if-none-match", "*", "--region", REGION)
    # Publish archive readiness only after the S3 copy has completed.
    run("sudo", "-n", "aws", "s3", "cp", str(directory) + "/",
        f"s3://{BUCKET}/backups/{trial}/server-evidence/", "--recursive",
        "--region", REGION, "--only-show-errors")
    publish(trial, "server-archive-ready", directory)
    print("Backup verified. Check live observer status, then run the"
          " separate laptop control file before the fault deadline.", flush=True)


# Independent observer: start probes and writes, then retain recovery measurements.
def observer(trial, manifest, finish_on_recovery=False):
    # Keep the observer role off the k3s server and use a fresh trial ID.
    if Path("/etc/rancher/k3s/k3s.yaml").exists():
        raise RuntimeError("Run the observer role on the independent observer")
    directory = Path.home() / "recovery-evidence" / trial
    if directory.exists():
        raise RuntimeError(f"Existing attempt: {directory}")
    require_fresh_attempt(trial, "observer")
    record = plan(trial, "observer", manifest)
    prepare_files(trial, "observer", manifest, directory)

    # The server publishes its complete seed proof before observer services.
    print("Waiting for the server's seed proof.", flush=True)
    proof = directory / "seed-verification.json"
    deadline = time.monotonic() + 1800
    while time.monotonic() < deadline:
        # A missing seed proof is normal while the server is still resetting.
        partial = Path(str(proof) + ".partial")
        result = subprocess.run(
            ["aws", "s3api", "get-object", "--bucket", BUCKET,
             "--key", f"backups/{trial}/seed-verification.json",
             "--region", REGION, str(partial)],
            stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
        if result.returncode == 0:
            # Only an exact seed proof may replace the temporary download.
            check_seed(partial, record)
            partial.replace(proof)
            break
        if "NoSuchKey" not in result.stderr and "404" not in result.stderr:
            raise RuntimeError(f"Seed proof lookup failed: {result.stderr.strip()}")
        time.sleep(2)
    else:
        raise RuntimeError("Seed proof timed out; no writer was started")

    # Start the independent measurement and readiness relay before writes.
    if run("timedatectl", "show", "--property=NTPSynchronized", "--value",
           capture=True) != "yes":
        raise RuntimeError("Observer clock is not synchronized")
    live_observer_checks(record["seed_records"])
    start_unit(trial, "observer", ("/bin/bash", str(directory / "wait-and-measure.sh")))
    start_unit(trial, "relay", ("/usr/bin/python3", "-u", str(directory / "relay-status.py")))
    # The server arms backup only after both observer services are running.
    publish(trial, "observer-started", directory)
    wait_marker(trial, "server-armed", directory)
    if not unit_active(trial, "observer") or not unit_active(trial, "relay"):
        raise RuntimeError("Observer or relay stopped before writer start")
    # Writer start defines the reference time for the 60-second backup delay.
    run("bash", str(directory / "start-writer.sh"))
    print("Writer started. Wait for verified backup and live readiness before"
          " the laptop cluster replacement step.", flush=True)

    # Give one screenshot cue and report the result without changing recovery.
    deadline = time.monotonic() + 4200
    announced = False
    while time.monotonic() < deadline:
        # Measurement owns the recovery outcome; the coordinator only reports it.
        timing = directory / "measurement/timing.json"
        if timing.exists():
            outcome = json.loads(timing.read_text(encoding="utf-8")).get("outcome")
            # Check replacement-node monitoring after RTO is recorded.
            if outcome == "recovered":
                wait_replacement_monitoring(directory)
            if outcome == "recovered" and finish_on_recovery:
                run(sys.executable, "experiments/full_cluster_scenario4/complete_full_cluster_trial.py",
                    "observer", "--trial-id", trial, "--evidence-dir", str(directory), "--execute")
                print("Recovered; observer checks and archive completed.", flush=True)
            else:
                print(f"Measurement finished: {outcome}. Complete the pilot-style"
                      " post-recovery checks and archive evidence.", flush=True)
            return
        # Give the screenshot cue once, after live health and writer readiness.
        state = directory / "control-state.json"
        if not announced and state.exists():
            try:
                current = json.loads(state.read_text(encoding="utf-8"))
            except json.JSONDecodeError:
                current = {}
            if (current.get("ready") and current.get("writer_active")
                    and current.get("last_probe", {}).get("event") == "healthy"
                    and not current.get("first_failure")):
                print("PRE-FAULT SCREENSHOT CUE: capture the healthy observer"
                      " and server state in your report document.", flush=True)
                announced = True
        if not unit_active(trial, "observer") or not unit_active(trial, "relay"):
            raise RuntimeError("Observer or relay stopped before a measurement result")
        time.sleep(2)
    raise RuntimeError("No measurement result; preserve this attempt")


# Preview is the default; each host must opt into the execution phase.
def main():
    # Preview is safe by default; --execute is required separately on each host.
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--trial-id", required=True)
    parser.add_argument("--seed-manifest", required=True, type=Path)
    parser.add_argument("--role", choices=("server", "observer"), required=True)
    parser.add_argument("--execute", action="store_true")
    parser.add_argument("--finish-on-recovery", action="store_true",
                        help="Finish and archive observer evidence after a recovered measurement")
    args = parser.parse_args()
    if not PATTERN.fullmatch(args.trial_id):
        parser.error("Invalid full-cluster trial ID")
    if args.finish_on_recovery and args.role != "observer":
        parser.error("Only the observer can finish observer evidence")
    plan(args.trial_id, args.role, args.seed_manifest)
    if not args.execute:
        print(f"PREVIEW: {args.role} for {args.trial_id}; nothing started.")
        print("Server: prepare -> reset/verify seed -> GitOps activation if selected -> arm 60 s backup.")
        print("Observer: verify seed -> start observer/relay -> start writer.")
        print("Laptop: separate control file requests ONE cluster replacement after readiness.")
        return 0
    # Leave all evidence intact on failure so a retry uses a new attempt ID.
    try:
        if args.role == "server":
            server(args.trial_id, args.seed_manifest)
        else:
            observer(args.trial_id, args.seed_manifest, args.finish_on_recovery)
        return 0
    except (OSError, ValueError, KeyError, RuntimeError,
            subprocess.CalledProcessError) as exc:
        print(f"STOP: {exc}. Preserve this attempt; never rerun the same ID.",
              file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
