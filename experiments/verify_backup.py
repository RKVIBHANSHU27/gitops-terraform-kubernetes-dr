"""Check that the application contains every record from a SQLite backup."""

import argparse
import hashlib
import json
import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from urllib.request import urlopen

FIELDS = ("id", "client_ref", "value", "stored_at")


def compare_records(expected, recovered):
    by_ref = {}
    duplicates = []
    for row in recovered:
        ref = row["client_ref"]
        if ref in by_ref:
            duplicates.append(ref)
        by_ref[ref] = {field: row[field] for field in FIELDS}

    expected_refs = {row["client_ref"] for row in expected}
    missing = []
    changed = []
    for row in expected:
        ref = row["client_ref"]
        if ref not in by_ref:
            missing.append(ref)
        elif by_ref[ref] != row:
            changed.append(ref)

    return {
        "backup_records": len(expected),
        "application_records": len(recovered),
        "missing_client_refs": missing,
        "changed_client_refs": changed,
        "duplicate_client_refs": duplicates,
        "additional_records": len(set(by_ref) - expected_refs),
        "backup_records_verified": not (missing or changed or duplicates),
    }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--backup", required=True, type=Path)
    parser.add_argument("--url", required=True)
    parser.add_argument("--output-dir", required=True, type=Path)
    args = parser.parse_args()

    if args.output_dir.exists():
        parser.error("Output directory already exists; use a new evidence directory.")

    backup = args.backup.resolve()
    with closing(sqlite3.connect(backup.as_uri() + "?mode=ro", uri=True)) as db:
        if db.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
            raise RuntimeError("Backup integrity check failed")
        db.row_factory = sqlite3.Row
        expected = [dict(row) for row in db.execute(
            "SELECT id, client_ref, value, stored_at FROM records ORDER BY id"
        )]

    with urlopen(args.url.rstrip("/") + "/records", timeout=15) as response:
        recovered = json.load(response)["records"]

    result = compare_records(expected, recovered)
    result["checked_at_utc"] = datetime.now(timezone.utc).isoformat()
    result["backup_sha256"] = hashlib.sha256(backup.read_bytes()).hexdigest()
    result["fields_checked"] = list(FIELDS)

    args.output_dir.mkdir(parents=True)
    (args.output_dir / "recovered-records.json").write_text(
        json.dumps({"records": recovered}, indent=2), encoding="utf-8"
    )
    (args.output_dir / "verification.json").write_text(
        json.dumps(result, indent=2), encoding="utf-8"
    )

    print(json.dumps(result, indent=2))
    raise SystemExit(0 if result["backup_records_verified"] else 1)


if __name__ == "__main__":
    main()
