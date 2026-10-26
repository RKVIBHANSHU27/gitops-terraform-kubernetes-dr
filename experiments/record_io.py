"""Read record JSON incrementally and index it on disk using only the standard library."""

import hashlib
import io
import json
import os
import sqlite3
import tempfile
from contextlib import contextmanager
from pathlib import Path
from urllib.request import urlopen

FIELDS = ("id", "client_ref", "value", "stored_at")
SAMPLE_LIMIT = 1000


def sha256_file(path):
    digest = hashlib.sha256()
    # Hash in chunks rather than loading the entire backup into memory.
    with Path(path).open("rb") as file:
        for block in iter(lambda: file.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


class JSONReader:
    """A bounded reader for a JSON array, or an object containing a records array."""

    def __init__(self, file):
        self.file = file
        self.buffer = ""
        self.eof = False
        self.decoder = json.JSONDecoder(object_pairs_hook=self.unique_object)

    # Reject duplicate JSON keys instead of silently replacing values
    @staticmethod
    def unique_object(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError(f"Duplicate JSON key: {key}")
            result[key] = value
        return result

    # Read another chunk into the parser buffer.
    def fill(self):
        part = self.file.read(8192)
        self.buffer += part
        self.eof = not part

    # Skip whitespace and return the next available character
    def peek(self):
        while True:
            self.buffer = self.buffer.lstrip(" \t\r\n")
            if self.buffer or self.eof:
                return self.buffer[:1]
            self.fill()

    # Consume the expected JSON delimiter.
    def take(self, character):
        if self.peek() != character:
            raise ValueError(f"Incomplete or invalid records JSON: expected {character!r}")
        self.buffer = self.buffer[1:]

    # Decode a complete value, reading more data when needed
    def value(self):
        self.peek()
        while True:
            try:
                value, end = self.decoder.raw_decode(self.buffer)
                # A number at a chunk boundary could be an incomplete number.
                incomplete = end == len(self.buffer) or self.buffer[end] not in " \t\r\n,:]}"
                if incomplete and not self.eof:
                    if len(self.buffer) > 1024 * 1024:
                        raise ValueError("Oversized JSON item")
                    self.fill()
                    continue
                if end < len(self.buffer) and self.buffer[end] not in " \t\r\n,:]}":
                    raise ValueError("Invalid JSON value boundary")
                self.buffer = self.buffer[end:]
                return value
            except json.JSONDecodeError:
                if self.eof or len(self.buffer) > 1024 * 1024:
                    raise ValueError("Invalid, truncated, or oversized JSON item") from None
                self.fill()

    # Yield one record at a time from the JSON array.
    def array(self):
        self.take("[")
        if self.peek() != "]":
            while True:
                row = self.value()
                if not isinstance(row, dict):
                    raise ValueError("Each recovered record must be a JSON object")
                yield row
                if self.peek() == "]":
                    break
                self.take(",")
        self.take("]")

    # Accept a records array directly or inside a JSON object.
    def records(self):
        if self.peek() == "[":
            yield from self.array()
        else:
            self.take("{")
            keys = set()
            if self.peek() != "}":
                while True:
                    key = self.value()
                    if not isinstance(key, str) or key in keys:
                        raise ValueError("Invalid or duplicate top-level JSON key")
                    keys.add(key)
                    self.take(":")
                    if key == "records":
                        yield from self.array()
                    else:
                        self.value()  # Small metadata fields in existing evidence files.
                    if self.peek() == "}":
                        break
                    self.take(",")
            self.take("}")
            if "records" not in keys:
                raise ValueError("JSON object has no records array")
        if self.peek():
            raise ValueError("Unexpected content after records JSON")


# Stream the application export without loading one large list.
@contextmanager
def records_from_url(url, timeout=30):
    with urlopen(url.rstrip("/") + "/records", timeout=timeout) as response:
        with io.TextIOWrapper(response, encoding="utf-8-sig") as text:
            yield JSONReader(text).records()


# Read saved exports through the same streaming parser.
@contextmanager
def records_from_file(path):
    with Path(path).open(encoding="utf-8-sig") as file:
        yield JSONReader(file).records()


def write_records(path, records, metadata=None):
    """Write a complete JSON evidence file without constructing one large list."""
    with Path(path).open("x", encoding="utf-8") as file:
        file.write('{"records":[\n')
        first = True
        for row in records:
            if not first:
                file.write(',\n')
            file.write(json.dumps(row, ensure_ascii=True))
            first = False
        file.write('\n]')
        for key, value in (metadata or {}).items():
            if key == "records":
                raise ValueError("Metadata cannot replace records")
            file.write(',' + json.dumps(key) + ':' + json.dumps(value))
        file.write('}\n')
        file.flush()
        os.fsync(file.fileno())


class RecordIndex:
    """Temporary SQLite index; memory use does not scale with the recovered dataset."""

    # Create a temporary disk index with a limited SQLite cache.
    def __enter__(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="dr-records-")
        try:
            self.db = sqlite3.connect(str(Path(self.temporary.name) / "records.sqlite3"), uri=True)
            self.db.execute("PRAGMA cache_size=-4096")
            self.db.execute("PRAGMA temp_store=FILE")
            self.db.execute("""CREATE TABLE recovered (
                client_ref TEXT PRIMARY KEY, id INTEGER NOT NULL,
                value TEXT, stored_at TEXT NOT NULL, occurrences INTEGER NOT NULL
            )""")
            self.total = 0
            return self
        except BaseException:
            self.temporary.cleanup()
            raise

    # Close the index before removing its temporary files.
    def __exit__(self, *args):
        self.db.close()
        self.temporary.cleanup()

    # Validate incoming records and index them by client reference.
    def load(self, records, require_value=True, evidence_path=None):
        def ingest():
            for row in records:
                required = set(FIELDS) if require_value else {"id", "client_ref", "stored_at"}
                if not isinstance(row, dict) or not required.issubset(row):
                    raise ValueError("Recovered record is missing required fields")
                if type(row["id"]) is not int or row["id"] < 1:
                    raise ValueError("Recovered ID must be a positive integer")
                if not isinstance(row["client_ref"], str) or not row["client_ref"]:
                    raise ValueError("Recovered client_ref must be a non-empty string")
                if not isinstance(row["stored_at"], str):
                    raise ValueError("Recovered stored_at must be a string")
                if "value" in row and not isinstance(row["value"], str):
                    raise ValueError("Recovered value must be a string")
                # Count repeated references while retaining their record details.
                self.db.execute("""INSERT INTO recovered VALUES (?, ?, ?, ?, 1)
                    ON CONFLICT(client_ref) DO UPDATE SET id=excluded.id,
                    value=excluded.value, stored_at=excluded.stored_at,
                    occurrences=recovered.occurrences+1""",
                    (row["client_ref"], row["id"], row.get("value"), row["stored_at"]))
                self.total += 1
                yield row
        # Commit the index and optionally retain the streamed export.
        with self.db:
            if evidence_path is not None:
                write_records(evidence_path, ingest())
            else:
                for _ in ingest():
                    pass

    # Return a matching record and its occurrence count.
    def lookup(self, ref):
        row = self.db.execute("SELECT id, client_ref, value, stored_at, occurrences "
                              "FROM recovered WHERE client_ref=?", (ref,)).fetchone()
        return (dict(zip(FIELDS, row[:4])), row[4]) if row else (None, 0)

    # Count all matches but retain only a limited list of examples.
    def sample(self, query):
        cursor = self.db.execute(query)
        examples, count = [], 0
        for row in cursor:
            count += 1
            if len(examples) < SAMPLE_LIMIT:
                examples.append(row[0])
        return examples, count

    # Find references that appeared more than once.
    def duplicates(self):
        return self.sample("SELECT client_ref FROM recovered WHERE occurrences>1 ORDER BY client_ref")

    # Read indexed records in ID order, retaining duplicate occurrences.
    def rows(self):
        for row in self.db.execute("SELECT id, client_ref, value, stored_at, occurrences FROM recovered ORDER BY id"):
            for _ in range(row[4]):
                yield dict(zip(FIELDS, row[:4]))
