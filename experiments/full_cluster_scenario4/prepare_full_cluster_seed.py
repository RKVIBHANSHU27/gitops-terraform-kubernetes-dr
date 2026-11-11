#!/usr/bin/env python3
"""Build a 100k SQLite candidate or register an independently verified S3 seed."""

import argparse
from contextlib import closing
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3

# Pin the original one-million-row seed and application manifest revision.
BUCKET = "thesis-dr-backups-853377042744-eu-west-1"
REVISION = "855a3412883f48306c9cdc10e1be07bf7ced99fa"
PINNED_1M = "cd395385b7a27a14c48fdffbf42669e7426973f0ab0bb2ad69e6c0eb8de0b617"


def sha256(path):
    # Hash a file in chunks so a large SQLite seed is not read into memory.
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def check_db(path, count):
    # Require an intact database with exactly the numbered seed IDs.
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        if db.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
            raise ValueError("SQLite integrity check failed")
        actual, low, high = db.execute(
            "SELECT COUNT(*), MIN(id), MAX(id) FROM records"
        ).fetchone()
        if (actual, low, high) != (count, 1, count):
            raise ValueError(f"Expected consecutive IDs 1..{count}; found {actual}, {low}, {high}")


def build(args):
    """Derive the 100k candidate solely from the pinned one-million-row file."""
    # Refuse an unknown source or any existing candidate output.
    if not args.source.is_file() or args.output.exists() or args.metadata.exists():
        raise ValueError("Source missing or an output already exists")
    if sha256(args.source) != PINNED_1M:
        raise ValueError("Source is not the pinned one-million-record seed")
    check_db(args.source, 1_000_000)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.metadata.parent.mkdir(parents=True, exist_ok=True)
    descriptor = os.open(args.output, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    os.close(descriptor)
    # Copy SQLite safely, retain IDs 1..100000, and reset AUTOINCREMENT.
    with closing(sqlite3.connect(args.source.resolve().as_uri() + "?mode=ro", uri=True)) as original:
        with closing(sqlite3.connect(args.output)) as reduced:
            original.backup(reduced)
            reduced.execute("DELETE FROM records WHERE id > ?", (100_000,))
            sequence = reduced.execute("SELECT seq FROM sqlite_sequence WHERE name='records'").fetchone()
            if sequence is None:
                raise ValueError("Source records table has no AUTOINCREMENT sequence")
            reduced.execute("UPDATE sqlite_sequence SET seq=100000 WHERE name='records'")
            reduced.commit()
            reduced.execute("VACUUM")
            if reduced.execute("SELECT seq FROM sqlite_sequence WHERE name='records'").fetchone()[0] != 100_000:
                raise ValueError("Output AUTOINCREMENT sequence is wrong")
    check_db(args.output, 100_000)
    # Record the candidate hash; registration still requires an S3 round trip.
    result = {
        "classification": "candidate_seed; upload and independent S3-download verification required",
        "created_at_utc": datetime.now(timezone.utc).isoformat(),
        "source_sha256": PINNED_1M, "source_records": 1_000_000,
        "seed_sha256": sha256(args.output), "seed_records": 100_000,
        "seed_bytes": args.output.stat().st_size, "sqlite_integrity_verified": True,
        "id_range": [1, 100_000], "next_write_id_expected": 100_001,
    }
    with args.metadata.open("x", encoding="utf-8") as stream:
        json.dump(result, stream, indent=2)
        stream.write("\n")
    return result


def register(args):
    """Verify an exact S3 download receipt and freeze its seed manifest."""
    # Bind the downloaded bytes to the version reported by S3, not only a
    # version typed into the command line. The caller keeps the receipt.
    if (args.output.exists() or not args.downloaded_sqlite.is_file()
            or not args.download_receipt.is_file()
            or not args.s3_uri.startswith(f"s3://{BUCKET}/backups/")
            or not re.fullmatch(r"[a-f0-9]{64}", args.expected_sha256)
            or not args.version_id.strip()):
        raise ValueError("Invalid seed URI, download receipt, checksum, version or existing output")
    receipt = json.loads(args.download_receipt.read_text(encoding="utf-8-sig"))
    if (receipt.get("VersionId") != args.version_id
            or receipt.get("ContentLength") != args.downloaded_sqlite.stat().st_size):
        raise ValueError("S3 download receipt does not match the selected version and file size")
    if args.seed_records == 1_000_000 and args.expected_sha256 != PINNED_1M:
        raise ValueError("One-million seed must match the original pinned checksum")
    actual_hash = sha256(args.downloaded_sqlite)
    if actual_hash != args.expected_sha256:
        raise ValueError("Downloaded seed checksum differs from candidate")
    check_db(args.downloaded_sqlite, args.seed_records)
    # Save one immutable manifest for both host roles to consume.
    result = {
        "seed_records": args.seed_records, "seed_sha256": actual_hash,
        "seed_uri": args.s3_uri, "s3_version_id": args.version_id,
        "application_revision": REVISION, "sqlite_integrity_verified": True,
        "s3_download_verified": True,
        "download_receipt": str(args.download_receipt),
        "verified_at_utc": datetime.now(timezone.utc).isoformat(),
    }
    with args.output.open("x", encoding="utf-8") as out:
        json.dump(result, out, indent=2)
        out.write("\n")
    return result


def main():
    # Keep local seed creation and remote-version verification as explicit modes.
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="action", required=True)
    candidate = sub.add_parser("build-100k", help="Create a local 100k candidate")
    candidate.add_argument("--source", type=Path, required=True)
    candidate.add_argument("--output", type=Path, required=True)
    candidate.add_argument("--metadata", type=Path, required=True)
    frozen = sub.add_parser("register", help="Verify and record an exact S3 seed version")
    frozen.add_argument("--downloaded-sqlite", type=Path, required=True)
    frozen.add_argument("--download-receipt", type=Path, required=True,
                        help="JSON response from aws s3api get-object for this exact version")
    frozen.add_argument("--seed-records", type=int, choices=(100_000, 1_000_000), required=True)
    frozen.add_argument("--expected-sha256", required=True)
    frozen.add_argument("--s3-uri", required=True)
    frozen.add_argument("--version-id", required=True)
    frozen.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    try:
        print(json.dumps(build(args) if args.action == "build-100k" else register(args), indent=2))
    except (OSError, ValueError, sqlite3.Error) as exc:
        parser.exit(2, f"Seed preparation stopped: {exc}\n")


if __name__ == "__main__":
    main()
