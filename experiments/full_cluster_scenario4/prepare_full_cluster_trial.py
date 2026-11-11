#!/usr/bin/env python3
"""Prepare one formal full-cluster trial; preview is the default.

Run independently on server and observer with the same reviewed seed manifest.
Preparation records metadata only. It never resets, starts a workload,
requests infrastructure replacement, or restores an application.
"""

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import subprocess
import sys

# Frozen trial IDs, app revision, bucket, and reusable worker-reboot helpers.
PATTERN = re.compile(r"(baseline|gitops)-full-cluster-(100k|1m)-((?:0[1-5])|(?:pilot-[0-9]{2}))(?:-attempt([0-9]{2}))?$")
REVISION = "855a3412883f48306c9cdc10e1be07bf7ced99fa"
PINNED_1M = "cd395385b7a27a14c48fdffbf42669e7426973f0ab0bb2ad69e6c0eb8de0b617"
BUCKET = "thesis-dr-backups-853377042744-eu-west-1"
REPO = Path(__file__).resolve().parents[2]
PILOT_ID = "baseline-worker-reboot-1m-pilot-01"
PILOT_HELPERS = REPO / "evidence/worker-reboot-scenario3/pilots/baseline-pilot-01"


def plan(trial_id, role, manifest):
    # Match the trial name to its host role and the exact verified seed size.
    match = PATTERN.fullmatch(trial_id)
    if not match:
        raise ValueError("Use approach-full-cluster-100k/1m-01..05 or -pilot-NN, optionally -attemptNN")
    if role not in ("server", "observer"):
        raise ValueError("Role must be server or observer")
    record = json.loads(manifest.read_text(encoding="utf-8-sig"))
    count = 100_000 if match.group(2) == "100k" else 1_000_000
    if (record.get("seed_records") != count
            or not re.fullmatch(r"[a-f0-9]{64}", record.get("seed_sha256", ""))
            or (count == 1_000_000 and record.get("seed_sha256") != PINNED_1M)
            or not record.get("seed_uri", "").startswith(f"s3://{BUCKET}/backups/")
            or not record.get("s3_version_id")
            or record.get("application_revision") != REVISION
            or record.get("sqlite_integrity_verified") is not True
            or record.get("s3_download_verified") is not True):
        raise ValueError("Seed manifest is incomplete or does not match this trial")
    # Record the committed controller revision so both hosts run the same code.
    revision = subprocess.check_output(
        ["git", "rev-parse", "HEAD"], cwd=REPO, text=True
    ).strip()
    dirty = subprocess.check_output(
        ["git", "status", "--porcelain", "--", "experiments/full_cluster_scenario4"],
        cwd=REPO, text=True
    ).strip()
    if dirty:
        raise ValueError("Scenario 4 controller files must be committed before preparation")
    if not re.fullmatch(r"[a-f0-9]{40}", revision):
        raise ValueError("Git revision is invalid")
    # Freeze timing and dataset settings in this trial's metadata.
    return {
        "trial_id": trial_id, "approach": match.group(1), "size": match.group(2),
        "role": role, "classification": "pilot" if "pilot-" in trial_id else "formal preparation; no fault started",
        "seed_records": count, "seed_sha256": record["seed_sha256"],
        "seed_uri": record["seed_uri"], "seed_s3_version_id": record["s3_version_id"],
        "application_revision": REVISION, "code_revision": revision,
        "writer_interval_seconds": 1, "backup_delay_seconds": 60,
        "fault_after_snapshot_seconds": 300, "max_fault_lateness_seconds": 5,
        "observer_interval_seconds": 0.5, "observer_timeout_seconds": 5,
        "healthy_probes_required": 3, "observer_max_seconds": 3600,
        "prepared_at_utc": datetime.now(timezone.utc).isoformat(),
        "note": "Same seed, backup, writer, observer and cluster bootstrap policy for both approaches.",
    }


def main():
    # Validate inputs in preview mode before creating any evidence directory.
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--trial-id", required=True)
    parser.add_argument("--role", required=True, choices=("server", "observer"))
    parser.add_argument("--seed-manifest", required=True, type=Path)
    parser.add_argument("--output-dir", required=True, type=Path)
    parser.add_argument("--prepare", action="store_true")
    args = parser.parse_args()
    try:
        record = plan(args.trial_id, args.role, args.seed_manifest)
        if args.output_dir.exists():
            raise ValueError("Evidence directory exists; preserve it and use a new attempt")
        if not args.prepare:
            print("PREVIEW only: no files, workload or fault created")
            print(json.dumps(record, indent=2))
            return
        # Save the trial identity and a copy of the selected seed manifest.
        args.output_dir.mkdir(parents=True, exist_ok=False)
        with (args.output_dir / "trial.json").open("x", encoding="utf-8") as stream:
            json.dump(record, stream, indent=2)
            stream.write("\n")
        with (args.output_dir / "seed-manifest.json").open("x", encoding="utf-8") as stream:
            json.dump(json.loads(args.seed_manifest.read_text(encoding="utf-8-sig")), stream, indent=2)
            stream.write("\n")
        names = ("wait-and-backup.sh",) if args.role == "server" else (
            "start-writer.sh", "wait-and-measure.sh", "relay-status.py")
        # Reuse the same committed pilot helpers used by scenario 3. Only the
        # fresh identity, 100k threshold, and longer cluster-rebuild time change.
        for name in names:
            source = PILOT_HELPERS / args.role / name
            data = source.read_text(encoding="utf-8")
            if PILOT_ID not in data:
                raise ValueError(f"Pilot ID missing in {source}")
            data = data.replace(PILOT_ID, args.trial_id)
            if name == "start-writer.sh":
                if "--duration 1200" not in data:
                    raise ValueError("Pilot writer duration changed")
                data = data.replace("--duration 1200", "--duration 4200")
            if name == "wait-and-measure.sh":
                if "<= 1_000_000" not in data or "--max-seconds 900" not in data:
                    raise ValueError("Pilot measurement settings changed")
                data = data.replace("<= 1_000_000", f"<= {record['seed_records']}")
                data = data.replace("--max-seconds 900", "--max-seconds 3600")
            if name == "relay-status.py":
                if "time.monotonic() + 1800" not in data:
                    raise ValueError("Pilot relay duration changed")
                data = data.replace("time.monotonic() + 1800", "time.monotonic() + 4200")
            if PILOT_ID in data:
                raise ValueError(f"Old pilot ID remains in {name}")
            # Syntax-check each generated helper before a trial can execute it.
            destination = args.output_dir / name
            explanation = (
                "# Trial-local copy of the reviewed worker pilot helper.\n"
                "# ID and frozen timing/seed settings are substituted by "
                "prepare_full_cluster_trial.py.\n"
            ) if name.endswith(".sh") else (
                "# Trial-local observer relay copied from the reviewed worker pilot.\n"
                "# The trial ID and longer cluster-rebuild deadline are substituted.\n"
            )
            if name.endswith(".sh") and data.startswith("#!/usr/bin/env bash\n"):
                data = data.replace("#!/usr/bin/env bash\n",
                                    "#!/usr/bin/env bash\n" + explanation, 1)
            else:
                data = explanation + data
            destination.write_text(data, encoding="utf-8")
            subprocess.run((["bash", "-n"] if name.endswith(".sh") else
                            [sys.executable, "-m", "py_compile"]) + [str(destination)],
                           check=True)
        print(f"Prepared {args.output_dir}; no workload, backup or fault started")
    except (OSError, ValueError, KeyError, subprocess.CalledProcessError) as exc:
        parser.exit(2, f"Preparation stopped: {exc}\n")


if __name__ == "__main__":
    main()
