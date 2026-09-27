"""Send timestamped writes and keep acknowledgements outside the cluster."""

import argparse
import csv
import json
import os
import time
import uuid
from datetime import datetime, timezone
from urllib.request import Request, urlopen


def utc_now():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--url", default="http://localhost:8080")
    parser.add_argument("--log", required=True, help="CSV path outside the cluster")
    parser.add_argument("--interval", type=float, default=1.0)
    parser.add_argument("--count", type=int, default=60)
    args = parser.parse_args()
    if args.interval < 0 or args.count < 1:
        parser.error("interval must be nonnegative and count must be positive")
    if os.path.exists(args.log):
        parser.error("log already exists; choose a new file for this trial")

    with open(args.log, "x", newline="", encoding="utf-8") as file:
        writer = csv.DictWriter(file, fieldnames=["client_ref", "id", "stored_at", "ack_at"])
        writer.writeheader()
        file.flush()
        os.fsync(file.fileno())
        for index in range(args.count):
            ref = str(uuid.uuid4())
            data = json.dumps({"client_ref": ref, "value": f"write-{index + 1}"}).encode()
            try:
                with urlopen(Request(args.url.rstrip("/") + "/records", data=data,
                                     headers={"Content-Type": "application/json"}), timeout=5) as response:
                    result = json.load(response)
                ack_at = utc_now()
                writer.writerow({"client_ref": ref, "id": result["id"],
                                 "stored_at": result["stored_at"], "ack_at": ack_at})
                file.flush()
                os.fsync(file.fileno())
                print(f"ack {result['id']} {ref} {ack_at}", flush=True)
            except Exception as exc:
                print(f"write failed: {type(exc).__name__}: {exc}", flush=True)
            if index + 1 < args.count:
                time.sleep(args.interval)


if __name__ == "__main__":
    main()
