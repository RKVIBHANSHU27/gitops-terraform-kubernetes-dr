#!/usr/bin/env python3
"""Validate one completed formal cluster-replacement archive, including RPO.

Preview reads evidence without changing files. --finalize writes the same
summary to small and large archives, refusing existing summaries.
"""

import argparse
import csv
from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path

from prepare_full_cluster_trial import PATTERN, REVISION


# Read captured JSON; this script does not contact live AWS or Kubernetes.
def read(root, name):
    return json.loads((root / name).read_text(encoding="utf-8-sig"))


def instant(value):
    # Normalize timezone-aware timestamps before comparing hosts.
    stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if stamp.tzinfo is None or stamp.utcoffset() is None:
        raise ValueError("UTC timestamp lacks timezone")
    return stamp.astimezone(timezone.utc)


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def require_archive_copy(small, large):
    # Prove that every small evidence file matches the full retained archive.
    matched = 0
    for path in small.rglob("*"):
        if not path.is_file() or "analysis" in path.relative_to(small).parts:
            continue
        other = large / path.relative_to(small)
        if (not other.is_file() or path.stat().st_size != other.stat().st_size
                or digest(path) != digest(other)):
            raise ValueError(f"Small/full archive mismatch: {path.relative_to(small)}")
        matched += 1
    if not matched:
        raise ValueError("Small evidence archive is empty")
    return matched


def output_value(outputs, name):
    entry = outputs[name]
    return entry["value"] if isinstance(entry, dict) and "value" in entry else entry


def evaluate(small, large, trial):
    # Exclude pilots and bind the archive to one formal trial ID and seed size.
    match = PATTERN.fullmatch(trial)
    if match is None or not small.is_dir() or not large.is_dir():
        raise ValueError("Trial ID or evidence directory is invalid")
    if "pilot-" in trial:
        raise ValueError("Pilot evidence cannot be finalized as a formal trial")
    files = require_archive_copy(small, large)
    approach, size = match.group(1), match.group(2)
    seed_count = 100_000 if size == "100k" else 1_000_000
    server, observer = (read(small, f"{role}/trial.json")
                        for role in ("server", "observer"))
    for role, record in (("server", server), ("observer", observer)):
        if (record.get("trial_id") != trial or record.get("role") != role
                or record.get("approach") != approach or record.get("seed_records") != seed_count
                or record.get("application_revision") != REVISION):
            raise ValueError(f"{role} trial metadata differs")
    if (server.get("seed_sha256") != observer.get("seed_sha256")
            or server.get("seed_s3_version_id") != observer.get("seed_s3_version_id")
            or server.get("code_revision") != observer.get("code_revision")):
        raise ValueError("Hosts did not use the same pinned seed and code")
    # Match the actual post-reset record proof from both hosts to the declared seed.
    for role in ("server", "observer"):
        proof = read(small, f"{role}/seed-verification.json")
        if (proof.get("backup_sha256") != server["seed_sha256"]
                or proof.get("backup_records") != seed_count
                or proof.get("application_records") != seed_count
                or proof.get("additional_records") != 0
                or proof.get("backup_records_verified") is not True):
            raise ValueError(f"{role} verified starting seed differs from trial metadata")

    # Collect the independent backup, timing, fault, loss, and configuration records.
    backup = read(small, "server/backup/backup-metadata.json")
    timing = read(small, "observer/measurement/timing.json")
    verification = read(small, "observer/measurement/verification.json")
    fault = read(small, "laptop/fault/result.json")
    loss = read(small, "observer/loss.json")
    config = read(small, "server/configuration-verification.json")
    before = read(small, "laptop/terraform-before.json")
    after = read(small, "laptop/terraform-after.json")
    plan = read(small, "laptop/plan-summary.json")
    nodes = read(small, "server/nodes-after.json").get("items", [])
    # Accept recovery only when the versioned backup was checked record by record.
    if (backup.get("backup_records", 0) <= seed_count
            or backup.get("sqlite_integrity_verified") is not True
            or backup.get("s3_download_verified") is not True
            or not backup.get("s3_version_id")
            or backup.get("backup_sha256") != timing.get("backup_sha256")
            or backup.get("backup_sha256") != verification.get("backup_sha256")):
        raise ValueError("Versioned backup or backup checksum verification failed")
    if (timing.get("outcome") != "recovered"
            or not isinstance(timing.get("observed_recovery_seconds"), (int, float))
            or timing["observed_recovery_seconds"] <= 0
            or verification.get("backup_records_verified") is not True
            or verification.get("backup_records") != backup["backup_records"]):
        raise ValueError("Observer recovery or full backup-record check failed")
    if config.get("configuration_matches") is not True:
        raise ValueError("Post-recovery configuration differs from pinned manifest")
    if fault.get("outcome") != "command_succeeded":
        raise ValueError("Terraform replacement command did not succeed")
    # Check the scheduled fault against the actual snapshot completion time.
    scheduled = instant(fault["scheduled_at_utc"])
    started = instant(fault["command_started_at_utc"])
    snapshot_end = instant(backup["snapshot_finished_at_utc"])
    expected = snapshot_end + timedelta(seconds=300)
    delay = (started - scheduled).total_seconds()
    if abs((scheduled - expected).total_seconds()) > 0.001 or not 0 <= delay <= 5:
        raise ValueError("Replacement was not requested in the frozen fault window")
    # RPO uses acknowledged writes before the actual fault request.
    if (loss.get("failure_at_utc") is None
            or instant(loss["failure_at_utc"]) != started
            or loss.get("outcome") not in ("no_observed_loss", "trailing_records_lost")
            or loss.get("changed_client_refs") or loss.get("duplicate_reference_count")
            or loss.get("has_gaps_before_later_verified_records")
            or not isinstance(loss.get("acknowledged_before_failure"), int)
            or loss["acknowledged_before_failure"] < 1
            or loss.get("verified_pre_failure_records", -1) + loss.get("missing_records", -1)
                != loss["acknowledged_before_failure"]):
        raise ValueError("Acknowledged-write loss comparison is invalid")
    # A positive gap can occur even with zero loss; a null gap is not zero.
    gap = loss.get("latest_verified_ack_gap_seconds")
    if gap is not None and (not isinstance(gap, (int, float)) or gap < 0):
        raise ValueError("Recovery-point time gap is invalid")
    if (loss["missing_records"] > 0 and gap is None):
        raise ValueError("Cannot report a recovery point when writes are missing")
    # Confirm both nodes changed while the independent observer did not.
    if (output_value(before, "observer_instance_id") != output_value(after, "observer_instance_id")
            or output_value(before, "instance_id") == output_value(after, "instance_id")
            or output_value(before, "worker_instance_id") == output_value(after, "worker_instance_id")):
        raise ValueError("Both cluster nodes must change and observer must stay")
    # The saved plan must identify only the intended two resources, and the
    # replacement Kubernetes nodes must both report Ready after recovery.
    if (plan.get("trial_id") != trial
            or plan.get("addresses") != ["aws_instance.server", "aws_instance.worker"]
            or plan.get("actions") != "delete,create"
            or plan.get("observer_instance_id") != output_value(before, "observer_instance_id")):
        raise ValueError("Saved Terraform replacement plan differs from this trial")
    by_name = {node.get("metadata", {}).get("name"): node for node in nodes}
    for name in ("k3s-server-1", "k3s-worker-1"):
        node = by_name.get(name, {})
        if not any(condition.get("type") == "Ready" and condition.get("status") == "True"
                   for condition in node.get("status", {}).get("conditions", [])):
            raise ValueError(f"Replacement node {name} was not Ready")
    # Preserve uncertain outcomes separately from acknowledged loss.
    events = [json.loads(line) for line in
              (small / "observer/acknowledgements.csv.attempts.jsonl").read_text().splitlines()]
    ends = [e for e in events if e.get("event") == "run_end"]
    if len(ends) != 1:
        raise ValueError("Exactly one complete writer journal is required")
    attempted = {e["client_ref"] for e in events if e.get("event") == "attempt"}
    completed = {e["client_ref"] for e in events if e.get("event") in ("ack", "unacknowledged")}
    if not attempted or not completed <= attempted:
        raise ValueError("Writer attempt journal is inconsistent")
    uncertain_attempts = len(attempted - completed)
    unacknowledged_attempts = sum(e.get("event") == "unacknowledged" for e in events)
    # A separate write and read must succeed after recovery.
    with (small / "observer/post-recovery-write.csv").open(newline="") as stream:
        writes = list(csv.DictReader(stream))
    latest = read(small, "observer/post-recovery-read.json").get("record", {})
    if len(writes) != 1 or not all(
        str(latest.get(key)) == writes[0].get(key)
        for key in ("client_ref", "id", "stored_at", "value")
    ):
        raise ValueError("Post-recovery write/read did not match")
    # Require timestamped manual actions and GitOps sync/health evidence.
    steps = (small / "server/recovery-steps.jsonl").read_text().splitlines()
    if not steps or any(not json.loads(line).get("at_utc") for line in steps):
        raise ValueError("Timestamped recovery steps are missing")
    if approach == "gitops":
        app = read(small, "server/argocd-after.json")
        policy = app.get("spec", {}).get("syncPolicy", {}).get("automated", {})
        status = app.get("status", {})
        if (policy.get("enabled") is not True or policy.get("selfHeal") is not True
                or status.get("sync", {}).get("status") != "Synced"
                or status.get("health", {}).get("status") != "Healthy"
                or status.get("sync", {}).get("revision") != REVISION):
            raise ValueError("Post-recovery Argo CD state was not verified")
    # Save the measurements and the limits of the acknowledgement-based RPO estimate.
    return {
        "trial_id": trial, "classification": "formal", "approach": approach,
        "starting_seed_records": seed_count,
        "observed_recovery_seconds": timing["observed_recovery_seconds"],
        "acknowledged_before_fault_request": loss["acknowledged_before_failure"],
        "verified_pre_fault_records": loss["verified_pre_failure_records"],
        "missing_acknowledged": loss["missing_records"],
        "unacknowledged_attempts": unacknowledged_attempts,
        "attempts_without_outcome": uncertain_attempts,
        "loss_outcome": loss["outcome"],
        "latest_verified_ack_gap_seconds": gap,
        "verified_prefix_ack_gap_seconds": loss.get("verified_prefix_ack_gap_seconds"),
        "backup_age_at_fault_seconds": round((started - snapshot_end).total_seconds(), 6),
        "configuration_matches": True, "post_recovery_write_read": "passed",
        "server_replaced": True, "worker_replaced": True, "observer_preserved": True,
        "replacement_nodes_ready": True,
        "fault_request_delay_seconds": round(delay, 6),
        "matched_small_files": files,
        "rpo_note": "Ack-based recovery-point gap is an estimate; missing writes are reported separately.",
    }


def main():
    # Preview evaluates evidence; --finalize writes matching summaries in both archives.
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--trial-id", required=True)
    parser.add_argument("--small", required=True, type=Path)
    parser.add_argument("--large", required=True, type=Path)
    parser.add_argument("--finalize", action="store_true")
    args = parser.parse_args()
    try:
        result = evaluate(args.small, args.large, args.trial_id)
        if args.finalize:
            # Refuse either existing summary before writing to either archive.
            destinations = [root / "analysis/summary.json" for root in (args.small, args.large)]
            if any(destination.exists() for destination in destinations):
                raise ValueError("A summary already exists; preserve both archives")
            for destination in destinations:
                destination.parent.mkdir(parents=True, exist_ok=True)
                with destination.open("x", encoding="utf-8") as stream:
                    json.dump(result, stream, indent=2)
                    stream.write("\n")
        print(json.dumps(result, indent=2))
        print("PASS: full-cluster evidence and RTO/RPO summary validated")
    except (OSError, ValueError, KeyError, TypeError, json.JSONDecodeError) as exc:
        parser.exit(2, f"Finalization stopped: {exc}\n")


if __name__ == "__main__":
    main()
