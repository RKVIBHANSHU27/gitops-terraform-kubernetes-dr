"""Compare logged acknowledgements with recovered records; save measurement evidence."""

import argparse
import csv
import json
from datetime import datetime, timezone
from pathlib import Path
from http.client import HTTPException
import sqlite3

from record_io import RecordIndex, SAMPLE_LIMIT, records_from_file, records_from_url


# Require timezone information before comparing acknowledgement times.
def timestamp(value):
    result = datetime.fromisoformat(value)
    if result.tzinfo is None or result.utcoffset() is None:
        raise ValueError("Every timestamp must include a timezone.")
    return result.astimezone(timezone.utc)


# Compare logged writes against the recovered record index
def compare(acknowledgements, recovered, failure):
    # Validate required acknowledgement fields.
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

    # Check timestamp order before applying the fault cutoff.
    times = [timestamp(row["ack_at"]) for row in acknowledgements]
    if any(later < earlier for earlier, later in zip(times, times[1:])):
        raise ValueError("Acknowledgement times go backwards. Check the client clock/log.")
    for row in acknowledgements:
        if not row["id"] or not row["stored_at"]:
            raise ValueError("Acknowledgement ID or stored_at is empty.")
        timestamp(row["stored_at"])

    duplicates, duplicate_count = recovered.duplicates()
    # Evaluate only writes acknowledged before the supplied fault cutoff.
    before = [(row, when) for row, when in zip(acknowledgements, times) if when <= failure]
    missing, changed, verified = [], [], []
    matched = []

    # Match each acknowledged write by its unique reference.
    for row, when in before:
        ref = row["client_ref"]
        actual, occurrences = recovered.lookup(ref)
        good = False
        if actual is None:
            missing.append(ref)
        elif occurrences == 1:
            good = (str(actual["id"]) == str(row["id"])
                    and actual["stored_at"] == row["stored_at"])
            if check_values:
                good = good and actual.get("value") == row["value"]
            if good:
                verified.append((row, when))
            else:
                changed.append(ref)
        matched.append(good)

    # Find the surviving prefix so earlier gaps are not hidden.
    prefix_length = 0
    for good in matched:
        if not good:
            break
        prefix_length += 1

    has_holes = any(matched[prefix_length:])
    latest = verified[-1] if verified else None
    prefix_end = before[prefix_length - 1] if prefix_length else None

    # Calculate the acknowledgement gap only when a recovery point exists.
    def gap(record):
        return round((failure - record[1]).total_seconds(), 3) if record else None

    # Classify the observed loss and integrity outcome.
    if not before:
        outcome = "no_pre_failure_acknowledgements"
    elif changed or duplicate_count:
        outcome = "integrity_issue"
    elif not missing:
        outcome = "no_observed_loss"
    elif has_holes:
        outcome = "non_contiguous_loss"
    elif not verified:
        outcome = "no_logged_records_recovered"
    else:
        outcome = "trailing_records_lost"

    # Return counts, reference lists and recovery-point gaps.
    return {
        "checked_at_utc": datetime.now(timezone.utc).isoformat(),
        "failure_at_utc": failure.isoformat(),
        "outcome": outcome,
        "acknowledged_before_failure": len(before),
        "acknowledged_after_failure_excluded": len(acknowledgements) - len(before),
        "recovered_records_total": recovered.total,
        "verified_pre_failure_records": len(verified),
        "missing_records": len(missing),
        "missing_client_refs": missing,
        "changed_client_refs": changed,
        "duplicate_recovered_client_refs": duplicates,
        "duplicate_reference_count": duplicate_count,
        "duplicate_reference_list_truncated": duplicate_count > SAMPLE_LIMIT,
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


# Read comparison inputs and save a new result file.
def main():
    # Read command-line options for this operation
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
        source = (records_from_file(args.records) if args.records else
                  records_from_url(args.url or "http://localhost:8080", timeout=30))
        # Index recovered records on disk for comparison.
        with RecordIndex() as recovered:
            with source as records:
                recovered.load(records, require_value=False)
            result = compare(acknowledgements, recovered, failure)
        text = json.dumps(result, indent=2)
        if args.output:
            with open(args.output, "x", encoding="utf-8") as file:
                file.write(text + "\n")
        print(text)
    except (OSError, HTTPException, ValueError, KeyError, TypeError, sqlite3.Error) as exc:
        parser.exit(2, f"Comparison failed: {exc}\n")


if __name__ == "__main__":
    main()
