"""Compare an external acknowledgement log with records in a recovered app."""

import argparse
import csv
import json
from datetime import datetime
from urllib.request import urlopen


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--url", default="http://localhost:8080")
    parser.add_argument("--log", required=True)
    parser.add_argument("--failure-at", required=True,
                        help="UTC failure timestamp, e.g. 2026-10-15T14:30:00+00:00")
    args = parser.parse_args()
    failure = datetime.fromisoformat(args.failure_at)
    if failure.tzinfo is None:
        parser.error("failure-at must include a timezone")
    with open(args.log, newline="", encoding="utf-8") as file:
        acknowledgements = list(csv.DictReader(file))
    with urlopen(args.url.rstrip("/") + "/records", timeout=10) as response:
        recovered = json.load(response)["records"]
    surviving = {row["client_ref"] for row in recovered}
    before_failure = [row for row in acknowledgements
                      if datetime.fromisoformat(row["ack_at"]) <= failure]
    lost = [row for row in before_failure if row["client_ref"] not in surviving]
    retained = [row for row in before_failure if row["client_ref"] in surviving]
    latest = max(retained, key=lambda row: row["ack_at"], default=None)
    print(f"Acknowledged before failure: {len(before_failure)}")
    print(f"Missing after recovery: {len(lost)}")
    print("Missing client_ref values: " + ", ".join(row["client_ref"] for row in lost))
    if latest:
        gap = (failure - datetime.fromisoformat(latest["ack_at"])).total_seconds()
        print(f"Latest surviving acknowledgement: {latest['ack_at']}")
        print(f"Observed recovery-point gap: {gap:.3f} seconds")
    else:
        print("No pre-failure acknowledged record survived; gap is not measurable "
              "from this trial log alone")


if __name__ == "__main__":
    main()
