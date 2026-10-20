"""Check all backup records using a streamed export and a temporary on-disk index."""

import argparse
import json
import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

from record_io import FIELDS, SAMPLE_LIMIT, RecordIndex, records_from_url, sha256_file


def check_backup(backup):
    with closing(sqlite3.connect(Path(backup).resolve().as_uri() + "?mode=ro", uri=True)) as db:
        if db.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
            raise ValueError("Backup integrity check failed")
        return db.execute("SELECT COUNT(*) FROM records").fetchone()[0]


def compare_index(backup, recovered):
    db = recovered.db
    db.execute("ATTACH DATABASE ? AS backup", (Path(backup).resolve().as_uri() + "?mode=ro",))
    count = db.execute("SELECT COUNT(*) FROM backup.records").fetchone()[0]
    missing, missing_count = recovered.sample("""SELECT b.client_ref FROM backup.records b
        LEFT JOIN recovered r ON r.client_ref=b.client_ref WHERE r.client_ref IS NULL ORDER BY b.id""")
    changed, changed_count = recovered.sample("""SELECT b.client_ref FROM backup.records b
        JOIN recovered r ON r.client_ref=b.client_ref
        WHERE r.id != b.id OR r.value IS NOT b.value OR r.stored_at IS NOT b.stored_at ORDER BY b.id""")
    duplicates, duplicate_count = recovered.duplicates()
    additional = db.execute("""SELECT COUNT(*) FROM recovered r LEFT JOIN backup.records b
        ON b.client_ref=r.client_ref WHERE b.client_ref IS NULL""").fetchone()[0]
    return {
        "backup_records": count,
        "application_records": recovered.total,
        "missing_client_refs": missing,
        "changed_client_refs": changed,
        "duplicate_client_refs": duplicates,
        "missing_records": missing_count,
        "changed_records": changed_count,
        "duplicate_reference_count": duplicate_count,
        "reference_sample_limit": SAMPLE_LIMIT,
        "reference_lists_truncated": any(n > SAMPLE_LIMIT for n in
                                         (missing_count, changed_count, duplicate_count)),
        "additional_records": additional,
        "backup_records_verified": not (missing_count or changed_count or duplicate_count),
    }


def verify_url(backup, url, timeout, evidence_path=None):
    with RecordIndex() as recovered:
        with records_from_url(url, timeout) as records:
            recovered.load(records, evidence_path=evidence_path)
        return compare_index(backup, recovered)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--backup", required=True, type=Path)
    parser.add_argument("--url", required=True)
    parser.add_argument("--output-dir", required=True, type=Path)
    args = parser.parse_args()
    if args.output_dir.exists():
        parser.error("Output directory already exists; use a new evidence directory.")
    backup = args.backup.resolve()
    check_backup(backup)
    digest = sha256_file(backup)
    args.output_dir.mkdir(parents=True, exist_ok=False)
    pending = args.output_dir / "recovered-records.partial.json"
    # A failed download retains a .partial file, never completed verification evidence.
    result = verify_url(backup, args.url, 30, pending)
    pending.rename(args.output_dir / "recovered-records.json")
    result.update(checked_at_utc=datetime.now(timezone.utc).isoformat(),
                  backup_sha256=digest, fields_checked=list(FIELDS))
    with (args.output_dir / "verification.json").open("x", encoding="utf-8") as file:
        json.dump(result, file, indent=2)
        file.write("\n")
    print(json.dumps(result, indent=2))
    raise SystemExit(0 if result["backup_records_verified"] else 1)


if __name__ == "__main__":
    main()
