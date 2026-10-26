"""Create a numbered setup dataset and save write evidence outside EC2."""

import argparse
import json
import os
from datetime import datetime, timezone
from pathlib import Path
from urllib.request import Request, urlopen

from record_io import RecordIndex, records_from_url, write_records


def now():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


# Send a setup request and decode its JSON response.
def request(base_url, path, item=None):
    body = json.dumps(item).encode("utf-8") if item is not None else None
    req = Request(base_url + path, data=body,
                  headers={"Content-Type": "application/json"})
    with urlopen(req, timeout=20) as response:
        return response.status, json.load(response)


# Check that each row follows the numbered setup dataset.
def validate_record(record, count):
    number = record["id"]
    if type(number) is not int or not 1 <= number <= count:
        raise ValueError("Unexpected setup record ID")
    if record["client_ref"] != f"setup-{number:03d}" or record["value"] != f"Record {number}":
        raise ValueError(f"Record does not match the setup dataset: {record['client_ref']}")


# Stream setup records into a temporary index for validation.
def load_setup(index, url, count):
    with records_from_url(url, timeout=30) as records:
        def checked():
            for record in records:
                validate_record(record, count)
                yield record
        index.load(checked())
    if index.duplicates()[1]:
        raise ValueError("Duplicate setup references")


# Validate, complete and save evidence for the setup dataset.
def main():
    # Read command-line options for this operation.
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", required=True)
    parser.add_argument("--count", type=int, default=600)
    parser.add_argument("--out-dir", default="evidence/setup-600")
    # Read the endpoint, target count and evidence location.
    args = parser.parse_args()
    if args.count < 1:
        parser.error("--count must be positive")

    base_url = args.url.rstrip("/")
    output = Path(args.out_dir)
    output.mkdir(parents=True, exist_ok=True)
    if (output / "verified-records.json").exists():
        parser.error("Completed setup evidence exists; choose a new output directory.")
    # Validate existing setup rows before adding missing records.
    with RecordIndex() as existing:
        load_setup(existing, base_url, args.count)
        initial = output / "initial-records.json"
        if not initial.exists():
            write_records(initial, existing.rows(), {"url": base_url, "observed_at": now()})
        print(f"Existing records verified: {existing.total}", flush=True)
        create_missing(args, base_url, output, existing)

    # Verify the completed dataset after the writes finish
    with RecordIndex() as final:
        load_setup(final, base_url, args.count)
        if final.total != args.count:
            raise ValueError(f"Dataset incomplete: {final.total} of {args.count}")
        write_records(output / "verified-records.json", final.rows(),
                      {"url": base_url, "verified_at": now()})
        print(f"Verified total: {final.total} records; IDs, references and values checked.")
    print(f"Evidence saved in: {output.resolve()}")


# Send only setup records that are not already present
def create_missing(args, base_url, output, existing):
    created = 0
    with (output / "acknowledged-writes.jsonl").open(
            "a", encoding="utf-8") as ledger:
        for number in range(1, args.count + 1):
            ref = f"setup-{number:03d}"
            # Skip a setup reference already verified in the application.
            if existing.lookup(ref)[0] is not None:
                continue
            item = {"client_ref": ref, "value": f"Record {number}"}
            started = now()
            status, record = request(base_url, "/records", item)
            acknowledged = now()
            if status != 201:
                raise ValueError(f"Expected HTTP 201 for {ref}, received {status}")
            # Record the request, response and acknowledgement time
            event = {"request_started_at": started,
                     "acknowledged_at": acknowledged,
                     "http_status": status, "request": item, "response": record}
            ledger.write(json.dumps(event) + "\n")
            ledger.flush()
            # Persist the acknowledgement before sending the next write.
            os.fsync(ledger.fileno())
            validate_record(record, args.count)
            if record["client_ref"] != ref:
                raise ValueError(f"Response reference differs from request: {ref}")
            created += 1
            if number % 100 == 0:
                print(f"Reached record {number}", flush=True)

    print(f"New acknowledged writes: {created}")


if __name__ == "__main__":
    main()
