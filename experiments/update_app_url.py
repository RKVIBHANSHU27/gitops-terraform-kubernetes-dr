"""Keep the observer's URL file pointed at the running experiment worker."""

import argparse
import ipaddress
import json
import math
import os
import subprocess
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path


# Find the unique running worker using the experiment tags.
def find_worker(region, project):
    result = subprocess.run(
        [
            "aws", "ec2", "describe-instances",
            "--region", region,
            "--filters",
            f"Name=tag:Name,Values={project}-k3s-worker",
            f"Name=tag:Project,Values={project}",
            "Name=instance-state-name,Values=running",
            "--query", "Reservations[].Instances[].{id:InstanceId,ip:PrivateIpAddress}",
            "--output", "json", "--no-cli-pager",
        ],
        capture_output=True, text=True, timeout=20, check=True,
    )
    workers = json.loads(result.stdout)
    # Do not guess an address when worker discovery is ambiguous
    if not isinstance(workers, list) or len(workers) != 1:
        raise ValueError("Expected exactly one running worker; URL file kept unchanged.")
    worker = workers[0]
    address = ipaddress.IPv4Address(worker["ip"])
    return worker["id"], f"http://{address}:30080"


# Publish a complete endpoint file only when its address changes.
def update_file(path, url):
    if path.exists() and path.read_text(encoding="utf-8-sig").strip() == url:
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    # Replace the complete file so the measurement process never reads half a URL
    descriptor, temporary = tempfile.mkstemp(dir=path.parent, prefix=".app-url-")
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as file:
            file.write(url + "\n")
            file.flush()
            os.fsync(file.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)
    return True


# Poll discovery or perform one lookup when requested
def main():
    # Read command-line options for this operation
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url-file", required=True, type=Path)
    parser.add_argument("--region", default="eu-west-1")
    parser.add_argument("--project", default="thesis-dr")
    parser.add_argument("--interval", type=float, default=5.0)
    parser.add_argument("--once", action="store_true", help="Discover once and exit")
    args = parser.parse_args()
    if not math.isfinite(args.interval) or args.interval <= 0:
        parser.error("interval must be finite and positive")

    # Remember the last discovery result to avoid repetitive logs.
    previous = None
    try:
        while True:
            exit_code = 0
            try:
                instance, url = find_worker(args.region, args.project)
                changed = update_file(args.url_file, url)
                state = ("worker_found", instance, url)
                message = {"event": state[0], "instance_id": instance,
                           "url": url, "file_changed": changed}
            # Retain the previous URL when discovery fails.
            except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as exc:
                exit_code = 1
                state = ("discovery_unavailable", type(exc).__name__, str(exc))
                message = {"event": state[0], "error_type": state[1], "message": state[2]}
            # Log state changes without repeating identical messages
            if state != previous or args.once:
                print(json.dumps({"at_utc": datetime.now(timezone.utc).isoformat(),
                                  **message}), flush=True)
                previous = state
            # Exit after one lookup when running in one shot mode.
            if args.once:
                return exit_code
            time.sleep(args.interval)
    except KeyboardInterrupt:
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
