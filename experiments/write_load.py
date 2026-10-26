"""Send writes and keep acknowledgements and request outcomes outside the cluster."""

import argparse
import csv
import json
import math
import os
import signal
import time
import uuid
from datetime import datetime, timezone
from http.client import HTTPException
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen
from urllib.parse import urlsplit


def utc_now():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


# Flush buffered evidence and request a disk sync
def flush(file):
    file.flush()
    os.fsync(file.fileno())


# Append one event to the durable attempt journal.
def save_event(file, event):
    file.write(json.dumps(event) + "\n")
    flush(file)


# Read the current worker address when a URL file is supplied
def application_url(args):
    url = (args.url_file.read_text(encoding="utf-8-sig").strip()
           if args.url_file else args.url or "http://localhost:8080").rstrip("/")
    parsed = urlsplit(url)
    if (parsed.scheme not in ("http", "https") or not parsed.hostname
            or parsed.username or parsed.password or parsed.query or parsed.fragment):
        raise ValueError("Use an HTTP application URL without credentials, query or fragment")
    return url


# Accept only a successful creation response matching the submitted write
def validate_response(status, result, ref, value):
    if status != 201 or not isinstance(result, dict):
        raise ValueError("Expected HTTP 201 and a record")
    if type(result["id"]) is not int or result["id"] < 1:
        raise ValueError("Invalid record ID")
    stored = datetime.fromisoformat(result["stored_at"])
    if stored.tzinfo is None:
        raise ValueError("Missing stored_at timezone")
    if result.get("client_ref") != ref or result.get("value") != value:
        raise ValueError("Response does not match the submitted record")


# Run the workload and keep successful and uncertain outcomes separate
def main():
    # Read commandline options for this operation.
    parser = argparse.ArgumentParser()
    address = parser.add_mutually_exclusive_group()
    address.add_argument("--url", help="Fixed application URL; default http://localhost:8080")
    address.add_argument("--url-file", type=Path, help="Read the current URL before every attempt")
    parser.add_argument("--log", required=True, help="New acknowledgement CSV outside the cluster")
    parser.add_argument("--interval", type=float, default=1.0,
                        help="Pause in seconds after each completed attempt")
    length = parser.add_mutually_exclusive_group()
    length.add_argument("--count", type=int, help="Number of attempts; default 60")
    length.add_argument("--duration", type=float, help="Run for this many seconds, checked between attempts")
    parser.add_argument("--stop-file", type=Path, help="Stop between attempts when this file appears")
    parser.add_argument("--timeout", type=float, default=5.0)
    # Validate workload limits before starting requests.
    args = parser.parse_args()
    if args.duration is None and args.count is None:
        args.count = 60
    if args.duration is not None and (not math.isfinite(args.duration) or args.duration <= 0):
        parser.error("duration must be finite and positive")
    if (not math.isfinite(args.interval) or args.interval < 0
            or (args.count is not None and args.count < 1)):
        parser.error("interval must be finite and nonnegative; count must be positive")
    if not math.isfinite(args.timeout) or args.timeout <= 0:
        parser.error("timeout must be finite and positive")
    # Reserve separate files for acknowledgements, attempts and start time.
    log_path = Path(args.log)
    attempts_path = Path(str(log_path) + ".attempts.jsonl")
    start_path = Path(str(log_path) + ".start.json")
    if args.stop_file and args.stop_file.exists():
        parser.error("Stop file already exists; choose a new trial path")
    if log_path.exists() or attempts_path.exists() or start_path.exists():
        parser.error("a log already exists; choose a new file for this trial")

    # Reject an invalid initial URL before creating evidence; later read errors are logged.
    initial_url = application_url(args)
    stopping = False

    # Request shutdown after the current attempt finishes.
    def stop(signum, frame):
        nonlocal stopping
        stopping = True  # Finish the in-flight attempt so its outcome can be journalled.

    signal.signal(signal.SIGINT, stop)
    signal.signal(signal.SIGTERM, stop)
    acknowledged = 0
    unacknowledged = 0
    # Create the evidence files and record the workload start.
    with log_path.open("x", newline="", encoding="utf-8") as file, \
            attempts_path.open("x", encoding="utf-8") as attempts:
        writer = csv.DictWriter(file, fieldnames=["client_ref", "id", "stored_at", "ack_at", "value"])
        writer.writeheader()
        flush(file)
        started = time.monotonic()
        started_at = utc_now()
        start_info = {"event": "run_start", "at": started_at, "url": initial_url,
                      "url_file": str(args.url_file) if args.url_file else None,
                      "count": args.count, "duration_seconds": args.duration,
                      "interval": args.interval, "timeout": args.timeout}
        save_event(attempts, start_info)
        with start_path.open("x", encoding="utf-8") as start_file:
            json.dump(start_info, start_file, indent=2)
            start_file.write("\n")
            flush(start_file)
        index = 0
        # Attempt writes until the count, duration or stop condition is reached.
        while args.count is None or index < args.count:
            if stopping or (args.stop_file and args.stop_file.exists()):
                break
            if args.duration is not None and time.monotonic() - started >= args.duration:
                break
            ref = str(uuid.uuid4())
            value = f"write-{index + 1}"

            # Persist intent first. An attempt without an outcome remains uncertain.
            save_event(attempts, {"event": "attempt", "client_ref": ref,
                                  "value": value, "at": utc_now()})
            start = time.perf_counter()
            status = None
            error = None
            url = None
            try:
                # Use the latest discovered endpoint for each write attempt.
                url = application_url(args)
                request = Request(url + "/records",
                                  data=json.dumps({"client_ref": ref, "value": value}).encode(),
                                  headers={"Content-Type": "application/json"})
                with urlopen(request, timeout=args.timeout) as response:
                    status = response.status
                    result = json.load(response)
                ack_at = utc_now()
                validate_response(status, result, ref, value)
            except HTTPError as exc:
                status = exc.code
                error = "HTTPError"
                exc.close()
            except (URLError, OSError, HTTPException, ValueError, KeyError, TypeError) as exc:
                error = type(exc).__name__

            elapsed = round(time.perf_counter() - start, 6)
            # Keep local logging outside the request error handler: disk errors must stop the run.
            if error is None:
                row = {"client_ref": ref, "id": result["id"], "stored_at": result["stored_at"],
                       "ack_at": ack_at, "value": value}
                save_event(attempts, {"event": "ack", **row, "http_status": status,
                                      "elapsed_seconds": elapsed, "url": url})
                writer.writerow(row)
                flush(file)
                acknowledged += 1
                print(f"ack {result['id']} {ref} {ack_at}", flush=True)
            else:
                # Keep uncertain writes separate from successful acknowledgements.
                unacknowledged += 1
                save_event(attempts, {"event": "unacknowledged", "client_ref": ref,
                                      "at": utc_now(), "error_type": error,
                                      "http_status": status, "elapsed_seconds": elapsed, "url": url})
                print(f"unacknowledged {ref}: {error}; commit outcome is unconfirmed", flush=True)

            index += 1
            # Pause after each attempt while still checking stop requests.
            pause_end = time.monotonic() + args.interval
            if args.duration is not None:
                pause_end = min(pause_end, started + args.duration)
            while (args.count is None or index < args.count) and time.monotonic() < pause_end:
                if stopping or (args.stop_file and args.stop_file.exists()):
                    break
                time.sleep(min(0.2, max(0, pause_end - time.monotonic())))

        # Save final totals and the reason for stopping.
        save_event(attempts, {"event": "run_end", "at": utc_now(),
                              "acknowledged": acknowledged, "unacknowledged": unacknowledged,
                              "stop_requested": stopping or bool(args.stop_file and args.stop_file.exists())})
    print(f"Acknowledged: {acknowledged}; unacknowledged: {unacknowledged}")
    print(f"Acknowledgements: {log_path}")
    print(f"Attempt journal: {attempts_path}")


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        raise SystemExit("Stopped. Any attempt without an outcome remains uncertain; keep both logs.")
