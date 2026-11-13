#!/usr/bin/env python3
"""Run replacement-node recovery after the repo is restored.

The first download of the committed repository archive remains an operator
action because this file does not exist on a fresh node until that download.
Credentials are entered at the terminal and are never command arguments.
"""

import argparse
from contextlib import contextmanager
import getpass
import hmac
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time

from prepare_full_cluster_trial import BUCKET, PATTERN

REGION = "eu-west-1"
REPO = Path(__file__).resolve().parents[2]
GHCR_OBJECT = "backups/gitops-cluster-1m-pilot-03/recovery-prerequisite/ghcr-pull.enc"


# Read secrets at the terminal before the step recorder starts its output pipe.
# OpenSSL receives only a protected file path; the file never enters evidence.
@contextmanager
def passphrase_file(control, purpose, confirm=False):
    if not sys.stdin.isatty():
        raise RuntimeError("An interactive terminal is required for passphrases")
    secret = getpass.getpass(f"{purpose} passphrase: ")
    if not secret:
        raise ValueError("An empty passphrase is not allowed")
    if confirm and not hmac.compare_digest(
            secret, getpass.getpass(f"Confirm {purpose} passphrase: ")):
        raise ValueError("Passphrases did not match")
    path = control / f".{purpose}-passphrase"
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            stream.write(secret + "\n")
        secret = None
        yield path
    finally:
        secret = None
        path.unlink(missing_ok=True)


# Use the existing recorder for every recovery action. A duplicate stage stops
# rather than overwriting the history of an interrupted attempt.
def step(evidence, name, *command):
    subprocess.run([
        sys.executable, str(REPO / "experiments/full_cluster_scenario4/complete_full_cluster_trial.py"),
        "step", "--evidence-dir", str(evidence), "--name", name, "--execute",
        "--", *map(str, command),
    ], cwd=REPO, check=True)


def download(evidence, name, key, destination):
    if destination.exists():
        raise RuntimeError(f"Existing prerequisite: {destination}")
    step(evidence, name, "aws", "s3", "cp", f"s3://{BUCKET}/{key}",
         destination, "--region", REGION, "--only-show-errors")


def require_clean_node(role, phase):
    if phase == "install":
        if subprocess.run(["sh", "-c", "command -v k3s >/dev/null"], check=False).returncode == 0:
            raise RuntimeError("k3s is already installed; preserve this attempt")
    if role == "server" and phase != "install" and not Path("/etc/rancher/k3s/k3s.yaml").exists():
        raise RuntimeError("The new k3s server has not been installed")


# The new server installs the pinned k3s release, then publishes an encrypted
# *new* join token. The parent reads and confirms its passphrase at the terminal.
def server_install(trial, evidence, control):
    step(evidence, "k3s-server", "sudo", "-n", "bash", REPO / "scripts/install-k3s-server.sh")
    token = control / "join-token.enc"
    if token.exists():
        raise RuntimeError("Encrypted join token already exists")
    with passphrase_file(control, "join-token", confirm=True) as password:
        step(evidence, "encrypt-new-token", "sudo", "-n", "openssl", "enc", "-aes-256-cbc",
             "-pbkdf2", "-salt", "-in", "/var/lib/rancher/k3s/server/agent-token",
             "-out", token, "-pass", f"file:{password}")
    step(evidence, "secure-new-token", "sudo", "-n", "chown", "ubuntu:ubuntu", token)
    os.chmod(token, 0o600)
    step(evidence, "publish-new-token", "aws", "s3api", "put-object", "--bucket", BUCKET,
         "--key", f"backups/{trial}/recovery-prerequisite/join-token.enc", "--body", token,
         "--if-none-match", "*", "--region", REGION)


# The new worker fetches only the encrypted token. Its passphrase is entered
# at the terminal, and the temporary cleartext is removed even after failure.
def worker_install(trial, evidence, control, server_ip):
    encrypted = control / "join-token.enc"
    download(evidence, "fetch-new-token", f"backups/{trial}/recovery-prerequisite/join-token.enc", encrypted)
    cleartext = Path("/root/thesis-join-token")
    try:
        with passphrase_file(control, "join-token") as password:
            step(evidence, "decrypt-new-token", "sudo", "-n", "openssl", "enc", "-d",
                 "-aes-256-cbc", "-pbkdf2", "-in", encrypted, "-out", cleartext,
                 "-pass", f"file:{password}")
        step(evidence, "k3s-worker", "sudo", "-n", "bash", REPO / "scripts/install-k3s-worker.sh",
             server_ip, cleartext)
    finally:
        subprocess.run(["sudo", "-n", "rm", "-f", str(cleartext)], check=True)
    step(evidence, "archive-worker-steps", "aws", "s3", "cp", str(evidence) + "/",
         f"s3://{BUCKET}/backups/{trial}/worker-steps/", "--recursive", "--region", REGION,
         "--only-show-errors")


# Both approaches wait for the same replacement nodes and decrypt the same
# container-pull configuration. GitOps then installs Argo CD and its private
# repository access before invoking the existing approach-specific recovery.
def server_recover(trial, evidence, control):
    step(evidence, "nodes-ready", "sudo", "-n", "k3s", "kubectl", "wait",
         "--for=condition=Ready", "nodes", "--all", "--timeout=300s")
    # Restore node metrics on both replacement nodes before application recovery.
    # This shared path applies the same monitoring step to baseline and GitOps.
    step(evidence, "install-node-exporter", "sudo", "-n", "k3s", "kubectl",
         "apply", "-f", REPO / "monitoring/node-exporter.yaml")
    step(evidence, "node-exporter-ready", "sudo", "-n", "k3s", "kubectl",
         "-n", "monitoring", "rollout", "status", "daemonset/node-exporter",
         "--timeout=180s")
    backup_file = control / "backup-metadata.json"
    download(evidence, "fetch-backup-metadata", f"backups/{trial}/backup-metadata.json", backup_file)
    backup = json.loads(backup_file.read_text(encoding="utf-8"))
    if (backup.get("sqlite_integrity_verified") is not True
            or backup.get("s3_download_verified") is not True
            or not backup.get("s3_version_id")
            or backup.get("backup_uri") != f"s3://{BUCKET}/backups/{trial}/records-backup.sqlite3"
            or not re.fullmatch(r"[0-9a-f]{64}", str(backup.get("backup_sha256", "")))):
        raise RuntimeError("The trial backup metadata failed validation")

    encrypted = control / "ghcr-pull.enc"
    config = control / "dockerconfig.json"
    download(evidence, "fetch-registry-config", GHCR_OBJECT, encrypted)
    if config.exists():
        raise RuntimeError("Registry credential file already exists")
    try:
        with passphrase_file(control, "registry-config") as password:
            step(evidence, "decrypt-registry-config", "openssl", "enc", "-d", "-aes-256-cbc",
                 "-pbkdf2", "-iter", "200000", "-in", encrypted, "-out", config,
                 "-pass", f"file:{password}")
        os.chmod(config, 0o600)
        auth = json.loads(config.read_text(encoding="utf-8"))
        if not isinstance(auth.get("auths"), dict) or not auth["auths"]:
            raise RuntimeError("Invalid registry configuration")
        if trial.startswith("gitops-"):
            step(evidence, "install-argocd", "sudo", "-n", "bash", REPO / "scripts/install-argocd.sh")
            token_file = control / "repo-token"
            if token_file.exists():
                raise RuntimeError("Existing repository token file")
            token = getpass.getpass("Repository read token: ")
            try:
                fd = os.open(token_file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                with os.fdopen(fd, "w", encoding="utf-8") as stream:
                    stream.write(token)
                step(evidence, "repo-access", "sudo", "-n", "bash",
                     REPO / "scripts/prepare-argocd-repo.sh", token_file)
            finally:
                token = None
                token_file.unlink(missing_ok=True)
        script = "recover-gitops.sh" if trial.startswith("gitops-") else "recover-baseline.sh"
        step(evidence, "restore-application", "sudo", "-n", "bash", REPO / "scripts" / script,
             backup["backup_uri"], backup["backup_sha256"], evidence / "recovery-run", config)
        step(evidence, "own-recovery-evidence", "sudo", "-n", "chown", "-R", "ubuntu:ubuntu",
             evidence / "recovery-run")
    finally:
        config.unlink(missing_ok=True)


def wait_for_worker():
    # A wait on --all succeeds when only the new server exists. Require the
    # named worker before proceeding to application restoration.
    deadline = time.monotonic() + 900
    while time.monotonic() < deadline:
        if subprocess.run(["sudo", "-n", "k3s", "kubectl", "get", "node/k3s-worker-1"],
                          stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 0:
            subprocess.run(["sudo", "-n", "k3s", "kubectl", "wait", "--for=condition=Ready",
                            "node/k3s-worker-1", "--timeout=300s"], check=True)
            return
        time.sleep(2)
    raise RuntimeError("Replacement worker did not join; preserve this attempt")


def finish_server(trial, evidence):
    step(evidence, "fetch-old-server-evidence", "aws", "s3", "cp",
         f"s3://{BUCKET}/backups/{trial}/server-evidence/", str(evidence) + "/",
         "--recursive", "--region", REGION, "--only-show-errors")
    subprocess.run([sys.executable, str(REPO / "experiments/full_cluster_scenario4/complete_full_cluster_trial.py"),
                    "server", "--trial-id", trial, "--evidence-dir", str(evidence), "--execute"],
                   cwd=REPO, check=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--trial-id", required=True)
    parser.add_argument("--role", choices=("server", "worker"), required=True)
    parser.add_argument("--phase", choices=("install", "recover", "all"), required=True)
    parser.add_argument("--server-ip", help="Terraform replacement server private IP, worker only")
    parser.add_argument("--execute", action="store_true")
    args = parser.parse_args()
    if not PATTERN.fullmatch(args.trial_id) or (args.role == "worker" and args.phase not in ("install", "all")):
        parser.error("Invalid role, phase, or trial ID")
    if args.role == "worker" and not args.server_ip:
        parser.error("Worker installation needs --server-ip")
    if args.server_ip and not re.fullmatch(r"(?:\d{1,3}\.){3}\d{1,3}", args.server_ip):
        parser.error("Invalid server IP syntax")
    if not args.execute:
        print(f"PREVIEW: {args.role} {args.phase} for {args.trial_id}; no changes made")
        return 0
    if os.geteuid() == 0:
        parser.error("Run as ubuntu; individual privileged steps use sudo")
    control = Path.home() / "recovery-control"
    evidence = Path.home() / "recovery-evidence" / args.trial_id
    control.mkdir(mode=0o700, exist_ok=True)
    os.chmod(control, 0o700)
    evidence.mkdir(mode=0o700, parents=True, exist_ok=True)
    require_clean_node(args.role, "install" if args.phase == "all" else args.phase)
    try:
        if args.role == "worker":
            worker_install(args.trial_id, evidence, control, args.server_ip)
        elif args.phase == "install":
            server_install(args.trial_id, evidence, control)
        elif args.phase == "all":
            server_install(args.trial_id, evidence, control)
            print("Server installed; waiting for replacement worker to become Ready.", flush=True)
            wait_for_worker()
            server_recover(args.trial_id, evidence, control)
            finish_server(args.trial_id, evidence)
        else:
            server_recover(args.trial_id, evidence, control)
    except (OSError, ValueError, RuntimeError, subprocess.CalledProcessError) as exc:
        parser.exit(2, f"Recovery stopped; preserve this attempt: {exc}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
