#!/usr/bin/env python3
"""Prepare ONE worker-reboot trial using the frozen baseline helper protocol.

Preview is the default. --prepare creates only trial metadata and copies the
pilot's server/observer helper scripts with a fresh trial ID. It never resets
data, starts a writer, schedules a backup, requests a reboot or archives data.
Run independently as ubuntu on the k3s server and the observer. Preserve any
existing attempt directory; never rerun preparation over it.
"""
import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import subprocess

REPO = Path(__file__).resolve().parents[2]
PILOT = "baseline-worker-reboot-1m-pilot-01"
PILOT_EVIDENCE = REPO / "evidence/worker-reboot-scenario3/pilots/baseline-pilot-01"
SEED = "cd395385b7a27a14c48fdffbf42669e7426973f0ab0bb2ad69e6c0eb8de0b617"
REVISION = "855a3412883f48306c9cdc10e1be07bf7ced99fa"
FILES = {
    "server": ("wait-and-backup.sh",),
    "observer": ("start-writer.sh", "wait-and-measure.sh", "relay-status.py"),
}


def trial_id(value):
    """Allow formal 01–10 and an explicitly numbered attempt; reject paths."""
    if not re.fullmatch(r"(?:baseline|gitops)-worker-reboot-1m-(?:0[1-9]|10)(?:-attempt[0-9]{2})?", value):
        raise argparse.ArgumentTypeError("Use baseline/gitops-worker-reboot-1m-01..10[-attemptNN]")
    return value


def prepare(trial, role):
    # Refuse wrong host, an existing trial and missing pilot sources
    trial_id(trial)
    if Path.home() != Path("/home/ubuntu") or REPO != Path("/home/ubuntu/gitops-terraform-kubernetes-dr"):
        raise RuntimeError("Prepare on the intended EC2 host as ubuntu")
    target = Path.home() / "recovery-evidence" / trial
    if target.exists():
        raise RuntimeError(f"Evidence exists; preserve it: {target}")
    sources = [PILOT_EVIDENCE / role / name for name in FILES[role]]
    for source in sources:
        if not source.is_file():
            raise RuntimeError(f"Archived pilot script is missing: {source}")

    # Create fresh preparation evidence and No cloud or cluster action.
    target.mkdir(parents=True, exist_ok=False)
    # Record the source revision so the preparation can be traced later.
    revision = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=REPO, text=True).strip()
    metadata = {
        "trial_id": trial, "role": role, "approach": trial.split("-", 1)[0],
        "classification": "formal preparation; no workload or fault started",
        "seed_records": 1000000, "seed_sha256": SEED,
        "application_revision": REVISION, "code_revision": revision,
        "pilot_template": PILOT, "prepared_at_utc": datetime.now(timezone.utc).isoformat(),
        "protocol_note": "Same backup, writer and observer helpers for both approaches; GitOps activation is recorded separately.",
    }
    with (target / "trial.json").open("x", encoding="utf-8") as stream:
        json.dump(metadata, stream, indent=2)
        stream.write("\n")

    # Copy the proven pilot helpers and substitute only the ID
    # Inspect their contents before any later execution.
    for source in sources:
        original = source.read_text(encoding="utf-8")
        # Refuse a template that cannot be tied to the archived pilot.
        if PILOT not in original:
            raise RuntimeError(f"Pilot ID is absent in {source}; preserve partial preparation")
        updated = original.replace(PILOT, trial)
        if PILOT in updated:
            raise RuntimeError("Old pilot ID remains; preserve partial preparation")
        destination = target / source.name
        with destination.open("x", encoding="utf-8", newline="\n") as stream:
            stream.write(updated)
        # Syntax-check copied helpers without executing a workload or fault.
        if destination.suffix == ".sh":
            subprocess.run(["bash", "-n", str(destination)], check=True)
        elif destination.suffix == ".py":
            compile(updated, str(destination), "exec")
    print(f"PASS: {role} preparation files saved under {target}")
    print("No reset, writer, backup, observer or reboot was started.")


# Preview is the default; --prepare creates one host's files.
def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--trial-id", type=trial_id, required=True)
    parser.add_argument("--role", choices=FILES, required=True)
    parser.add_argument("--prepare", action="store_true")
    args = parser.parse_args()
    if not args.prepare:
        print("PREVIEW ONLY. No files or external commands.")
        print(f"Trial: {args.trial_id}; role: {args.role}")
        print("Pilot sources:", ", ".join(FILES[args.role]))
        return
    prepare(args.trial_id, args.role)


if __name__ == "__main__":
    main()
