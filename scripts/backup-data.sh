#!/usr/bin/env bash
# Create and verify a new S3 backup using the saved SQLite backup procedure.
set -euo pipefail

if [[ "$EUID" -ne 0 ]]; then
    echo "Run this script with sudo on the k3s server."
    exit 1
fi
if [[ "$#" -ne 2 ]]; then
    echo "Usage: sudo bash backup-data.sh S3_BACKUP_PREFIX NEW_OUTPUT_DIR"
    exit 1
fi

destination=${1%/}
output_dir=$2
if [[ ! "$destination" =~ ^s3://([a-z0-9.-]+)/(backups/[A-Za-z0-9/_-]+)$ ]]; then
    echo "Use a new S3 prefix such as s3://BUCKET/backups/trial-01."
    exit 1
fi
bucket=${BASH_REMATCH[1]}
prefix=${BASH_REMATCH[2]}
if [[ -e "$output_dir" ]]; then
    echo "Output directory already exists. Choose a new directory."
    exit 1
fi
for tool in k3s aws python3 sha256sum timeout; do
    command -v "$tool" >/dev/null || { echo "Required command is missing: $tool"; exit 1; }
done

kubectl=(k3s kubectl -n thesis-dr)
pod=$("${kubectl[@]}" get pods -l app=dr-test-app \
    --field-selector=status.phase=Running -o jsonpath='{.items[*].metadata.name}')
if [[ -z "$pod" || "$pod" == *" "* ]]; then
    echo "Expected exactly one running application pod. No backup started."
    exit 1
fi
"${kubectl[@]}" wait --for=condition=Ready "pod/$pod" --timeout=60s

mkdir -p "$(dirname "$output_dir")"
mkdir -m 700 "$output_dir"
backup="$output_dir/records-backup.sqlite3"
metadata="$output_dir/backup-metadata.json"
remote_backup="/tmp/thesis-backup-$(python3 -c 'import uuid; print(uuid.uuid4())').sqlite3"
trap 'timeout 10 "${kubectl[@]}" exec "$pod" -c app -- rm -f "$remote_backup" >/dev/null 2>&1 || true' EXIT

# Snapshot with SQLite, not a copy of the live database file.
timeout 180 "${kubectl[@]}" exec -i "$pod" -c app -- python - "$remote_backup" > "$metadata" <<'PYTHON'
import hashlib
import json
import os
import sqlite3
import sys
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

source_path = Path(os.environ.get("DB_PATH", "/data/records.sqlite3")).resolve()
snapshot = Path(sys.argv[1])
snapshot.touch(mode=0o600, exist_ok=False)
with closing(sqlite3.connect(source_path.as_uri() + "?mode=ro", uri=True)) as source:
    with closing(sqlite3.connect(snapshot)) as target:
        started = datetime.now(timezone.utc).isoformat()
        source.backup(target)
        finished = datetime.now(timezone.utc).isoformat()
        if target.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
            raise RuntimeError("Backup integrity check failed")
        count, latest_id = target.execute("SELECT COUNT(*), MAX(id) FROM records").fetchone()
        latest = target.execute("SELECT stored_at FROM records ORDER BY id DESC LIMIT 1").fetchone()
with snapshot.open("rb") as file:
    checksum = hashlib.file_digest(file, "sha256").hexdigest()
print(json.dumps({
    "snapshot_started_at_utc": started,
    "snapshot_finished_at_utc": finished,
    "snapshot_clock": "application pod UTC wall clock",
    "backup_records": count,
    "latest_id": latest_id,
    "latest_record_stored_at": latest[0] if latest else None,
    "backup_sha256": checksum,
    "backup_bytes": snapshot.stat().st_size,
    "sqlite_integrity_verified": True,
    "measurement_note": "Snapshot start/end bound the backup operation; neither is an exact database commit timestamp or measured RPO."
}, indent=2))
PYTHON

"${kubectl[@]}" exec "$pod" -c app -- cat "$remote_backup" > "$backup"
checksum=$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["backup_sha256"])' "$metadata")
printf '%s  %s\n' "$checksum" "$backup" | sha256sum --check

# Conditional uploads refuse to overwrite an existing object at this key.
aws s3api put-object --bucket "$bucket" --key "$prefix/records-backup.sqlite3" \
    --body "$backup" --if-none-match '*' --region eu-west-1 --no-cli-pager \
    > "$output_dir/upload.json"
version=$(python3 -c '
import json, sys
version = json.load(open(sys.argv[1])).get("VersionId")
if not version or version == "null":
    raise SystemExit("Expected a versioned S3 backup; check bucket versioning.")
print(version)
' "$output_dir/upload.json")

aws s3api get-object --bucket "$bucket" --key "$prefix/records-backup.sqlite3" \
    --version-id "$version" --region eu-west-1 --no-cli-pager \
    "$output_dir/download-check.sqlite3" > "$output_dir/download.json"
printf '%s  %s\n' "$checksum" "$output_dir/download-check.sqlite3" | sha256sum --check

python3 - "$metadata" "$destination" "$version" "$pod" <<'PYTHON'
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

path = Path(sys.argv[1])
result = json.loads(path.read_text())
result.update(
    backup_uri=sys.argv[2] + "/records-backup.sqlite3",
    s3_version_id=sys.argv[3], source_pod=sys.argv[4],
    s3_download_verified=True,
    download_verified_at_utc=datetime.now(timezone.utc).isoformat(),
)
path.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
print(json.dumps(result, indent=2))
PYTHON

aws s3api put-object --bucket "$bucket" --key "$prefix/backup-metadata.json" \
    --body "$metadata" --if-none-match '*' --region eu-west-1 --no-cli-pager \
    > "$output_dir/metadata-upload.json"

echo "Backup created and verified: $destination/records-backup.sqlite3"
echo "SHA-256: $checksum"
echo "Evidence saved to: $output_dir"
