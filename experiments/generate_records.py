"""Create a numbered setup dataset and save write evidence outside EC2."""

import argparse
import json
import os
from datetime import datetime, timezone
from pathlib import Path
from urllib.request import Request, urlopen


def now():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def request(base_url, path, item=None):
    body = json.dumps(item).encode("utf-8") if item is not None else None
    req = Request(base_url + path, data=body,
                  headers={"Content-Type": "application/json"})
    with urlopen(req, timeout=20) as response:
        return response.status, json.load(response)


def save_json(path, data):
    with path.open("w", encoding="utf-8") as handle:
        json.dump(data, handle, indent=2)
        handle.write("\n")
        handle.flush()
        os.fsync(handle.fileno())


def validate_records(records, expected):
    seen = set()
    for record in records:
        ref = record["client_ref"]
        if ref not in expected or ref in seen:
            raise ValueError(f"Unexpected or duplicate reference: {ref}")
        number = expected[ref]
        if record["id"] != number or record["value"] != f"Record {number}":
            raise ValueError(f"Record does not match the setup dataset: {ref}")
        seen.add(ref)
    return seen


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", required=True)
    parser.add_argument("--count", type=int, default=600)
    parser.add_argument("--out-dir", default="evidence/setup-600")
    args = parser.parse_args()
    if args.count < 1:
        parser.error("--count must be positive")

    base_url = args.url.rstrip("/")
    output = Path(args.out_dir)
    output.mkdir(parents=True, exist_ok=True)
    expected = {f"setup-{number:03d}": number
                for number in range(1, args.count + 1)}

    _, data = request(base_url, "/records")
    existing = validate_records(data["records"], expected)
    initial = output / "initial-records.json"
    if not initial.exists():
        save_json(initial, {"url": base_url, "observed_at": now(),
                            "records": data["records"]})
    print(f"Existing records verified: {len(existing)}", flush=True)

    created = 0
    with (output / "acknowledged-writes.jsonl").open(
            "a", encoding="utf-8") as ledger:
        for ref, number in expected.items():
            if ref in existing:
                continue
            item = {"client_ref": ref, "value": f"Record {number}"}
            started = now()
            status, record = request(base_url, "/records", item)
            acknowledged = now()
            if status != 201:
                raise ValueError(f"Expected HTTP 201 for {ref}, received {status}")
            event = {"request_started_at": started,
                     "acknowledged_at": acknowledged,
                     "http_status": status, "request": item, "response": record}
            ledger.write(json.dumps(event) + "\n")
            ledger.flush()
            os.fsync(ledger.fileno())
            validate_records([record], expected)
            if record["client_ref"] != ref:
                raise ValueError(f"Response reference differs from request: {ref}")
            created += 1
            if number % 100 == 0:
                print(f"Reached record {number}", flush=True)

    _, final = request(base_url, "/records")
    actual = validate_records(final["records"], expected)
    if actual != set(expected):
        raise ValueError(f"Dataset incomplete: {len(actual)} of {args.count}")
    save_json(output / "verified-records.json",
              {"url": base_url, "verified_at": now(), "records": final["records"]})
    print(f"New acknowledged writes: {created}")
    print(f"Verified total: {len(actual)} records; IDs, references and values checked.")
    print(f"Evidence saved in: {output.resolve()}")


if __name__ == "__main__":
    main()
