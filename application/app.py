"""A small SQLite app for testing disaster recovery."""

import json
import os
import sqlite3
from datetime import datetime, timezone
from html import escape
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4
from contextlib import contextmanager

DB_PATH = os.environ.get("DB_PATH", "data/records.sqlite3")


# Database setup

@contextmanager
def connect():
    db = sqlite3.connect(DB_PATH, timeout=10)
    try:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA synchronous=FULL")
        with db:
            yield db
    finally:
        db.close()


def initialize():
    os.makedirs(os.path.dirname(DB_PATH) or ".", exist_ok=True)
    with connect() as db:
        db.execute("""
            CREATE TABLE IF NOT EXISTS records (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                client_ref TEXT NOT NULL UNIQUE,
                value TEXT NOT NULL,
                stored_at TEXT NOT NULL
            )
        """)


# A plain HTML page: Python builds the table from the saved records.

def make_page(records):
    rows = ""
    for record in reversed(records):
        rows += (
            f"<tr><td>{record['id']}</td>"
            f"<td>{escape(record['client_ref'])}</td>"
            f"<td>{escape(record['value'])}</td>"
            f"<td>{escape(record['stored_at'])}</td></tr>"
        )
    if not rows:
        rows = '<tr><td colspan="4">No records yet.</td></tr>'
    return f"""<!doctype html>
<html lang="en">
<head>
    <meta charset="utf-8">
    <meta name="viewport" content="width=device-width, initial-scale=1">
    <title>Recovery Test App</title>
    <style>
        body {{ font-family: Arial, sans-serif; max-width: 1000px; margin: 30px auto; padding: 15px; }}
        input, button {{ padding: 8px; margin: 5px 0; }}
        table {{ border-collapse: collapse; width: 100%; }}
        th, td {{ border: 1px solid #ccc; padding: 10px; text-align: left; overflow-wrap: anywhere; }}
    </style>
</head>
<body>
    <h1>Recovery Test App</h1>
    <p>Save test records and check them after recovery.</p>
    <form method="post" action="/records">
        <label for="value">Record value:</label>
        <input id="value" name="value" required maxlength="4096" placeholder="Enter a test value">
        <input type="hidden" name="client_ref" value="web-{uuid4()}">
        <button type="submit">Save record</button>
    </form>
    <h2>Saved records ({len(records)})</h2>
    <p><a href="/">Refresh records</a></p>
    <div style="overflow-x: auto">
        <table>
            <tr><th>ID</th><th>Reference</th><th>Value</th><th>Stored at (UTC)</th></tr>
            {rows}
        </table>
    </div>
</body>
</html>"""


# HTTP requests: the page and experiment scripts use the same database.

class Handler(BaseHTTPRequestHandler):
    def respond(self, status, data, content_type="application/json"):
        text = json.dumps(data) if content_type == "application/json" else data
        body = text.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", content_type + "; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        path = urlsplit(self.path).path
        try:
            with connect() as db:
                if path in ("/", "/index.html", "/records"):
                    rows = db.execute("SELECT * FROM records ORDER BY id").fetchall()
                    records = [dict(row) for row in rows]
                    if path == "/records":
                        return self.respond(200, {"records": records})
                    return self.respond(200, make_page(records), "text/html")
                if path == "/latest":
                    row = db.execute("SELECT * FROM records ORDER BY id DESC LIMIT 1").fetchone()
                    return self.respond(200, {"record": dict(row) if row else None})
                if path == "/status":
                    row = db.execute("SELECT COUNT(*) AS count, MAX(id) AS latest_id FROM records").fetchone()
                    return self.respond(200, dict(row))
                if path == "/healthz":
                    db.execute("SELECT 1")
                    return self.respond(200, {"status": "ok"})
        except sqlite3.Error:
            return self.respond(503, {"error": "database unavailable"})
        self.respond(404, {"error": "not found"})

    def do_POST(self):
        if urlsplit(self.path).path != "/records":
            return self.respond(404, {"error": "not found"})
        is_form = self.headers.get_content_type() == "application/x-www-form-urlencoded"
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length <= 16384:
                return self.respond(413, {"error": "request too large or empty"})
            body = self.rfile.read(length).decode("utf-8")
            if is_form:
                form = parse_qs(body)
                item = {key: values[0] for key, values in form.items()}
            else:
                item = json.loads(body)
            ref, value = item["client_ref"], item["value"]
            if not isinstance(ref, str) or not 1 <= len(ref) <= 128:
                raise ValueError("reference must contain 1 to 128 characters")
            if not isinstance(value, str) or not 1 <= len(value) <= 4096:
                raise ValueError("value must contain 1 to 4096 characters")
        except (ValueError, KeyError, TypeError):
            return self.respond(400, {"error": "provide a valid client_ref and value"})

        stored_at = datetime.now(timezone.utc).isoformat(timespec="milliseconds")
        try:
            with connect() as db:
                result = db.execute(
                    "INSERT INTO records (client_ref, value, stored_at) VALUES (?, ?, ?)",
                    (ref, value, stored_at),
                )
                record_id = result.lastrowid
        except sqlite3.IntegrityError:
            return self.respond(409, {"error": "client_ref already exists"})
        except sqlite3.Error:
            return self.respond(503, {"error": "database unavailable"})
        if is_form:
            self.send_response(303)
            self.send_header("Location", "/")
            self.send_header("Content-Length", "0")
            self.end_headers()
        else:
            self.respond(201, {"id": record_id, "client_ref": ref,
                               "value": value, "stored_at": stored_at})


if __name__ == "__main__":
    initialize()
    port = int(os.environ.get("PORT", "8080"))
    print(f"Open http://localhost:{port}", flush=True)
    ThreadingHTTPServer(("0.0.0.0", port), Handler).serve_forever()
