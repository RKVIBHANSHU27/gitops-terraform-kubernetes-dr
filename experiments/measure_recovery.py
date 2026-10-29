"""Observe an outage and verified recovery from a client outside the cluster."""

import argparse
import json
import math
import os
import sqlite3
import signal
import time
from datetime import datetime, timezone
from http.client import HTTPException
from pathlib import Path
from urllib.parse import urlsplit
from urllib.request import urlopen

from verify_backup import FIELDS, check_backup, verify_url
from record_io import sha256_file


def utc_now():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


# Read the current endpoint and reject unsupported URL formats
def read_url(path):
    url = path.read_text(encoding="utf-8-sig").strip().rstrip("/")
    parsed = urlsplit(url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise ValueError("URL file must contain one http:// or https:// application address.")
    if parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise ValueError("Use an application URL without credentials, query or fragment.")
    return url


# Require the expected response and retain its HTTP status for probe evidence.
def check_health(url, timeout, status_out=None):
    with urlopen(url + "/healthz", timeout=timeout) as response:
        if status_out is not None:
            status_out["http_status"] = response.status
        result = json.load(response)
    if not isinstance(result, dict) or result.get("status") != "ok":
        raise ValueError("Health endpoint did not report status ok.")


# Create a new JSON result and flush it to disk.
def save_json(path, value):
    with path.open("x", encoding="utf-8") as file:
        json.dump(value, file, indent=2)
        file.write("\n")
        file.flush()
        os.fsync(file.fileno())


# Watch for an outage, then verify health and backup records.
def observe(args, backup, backup_count, backup_hash):
    # Do not interpret an unreachable initial endpoint as the injected outage.
    url = read_url(args.url_file)
    check_health(url, args.timeout)
    initial_health_at = utc_now()
    initial = verify_url(backup, url, args.timeout)
    if not initial["backup_records_verified"]:
        raise ValueError("Initial application does not contain the verified backup records.")

    args.output_dir.mkdir(parents=True, exist_ok=False)
    # Measure elapsed time with a clock unaffected by wall-clock changes.
    started = time.monotonic()
    # Record the measurement settings and known limitations.
    result = {
        "observer_started_at_utc": utc_now(),
        "initial_url": url,
        "backup_sha256": backup_hash,
        "backup_records": backup_count,
        "verification_method": "streamed-json-disk-index-v1",
        "poll_interval_seconds": args.interval,
        "poll_interval_definition": "Delay after each completed probe; timestamps show the actual spacing.",
        "request_timeout_seconds": args.timeout,
        "required_healthy_probes": args.successes,
        "outcome": "monitoring",
        "failure_detected_at_utc": None,
        "recovery_verified_at_utc": None,
        "observed_recovery_seconds": None,
        "definition": "From completion of the first failed health probe to successful backup-record verification after consecutive healthy probes.",
        "limitations": [
            "This is an external observation, not the exact node-failure or fault-command timestamp.",
            "Polling and request durations affect detection; probe timestamps are saved separately.",
            "Updating the URL file and other manual recovery work are included in elapsed recovery time.",
            "Completion checks HTTP health and reads of all backup records; it does not prove post-recovery write capability.",
            "Failure and recovery are measured by one process using a monotonic clock; keep the observer running.",
            "Full export, disk indexing and evidence capture are included in verification time; use this same verifier for both approaches.",
            "The request timeout limits individual blocking reads, not the total export duration; max-seconds is checked between probes."
        ]
    }
    failed_at = None
    healthy_streak = 0
    last_healthy = initial_health_at

    with (args.output_dir / "probes.jsonl").open("x", encoding="utf-8") as journal:
        # Persist each probe event with UTC and elapsed timestamps.
        def event(kind, **details):
            row = {"event": kind, "at_utc": utc_now(),
                   "observer_elapsed_seconds": round(time.monotonic() - started, 6), **details}
            journal.write(json.dumps(row) + "\n")
            journal.flush()
            os.fsync(journal.fileno())

        event("initial_verification_passed", url=url)
        # Publish readiness only after initial data verification.
        save_json(args.output_dir / "ready.json", {
            "ready_at_utc": utc_now(), "pid": os.getpid(), "url": url,
            "backup_sha256": backup_hash, "backup_records": backup_count,
            "note": "Startup verification passed; check live service and recent probes before a fault."
        })
        print("Initial health and backup records verified.", flush=True)
        print("Observer ready. Waiting for an outage; no failure is injected by this script.", flush=True)
        try:
            while time.monotonic() - started < args.max_seconds:
                try:
                    current_url = read_url(args.url_file)
                except (OSError, ValueError) as exc:
                    event("url_file_error", error_type=type(exc).__name__)
                    healthy_streak = 0
                    time.sleep(args.interval)
                    continue
                # Follow a replacement worker and reset the healthy streak.
                if current_url != url:
                    event("endpoint_changed", previous_url=url, new_url=current_url)
                    url = current_url
                    healthy_streak = 0

                # Measure one health request and retain its timestamps
                probe_started = utc_now()
                probe_clock = time.monotonic()
                healthy = True
                status_out = {"http_status": None}
                try:
                    check_health(url, args.timeout, status_out)
                except (OSError, HTTPException, ValueError, TypeError) as exc:
                    healthy = False
                    error_type = type(exc).__name__
                    # HTTPError carries a status; transport errors have no HTTP response.
                    if status_out["http_status"] is None:
                        status_out["http_status"] = getattr(exc, "code", None)
                probe_finished = utc_now()
                probe_finished_clock = time.monotonic()
                details = {"url": url, "http_status": status_out["http_status"],
                           "started_at_utc": probe_started,
                           "finished_at_utc": probe_finished,
                           "duration_seconds": round(probe_finished_clock - probe_clock, 6)}

                # Start outage timing at completion of the first failed probe.
                if not healthy:
                    event("unhealthy", error_type=error_type, **details)
                    healthy_streak = 0
                    if failed_at is None:
                        failed_at = probe_finished_clock
                        result["failure_detected_at_utc"] = probe_finished
                        result["failure_probe_started_at_utc"] = probe_started
                        result["last_healthy_probe_finished_at_utc"] = last_healthy
                        print(f"Outage observed at {probe_finished}", flush=True)
                else:
                    event("healthy", **details)
                    last_healthy = probe_finished
                    if failed_at is not None:
                        healthy_streak += 1
                        # Healthy responses must be followed by a full record check.
                        if healthy_streak >= args.successes:
                            try:
                                pending = args.output_dir / "recovered-records.partial.json"
                                pending.unlink(missing_ok=True)
                                verification = verify_url(backup, url, args.timeout, pending)
                            except (OSError, HTTPException, ValueError, KeyError, TypeError) as exc:
                                event("verification_error", url=url, error_type=type(exc).__name__)
                                healthy_streak = 0
                            else:
                                # Finish recovery timing only after the backup records match.
                                if verification["backup_records_verified"]:
                                    completed_clock = time.monotonic()
                                    completed_at = utc_now()
                                    result.update(outcome="recovered", final_url=url,
                                                  recovery_verified_at_utc=completed_at,
                                                  observed_recovery_seconds=round(completed_clock - failed_at, 6))
                                    verification.update(checked_at_utc=completed_at,
                                                        backup_sha256=backup_hash, fields_checked=list(FIELDS))
                                    pending.rename(args.output_dir / "recovered-records.json")
                                    save_json(args.output_dir / "verification.json", verification)
                                    event("recovery_verified", url=url)
                                    break
                                event("backup_records_not_verified", url=url,
                                      missing=verification["missing_records"],
                                      changed=verification["changed_records"],
                                      duplicates=verification["duplicate_reference_count"])
                                healthy_streak = 0
                time.sleep(args.interval)
            else:
                # Verify the backup records at the end even if HTTP never failed.
                if failed_at is None:
                    result["outcome"] = "no_outage_observed"
                    pending = args.output_dir / "recovered-records.partial.json"
                    try:
                        pending.unlink(missing_ok=True)
                        verification = verify_url(backup, url, args.timeout, pending)
                        if verification["backup_records_verified"]:
                            checked_at = utc_now()
                            verification.update(checked_at_utc=checked_at,
                                                backup_sha256=backup_hash,
                                                fields_checked=list(FIELDS),
                                                verification_context="end_of_observation_window")
                            pending.rename(args.output_dir / "recovered-records.json")
                            save_json(args.output_dir / "verification.json", verification)
                            event("end_of_window_records_verified", url=url)
                        else:
                            result["outcome"] = "end_of_window_records_not_verified"
                            event("end_of_window_records_not_verified", url=url)
                    except (OSError, HTTPException, ValueError, KeyError, TypeError) as exc:
                        result["outcome"] = "end_of_window_verification_error"
                        event("end_of_window_verification_error", url=url,
                              error_type=type(exc).__name__)
                else:
                    result["outcome"] = "recovery_not_observed"
        except KeyboardInterrupt:
            result["outcome"] = "interrupted"
        except Exception as exc:
            result["outcome"] = "observer_error"
            result["error_type"] = type(exc).__name__
            result["recovery_verified_at_utc"] = None
            result["observed_recovery_seconds"] = None
            raise
        # Preserve a timing result even after interruption or error.
        finally:
            result["observer_finished_at_utc"] = utc_now()
            save_json(args.output_dir / "timing.json", result)

    print(json.dumps(result, indent=2))
    return 0 if result["outcome"] == "recovered" else 1


# Validate observer settings and the selected backup.
def main():
    # Read command-line options for this operation.
    parser = argparse.ArgumentParser()
    parser.add_argument("--url-file", required=True, type=Path, help="Local text file containing the current app URL")
    parser.add_argument("--backup", required=True, type=Path, help="Local copy of the SQLite recovery backup")
    parser.add_argument("--sha256", required=True, help="Expected backup SHA-256")
    parser.add_argument("--output-dir", required=True, type=Path, help="New evidence directory outside the cluster")
    parser.add_argument("--interval", type=float, default=0.5)
    parser.add_argument("--timeout", type=float, default=5.0)
    parser.add_argument("--successes", type=int, default=3)
    parser.add_argument("--max-seconds", type=float, default=7200.0)
    args = parser.parse_args()
    # A normal systemd stop should retain an interrupted outcome, not lose timing.json
    def stop(signum, frame):
        raise KeyboardInterrupt
    signal.signal(signal.SIGTERM, stop)
    for value in (args.interval, args.timeout, args.max_seconds):
        if not math.isfinite(value) or value <= 0:
            parser.error("interval, timeout and max-seconds must be finite and positive")
    if args.successes < 1:
        parser.error("successes must be positive")
    if args.output_dir.exists():
        parser.error("Output directory exists; choose a new trial directory.")

    try:
        backup = args.backup.resolve()
        backup_hash = sha256_file(backup)
        if backup_hash != args.sha256.lower():
            raise ValueError("Backup SHA-256 does not match.")
        backup_count = check_backup(backup)
        return observe(args, backup, backup_count, backup_hash)
    except (OSError, HTTPException, ValueError, KeyError, TypeError, sqlite3.Error) as exc:
        parser.exit(2, f"Observer failed: {exc}\n")


if __name__ == "__main__":
    raise SystemExit(main())
