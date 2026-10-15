"""Observe an outage and verified recovery from a client outside the cluster."""

import argparse
import hashlib
import json
import math
import os
import sqlite3
import time
from contextlib import closing
from datetime import datetime, timezone
from http.client import HTTPException
from pathlib import Path
from urllib.parse import urlsplit
from urllib.request import urlopen

from verify_backup import FIELDS, compare_records


def utc_now():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def read_url(path):
    url = path.read_text(encoding="utf-8-sig").strip().rstrip("/")
    parsed = urlsplit(url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise ValueError("URL file must contain one http:// or https:// application address.")
    if parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise ValueError("Use an application URL without credentials, query or fragment.")
    return url


def fetch(url, endpoint, timeout):
    with urlopen(url + endpoint, timeout=timeout) as response:
        return json.load(response)


def check_health(url, timeout):
    result = fetch(url, "/healthz", timeout)
    if not isinstance(result, dict) or result.get("status") != "ok":
        raise ValueError("Health endpoint did not report status ok.")


def verify(url, expected, timeout):
    recovered = fetch(url, "/records", timeout)["records"]
    return compare_records(expected, recovered), recovered


def save_json(path, value):
    with path.open("x", encoding="utf-8") as file:
        json.dump(value, file, indent=2)
        file.write("\n")
        file.flush()
        os.fsync(file.fileno())


def observe(args, expected, backup_hash):
    # Do not interpret an unreachable initial endpoint as the injected outage.
    url = read_url(args.url_file)
    check_health(url, args.timeout)
    initial_health_at = utc_now()
    initial, _ = verify(url, expected, args.timeout)
    if not initial["backup_records_verified"]:
        raise ValueError("Initial application does not contain the verified backup records.")

    args.output_dir.mkdir(parents=True, exist_ok=False)
    started = time.monotonic()
    result = {
        "observer_started_at_utc": utc_now(),
        "initial_url": url,
        "backup_sha256": backup_hash,
        "backup_records": len(expected),
        "poll_interval_seconds": args.interval,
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
            "Failure and recovery are measured by one process using a monotonic clock; keep this PC awake."
        ]
    }
    failed_at = None
    healthy_streak = 0
    last_healthy = initial_health_at

    with (args.output_dir / "probes.jsonl").open("x", encoding="utf-8") as journal:
        def event(kind, **details):
            row = {"event": kind, "at_utc": utc_now(),
                   "observer_elapsed_seconds": round(time.monotonic() - started, 6), **details}
            journal.write(json.dumps(row) + "\n")
            journal.flush()
            os.fsync(journal.fileno())

        event("initial_verification_passed", url=url)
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
                if current_url != url:
                    event("endpoint_changed", previous_url=url, new_url=current_url)
                    url = current_url
                    healthy_streak = 0

                probe_started = utc_now()
                probe_clock = time.monotonic()
                healthy = True
                try:
                    check_health(url, args.timeout)
                except (OSError, HTTPException, ValueError, TypeError) as exc:
                    healthy = False
                    error_type = type(exc).__name__
                probe_finished = utc_now()
                probe_finished_clock = time.monotonic()
                details = {"url": url, "started_at_utc": probe_started,
                           "finished_at_utc": probe_finished,
                           "duration_seconds": round(probe_finished_clock - probe_clock, 6)}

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
                        if healthy_streak >= args.successes:
                            try:
                                verification, recovered = verify(url, expected, args.timeout)
                            except (OSError, HTTPException, ValueError, KeyError, TypeError) as exc:
                                event("verification_error", url=url, error_type=type(exc).__name__)
                                healthy_streak = 0
                            else:
                                if verification["backup_records_verified"]:
                                    completed_clock = time.monotonic()
                                    completed_at = utc_now()
                                    result.update(outcome="recovered", final_url=url,
                                                  recovery_verified_at_utc=completed_at,
                                                  observed_recovery_seconds=round(completed_clock - failed_at, 6))
                                    verification.update(checked_at_utc=completed_at,
                                                        backup_sha256=backup_hash, fields_checked=list(FIELDS))
                                    save_json(args.output_dir / "recovered-records.json", {"records": recovered})
                                    save_json(args.output_dir / "verification.json", verification)
                                    event("recovery_verified", url=url)
                                    break
                                event("backup_records_not_verified", url=url,
                                      missing=len(verification["missing_client_refs"]),
                                      changed=len(verification["changed_client_refs"]),
                                      duplicates=len(verification["duplicate_client_refs"]))
                                healthy_streak = 0
                time.sleep(args.interval)
            else:
                result["outcome"] = "no_outage_observed" if failed_at is None else "recovery_not_observed"
        except KeyboardInterrupt:
            result["outcome"] = "interrupted"
        except Exception as exc:
            result["outcome"] = "observer_error"
            result["error_type"] = type(exc).__name__
            result["recovery_verified_at_utc"] = None
            result["observed_recovery_seconds"] = None
            raise
        finally:
            result["observer_finished_at_utc"] = utc_now()
            save_json(args.output_dir / "timing.json", result)

    print(json.dumps(result, indent=2))
    return 0 if result["outcome"] == "recovered" else 1


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--url-file", required=True, type=Path, help="Local text file containing the current app URL")
    parser.add_argument("--backup", required=True, type=Path, help="Local copy of the SQLite recovery backup")
    parser.add_argument("--sha256", required=True, help="Expected backup SHA-256")
    parser.add_argument("--output-dir", required=True, type=Path, help="New evidence directory outside the cluster")
    parser.add_argument("--interval", type=float, default=2.0)
    parser.add_argument("--timeout", type=float, default=5.0)
    parser.add_argument("--successes", type=int, default=3)
    parser.add_argument("--max-seconds", type=float, default=7200.0)
    args = parser.parse_args()
    for value in (args.interval, args.timeout, args.max_seconds):
        if not math.isfinite(value) or value <= 0:
            parser.error("interval, timeout and max-seconds must be finite and positive")
    if args.successes < 1:
        parser.error("successes must be positive")
    if args.output_dir.exists():
        parser.error("Output directory exists; choose a new trial directory.")

    try:
        backup = args.backup.resolve()
        backup_hash = hashlib.sha256(backup.read_bytes()).hexdigest()
        if backup_hash != args.sha256.lower():
            raise ValueError("Backup SHA-256 does not match.")
        with closing(sqlite3.connect(backup.as_uri() + "?mode=ro", uri=True)) as db:
            if db.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
                raise ValueError("Backup integrity check failed.")
            db.row_factory = sqlite3.Row
            expected = [dict(row) for row in db.execute(
                "SELECT id, client_ref, value, stored_at FROM records ORDER BY id")]
        return observe(args, expected, backup_hash)
    except (OSError, HTTPException, ValueError, KeyError, TypeError, sqlite3.Error) as exc:
        parser.exit(2, f"Observer failed: {exc}\n")


if __name__ == "__main__":
    raise SystemExit(main())
