"""Compare logged acknowledgements with recovered records; save measurement evidence."""

import argparse
import csv
import json
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from urllib.request import urlopen


def timestamp(value):
    result = datetime.fromisoformat(value)
    if result.tzinfo is None or result.utcoffset() is None:
        raise ValueError("Every timestamp must include a timezone.")
    return result.astimezone(timezone.utc)


def compare(acknowledgements, recovered, failure):
    required = {"client_ref", "id", "stored_at", "ack_at"}
    if any(not required.issubset(row) for row in acknowledgements):
        raise ValueError("Acknowledgement log is missing required fields.")
    check_values = bool(acknowledgements) and all("value" in row for row in acknowledgements)
    if any("value" in row for row in acknowledgements) and not check_values:
        raise ValueError("The value column must be present for every acknowledgement or none.")
    if check_values and any(not isinstance(row["value"], str) for row in acknowledgements):
        raise ValueError("Acknowledgement value fields must be strings.")
    refs = [row["client_ref"] for row in acknowledgements]
    if any(not isinstance(ref, str) or not ref for ref in refs):
        raise ValueError("Acknowledgement client_ref values must be non-empty strings.")
    if len(refs) != len(set(refs)):
        raise ValueError("Acknowledgement log contains duplicate client_ref values.")

    times = [timestamp(row["ack_at"]) for row in acknowledgements]
    if any(later < earlier for earlier, later in zip(times, times[1:])):
        raise ValueError("Acknowledgement times go backwards. Check the client clock/log.")
    for row in acknowledgements:
        if not row["id"] or not row["stored_at"]:
            raise ValueError("Acknowledgement ID or stored_at is empty.")
        timestamp(row["stored_at"])

    if not isinstance(recovered, list):
        raise ValueError("Recovered records must be a JSON list.")
    for row in recovered:
        if not isinstance(row, dict) or not {"client_ref", "id", "stored_at"}.issubset(row):
            raise ValueError("Recovered record is missing required fields.")
        if not isinstance(row["client_ref"], str) or not row["client_ref"]:
            raise ValueError("Recovered client_ref values must be non-empty strings.")

    counts = Counter(row["client_ref"] for row in recovered)
    duplicates = sorted(ref for ref, count in counts.items() if count > 1)
    records = {row["client_ref"]: row for row in recovered}
    before = [(row, when) for row, when in zip(acknowledgements, times) if when <= failure]
    missing, changed, verified = [], [], []
    matched = []

    for row, when in before:
        ref = row["client_ref"]
        actual = records.get(ref)
        good = False
        if actual is None:
            missing.append(ref)
        elif counts[ref] == 1:
            good = (str(actual["id"]) == str(row["id"])
                    and actual["stored_at"] == row["stored_at"])
            if check_values:
                good = good and actual.get("value") == row["value"]
            if good:
                verified.append((row, when))
            else:
                changed.append(ref)
        matched.append(good)

    prefix_length = 0
    for good in matched:
        if not good:
            break
        prefix_length += 1

    has_holes = any(matched[prefix_length:])
    latest = verified[-1] if verified else None
    prefix_end = before[prefix_length - 1] if prefix_length else None

    def gap(record):
        return round((failure - record[1]).total_seconds(), 3) if record else None

    if not before:
        outcome = "no_pre_failure_acknowledgements"
    elif changed or duplicates:
        outcome = "integrity_issue"
    elif not missing:
        outcome = "no_observed_loss"
    elif has_holes:
        outcome = "non_contiguous_loss"
    elif not verified:
        outcome = "no_logged_records_recovered"
    else:
        outcome = "trailing_records_lost"

    return {
        "checked_at_utc": datetime.now(timezone.utc).isoformat(),
        "failure_at_utc": failure.isoformat(),
        "outcome": outcome,
        "acknowledged_before_failure": len(before),
        "acknowledged_after_failure_excluded": len(acknowledgements) - len(before),
        "recovered_records_total": len(recovered),
        "verified_pre_failure_records": len(verified),
        "missing_records": len(missing),
        "missing_client_refs": missing,
        "changed_client_refs": changed,
        "duplicate_recovered_client_refs": duplicates,
        "has_gaps_before_later_verified_records": has_holes,
        "verified_prefix_records": prefix_length,
        "latest_verified_ack_at": latest[0]["ack_at"] if latest else None,
        "latest_verified_ack_gap_seconds": gap(latest),
        "verified_prefix_end_ack_at": prefix_end[0]["ack_at"] if prefix_end else None,
        "verified_prefix_ack_gap_seconds": gap(prefix_end),
        "fields_checked": ["client_ref", "id", "stored_at"] + (["value"] if check_values else []),
        "measurement_notes": [
            "Gaps use client acknowledgement times, not database commit or backup snapshot times.",
            "A positive timestamp gap can occur with no lost records when writes were idle.",
            "Missing or changed earlier records cannot be summarized by the latest surviving timestamp.",
            "Null gaps mean no suitable logged recovery point was observed; they do not mean zero.",
            "Only logged acknowledgements are evaluated; unacknowledged attempts require separate journal analysis.",
            "Record values were checked." if check_values else "Record values were not checked: the log has no value column or no records.",
            "Failure and acknowledgement timestamps must use the same client clock or verified synchronized clocks."
        ]
    }


def main():
    parser = argparse.ArgumentParser()
    source = parser.add_mutually_exclusive_group()
    source.add_argument("--url", help="Recovered application URL; default http://localhost:8080")
    source.add_argument("--records", help="Saved records JSON: a list or an object containing records")
    parser.add_argument("--log", required=True, help="External acknowledgement CSV")
    parser.add_argument("--failure-at", required=True, help="Timezone-aware failure timestamp")
    parser.add_argument("--output", help="New JSON result file; existing files are not overwritten")
    args = parser.parse_args()

    try:
        failure = timestamp(args.failure_at)
        if args.output and Path(args.output).exists():
            raise ValueError("Output already exists; choose a new file.")
        with open(args.log, newline="", encoding="utf-8-sig") as file:
            reader = csv.DictReader(file)
            if not {"client_ref", "id", "stored_at", "ack_at"}.issubset(reader.fieldnames or []):
                raise ValueError("Acknowledgement CSV is missing required columns.")
            acknowledgements = list(reader)
        if args.records:
            payload = json.loads(Path(args.records).read_text(encoding="utf-8-sig"))
        else:
            url = (args.url or "http://localhost:8080").rstrip("/")
            with urlopen(url + "/records", timeout=30) as response:
                payload = json.load(response)
        recovered = payload["records"] if isinstance(payload, dict) else payload
        result = compare(acknowledgements, recovered, failure)
        text = json.dumps(result, indent=2)
        if args.output:
            with open(args.output, "x", encoding="utf-8") as file:
                file.write(text + "\n")
        print(text)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        parser.exit(2, f"Comparison failed: {exc}\n")


if __name__ == "__main__":
    main()
