#!/usr/bin/env python3
"""Summarize ONE completed worker-reboot trial from verified archives.

Run on the laptop after downloading the full server and observer evidence and
copying the small evidence to the repository. Preview is the default.
--finalize creates a summary in both locations, without overwriting anything.
It never calls AWS, Kubernetes, or the application and never requests a fault.
"""
import argparse
import csv
from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
import re

# Freeze the seed, GitOps revision and controller set used by formal trials.
SEED = "cd395385b7a27a14c48fdffbf42669e7426973f0ab0bb2ad69e6c0eb8de0b617"
PATTERN = re.compile(r"(?:baseline|gitops)-worker-reboot-1m-(?:0[1-9]|10)(?:-attempt[0-9]{2})?$")
REVISION = "855a3412883f48306c9cdc10e1be07bf7ced99fa"
ARGO_CONTROLLERS = {"argocd-redis", "argocd-repo-server", "argocd-server",
                    "argocd-applicationset-controller", "argocd-dex-server",
                    "argocd-notifications-controller", "argocd-application-controller"}


def load(root, name):
    """Read one saved JSON evidence file, including files with a BOM."""
    return json.loads((root / name).read_text(encoding="utf-8-sig"))


def sha(path):
    """Hash saved evidence bytes without loading the whole file in memory."""
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def archive_matches(small, large):
    """Require every small file to match the corresponding full archive byte for byte."""
    files = 0
    # Generated summaries are excluded because they are created after this check.
    for path in small.rglob("*"):
        if not path.is_file() or "analysis" in path.relative_to(small).parts:
            continue
        relative = path.relative_to(small)
        counterpart = large / relative
        # Check the matching relative path, size and full content hash.
        if (not counterpart.is_file() or counterpart.stat().st_size != path.stat().st_size
                or sha(counterpart) != sha(path)):
            raise ValueError(f"Full archive mismatch: {relative}")
        files += 1
    if files == 0:
        raise ValueError("Small evidence is empty")
    return files


def require_gitops_state(small):
    """Verify ArgoCD activation and post-recovery state from saved snapshots."""
    # Check both snapshots: before the writer and after observed recovery.
    for name, controllers_name in (("gitops-activation/application-after.json",
                                    "gitops-activation/controllers-after.json"),
                                   ("argocd-after.json", "controllers-after.json")):
        app = load(small, "server/" + name)
        policy = app.get("spec", {}).get("syncPolicy", {}).get("automated", {})
        source = app.get("spec", {}).get("source", {})
        status = app.get("status", {})
        # The pinned Application must remain automated, Synced and Healthy.
        if (policy.get("enabled") is not True or policy.get("selfHeal") is not True
                or policy.get("prune") is not False
                or source.get("targetRevision") != REVISION
                or status.get("sync", {}).get("status") != "Synced"
                or status.get("sync", {}).get("revision") != REVISION
                or status.get("health", {}).get("status") != "Healthy"):
            raise ValueError("GitOps Application was not Synced, Healthy and automated")
        # Each of the seven controllers must have its one desired replica ready.
        items = load(small, "server/" + controllers_name).get("items", [])
        ready = {item.get("metadata", {}).get("name") for item in items
                 if item.get("kind") in ("Deployment", "StatefulSet")
                 and item.get("spec", {}).get("replicas") == 1
                 and item.get("status", {}).get("readyReplicas") == 1}
        if not ARGO_CONTROLLERS <= ready:
            raise ValueError("GitOps controllers were not all ready")


def evaluate(small, large, trial):
    # Confirm that both locations describe the same completed formal trial.
    if not PATTERN.fullmatch(trial):
        raise ValueError("Wrong formal worker-reboot ID")
    approach = trial.split("-", 1)[0]
    if not small.is_dir() or not large.is_dir():
        raise ValueError("Evidence locations are missing")
    count = archive_matches(small, large)
    # Both hosts must identify this same trial and their respective roles.
    server = load(small, "server/trial.json")
    observer = load(small, "observer/trial.json")
    for role, record in (("server", server), ("observer", observer)):
        if (record.get("trial_id") != trial or record.get("role") != role
                or (approach == "gitops" and record.get("approach") != approach)):
            raise ValueError(f"Wrong {role} trial metadata")

    # Require the exact common seed before considering any recovery result.
    seed = load(small, "server/seed-verification.json")
    if (seed.get("backup_sha256") != SEED or seed.get("backup_records") != 1_000_000
            or seed.get("application_records") != 1_000_000
            or seed.get("additional_records") != 0
            or seed.get("backup_records_verified") is not True):
        raise ValueError("Starting one-million-record seed was not verified")
    # RTO is the observer's monotonic interval through record verification.
    timing = load(small, "observer/measurement/timing.json")
    verification = load(small, "observer/measurement/verification.json")
    backup = load(small, "server/backup/backup-metadata.json")
    if (timing.get("outcome") != "recovered"
            or not isinstance(timing.get("observed_recovery_seconds"), (int, float))
            or timing["observed_recovery_seconds"] <= 0
            or verification.get("backup_records_verified") is not True):
        raise ValueError("Recovery or backup-record verification is incomplete")
    # The snapshot must contain workload writes and a verified S3 version.
    if (backup.get("backup_records", 0) <= 1_000_000
            or backup.get("backup_sha256") != timing.get("backup_sha256")
            or backup.get("sqlite_integrity_verified") is not True
            or backup.get("s3_download_verified") is not True
            or not backup.get("s3_version_id")):
        raise ValueError("Trial backup verification is incomplete")
    # Use the laptop's recorded request rather than assuming a reboot occurred.
    fault = load(small, "laptop/fault/result.json")
    if (fault.get("outcome") != "command_succeeded"
            or not 0 <= fault.get("lateness_seconds", -1) <= 5
            or not fault.get("command_started_at_utc")):
        raise ValueError("Worker reboot request was not valid and timely")
    # Parse timezone-aware timestamps before comparing independent evidence.
    def instant(value):
        stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if stamp.tzinfo is None or stamp.utcoffset() is None:
            raise ValueError("Fault and backup times must include a timezone")
        return stamp
    # The formal reboot deadline is exactly 300 seconds after snapshot end.
    try:
        expected_fault = instant(backup["snapshot_finished_at_utc"]) + timedelta(seconds=300)
        scheduled_fault = instant(fault["scheduled_at_utc"])
    except (KeyError, TypeError, AttributeError) as exc:
        raise ValueError("Backup-relative fault schedule evidence is missing") from exc
    if abs((scheduled_fault - expected_fault).total_seconds()) > 0.001:
        raise ValueError("Reboot was not scheduled 300 seconds after the snapshot")
    # Check the actual command start against the permitted five-second window.
    actual_delay = (instant(fault["command_started_at_utc"]) - scheduled_fault).total_seconds()
    if not 0 <= actual_delay <= 5:
        raise ValueError("Recorded reboot request was outside its scheduled fault window")
    # The same worker must boot after the request and be Ready after recovery.
    boot = load(small, "observer/worker-boot-evidence.json")
    nodes = load(small, "server/nodes-after.json").get("items", [])
    worker = next((node for node in nodes
                   if node.get("metadata", {}).get("name") == "k3s-worker-1"), None)
    if (worker is None or not any(condition.get("type") == "Ready"
                                  and condition.get("status") == "True"
                                  for condition in worker.get("status", {}).get("conditions", []))):
        raise ValueError("Worker was not Ready after reboot")
    if not (instant(fault["command_started_at_utc"])
            < instant(boot["boot_time_utc"])
            <= instant(timing["recovery_verified_at_utc"])):
        raise ValueError("Worker boot is outside the recovery window")

    # RPO evidence: check how many pre-fault acknowledged writes survived recovery.
    # A timestamp gap alone can include time when no writes occurred.
    loss = load(small, "observer/loss.json")
    if (loss.get("acknowledged_before_failure", -1) < 0
            or not 0 <= loss.get("missing_records", -1)
                   <= loss["acknowledged_before_failure"]):
        raise ValueError("Acknowledgement comparison is incomplete")
    # Confirm declared application configuration after the worker returns.
    config = load(small, "server/configuration-verification.json")
    if config.get("configuration_matches") is not True:
        raise ValueError("Post-recovery configuration does not match")
    # GitOps runs also require evidence of active ArgoCD at both checkpoints.
    if approach == "gitops":
        require_gitops_state(small)

    # Writer completion and the separate post-recovery write/read proof.
    events = (small / "observer/acknowledgements.csv.attempts.jsonl").read_text().splitlines()
    ends = [json.loads(line) for line in events if json.loads(line).get("event") == "run_end"]
    if len(ends) != 1:
        raise ValueError("Writer completion record is missing or duplicated")
    # Match the separate write acknowledgement to the latest application read.
    with (small / "observer/post-recovery-write.csv").open(newline="") as stream:
        writes = list(csv.DictReader(stream))
    latest = load(small, "observer/post-recovery-read.json").get("record", {})
    if (len(writes) != 1 or not all(str(latest.get(key)) == writes[0].get(key)
                                    for key in ("client_ref", "id", "stored_at", "value"))):
        raise ValueError("Post-recovery write/read evidence does not match")
    # Save measured outcomes without converting zero lost writes to zero RPO time.
    return {
        "trial_id": trial, "classification": "formal", "approach": approach,
        "starting_seed_records": 1_000_000,
        "observed_recovery_seconds": timing["observed_recovery_seconds"],
        "acknowledged_before_fault_request": loss["acknowledged_before_failure"],
        "verified_pre_fault_records": loss["verified_pre_failure_records"],
        "missing_acknowledged": loss["missing_records"],
        "loss_outcome": loss["outcome"],
        "unacknowledged_attempts": ends[0].get("unacknowledged"),
        "configuration_matches": True, "post_recovery_write_read": "passed",
        "fault_request_lateness_seconds": fault["lateness_seconds"],
        "fault_request_delay_seconds": actual_delay,
        "fault_scheduled_at_utc": scheduled_fault.isoformat(),
        "matched_small_files": count,
        "finalized_at_utc": datetime.now(timezone.utc).isoformat(),
    }


def main():
    # Preview is read-only; --finalize is the only file-writing mode.
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--trial-id", required=True)
    parser.add_argument("--small", required=True, type=Path)
    parser.add_argument("--large", required=True, type=Path)
    parser.add_argument("--finalize", action="store_true")
    args = parser.parse_args()
    if not args.finalize:
        print("PREVIEW ONLY: no files or external calls.")
        print(f"Trial: {args.trial_id}; small: {args.small}; large: {args.large}")
        return
    # Validate the whole trial before creating either summary file.
    summary = evaluate(args.small, args.large, args.trial_id)
    destinations = [root / "analysis/summary.json" for root in (args.small, args.large)]
    if any(path.exists() for path in destinations):
        raise SystemExit("Existing summary; preserve it and do not overwrite")
    # Exclusive creation protects earlier summaries in both evidence locations.
    for path in destinations:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("x", encoding="utf-8", newline="\n") as stream:
            json.dump(summary, stream, indent=2)
            stream.write("\n")
    print(json.dumps(summary, indent=2))
    print("PASS: one formal trial summarized in both evidence locations")


if __name__ == "__main__":
    main()
