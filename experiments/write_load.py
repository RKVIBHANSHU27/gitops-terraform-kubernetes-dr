"""Send writes and keep acknowledgements and request outcomes outside the cluster."""

import argparse
import csv
import json
import math
import os
import time
import uuid
from datetime import datetime, timezone
from http.client import HTTPException
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen


def utc_now():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def flush(file):
    file.flush()
    os.fsync(file.fileno())


def save_event(file, event):
    file.write(json.dumps(event) + "\n")
    flush(file)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--url", default="http://localhost:8080")
    parser.add_argument("--log", required=True, help="New acknowledgement CSV outside the cluster")
    parser.add_argument("--interval", type=float, default=1.0,
                        help="Pause in seconds after each completed attempt")
    parser.add_argument("--count", type=int, default=60, help="Number of attempts")
    parser.add_argument("--timeout", type=float, default=5.0)
    args = parser.parse_args()
    if not math.isfinite(args.interval) or args.interval < 0 or args.count < 1:
        parser.error("interval must be finite and nonnegative; count must be positive")
    if not math.isfinite(args.timeout) or args.timeout <= 0:
        parser.error("timeout must be finite and positive")
    log_path = Path(args.log)
    attempts_path = Path(str(log_path) + ".attempts.jsonl")
    if log_path.exists() or attempts_path.exists():
        parser.error("a log already exists; choose a new file for this trial")

    acknowledged = 0
    unacknowledged = 0
    with log_path.open("x", newline="", encoding="utf-8") as file, \
            attempts_path.open("x", encoding="utf-8") as attempts:
        writer = csv.DictWriter(file, fieldnames=["client_ref", "id", "stored_at", "ack_at", "value"])
        writer.writeheader()
        flush(file)
        save_event(attempts, {"event": "run_start", "at": utc_now(), "url": args.url,
                              "count": args.count, "interval": args.interval,
                              "timeout": args.timeout})

        for index in range(args.count):
            ref = str(uuid.uuid4())
            value = f"write-{index + 1}"
            request = Request(args.url.rstrip("/") + "/records",
                              data=json.dumps({"client_ref": ref, "value": value}).encode(),
                              headers={"Content-Type": "application/json"})

            # Persist intent first. An attempt without an outcome remains uncertain.
            save_event(attempts, {"event": "attempt", "client_ref": ref,
                                  "value": value, "at": utc_now()})
            start = time.perf_counter()
            status = None
            error = None
            try:
                with urlopen(request, timeout=args.timeout) as response:
                    status = response.status
                    result = json.load(response)
                ack_at = utc_now()
                if not isinstance(result, dict):
                    raise ValueError("Response is not a record")
                if type(result["id"]) is not int or result["id"] < 1:
                    raise ValueError("Invalid record ID")
                stored = datetime.fromisoformat(result["stored_at"])
                if stored.tzinfo is None:
                    raise ValueError("Missing stored_at timezone")
                if result.get("client_ref", ref) != ref or result.get("value", value) != value:
                    raise ValueError("Response does not match the submitted record")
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
                                      "elapsed_seconds": elapsed})
                writer.writerow(row)
                flush(file)
                acknowledged += 1
                print(f"ack {result['id']} {ref} {ack_at}", flush=True)
            else:
                unacknowledged += 1
                save_event(attempts, {"event": "unacknowledged", "client_ref": ref,
                                      "at": utc_now(), "error_type": error,
                                      "http_status": status, "elapsed_seconds": elapsed})
                print(f"unacknowledged {ref}: {error}; commit outcome is unconfirmed", flush=True)

            if index + 1 < args.count:
                time.sleep(args.interval)

        save_event(attempts, {"event": "run_end", "at": utc_now(),
                              "acknowledged": acknowledged, "unacknowledged": unacknowledged})
    print(f"Acknowledged: {acknowledged}; unacknowledged: {unacknowledged}")
    print(f"Acknowledgements: {log_path}")
    print(f"Attempt journal: {attempts_path}")


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        raise SystemExit("Stopped. Any attempt without an outcome remains uncertain; keep both logs.")
