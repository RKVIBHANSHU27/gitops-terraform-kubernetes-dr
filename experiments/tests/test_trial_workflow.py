"""Offline checks: local HTTP fixtures only, no AWS calls or cluster changes."""

import csv
from contextlib import closing
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import importlib
import json
from pathlib import Path
import signal
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
from types import SimpleNamespace

EXPERIMENTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(EXPERIMENTS))
export = importlib.import_module("export_monitoring")


# Wait briefly for an asynchronous test condition.
def wait_for(predicate, seconds=5):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.02)
    raise AssertionError("Timed out waiting for test condition")


class WorkflowTest(unittest.TestCase):
    # Create temporary evidence and a local HTTP fixture.
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.children = []
        self.records = [{"id": 1, "client_ref": "seed-1", "value": "one",
                         "stored_at": "2026-01-01T00:00:00+00:00"}]
        self.healthy = True
        self.status = 201
        self.after_post = lambda: None
        self.prom_empty = False
        self.prom_warnings = False
        test = self

        class Handler(BaseHTTPRequestHandler):
            # Suppress routine HTTP messages during tests
            def log_message(self, *args):
                pass

            # Return a controlled response from the fixture server
            def reply(self, status, payload):
                raw = json.dumps(payload).encode()
                self.send_response(status)
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            # Simulate application reads and monitoring responses.
            def do_GET(self):
                if self.path.startswith("/api/v1/query_range"):
                    rows = [] if test.prom_empty else [{"metric": {"role": "worker"}, "values": [[1, "0"]]}]
                    result = {"status": "success", "data": {"resultType": "matrix", "result": rows}}
                    if test.prom_warnings:
                        result["warnings"] = ["fixture warning"]
                    self.reply(200, result)
                elif self.path == "/healthz":
                    self.reply(200 if test.healthy else 503, {"status": "ok" if test.healthy else "down"})
                else:
                    self.reply(200, {"records": test.records})

            # Simulate record creation and response failures.
            def do_POST(self):
                payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                row = {**payload, "id": len(test.records) + 1,
                       "stored_at": datetime.now(timezone.utc).isoformat()}
                test.records.append(row)
                test.after_post()
                self.reply(test.status, row)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        self.url_file = self.root / "url.txt"
        self.url_file.write_text(self.url)

    # Finish child processes before deleting temporary evidence
    def tearDown(self):
        for child in self.children:
            if child.poll() is None:
                child.kill()
            child.communicate(timeout=5)
        self.server.shutdown()
        self.server.server_close()
        self.thread.join()
        self.temp.cleanup()

    # Run the real command-line script against local fixture
    def run_tool(self, tool, *args, background=False):
        command = [sys.executable, str(EXPERIMENTS / tool), *map(str, args)]
        if background:
            child = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
            self.children.append(child)
            return child
        return subprocess.run(command, capture_output=True, text=True, timeout=10)

    # Start the writer with the test endpoint and evidence paths.
    def writer(self, *args, background=False):
        return self.run_tool("write_load.py", "--url-file", self.url_file,
                             "--log", self.root / "ack.csv", "--interval", "0.02", *args, background=background)

    # Load the acknowledgement rows produced by a test.
    def rows(self):
        with (self.root / "ack.csv").open(newline="") as file:
            return list(csv.DictReader(file))

    # Load the attempt journal produced by a test.
    def events(self):
        return [json.loads(line) for line in (self.root / "ack.csv.attempts.jsonl").read_text().splitlines()]

    # Check write counts and refusal to overwrite existing evidence.
    def test_writer_count_and_existing_evidence_protected(self):
        result = self.writer("--count", "3")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(len(self.rows()), 3)
        before = (self.root / "ack.csv").read_bytes()
        self.assertNotEqual(self.writer("--count", "3").returncode, 0)
        self.assertEqual((self.root / "ack.csv").read_bytes(), before)

    # Check endpoint changes and failed-attempt logging.
    def test_writer_reloads_address_and_records_failed_attempt(self):
        # First request changes the URL file; second must not silently use the old URL
        self.after_post = lambda: self.url_file.write_text("not-a-url")
        result = self.writer("--count", "2")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(len(self.rows()), 1)
        self.assertEqual(self.events()[-1]["unacknowledged"], 1)

    # Require HTTP 201 before counting a write as acknowledged.
    def test_writer_does_not_ack_http_200_for_a_post(self):
        self.status = 200
        self.writer("--count", "1")
        self.assertEqual(len(self.rows()), 0)
        self.assertEqual(self.events()[-1]["unacknowledged"], 1)

    # Check bounded duration and stop-file handling.
    def test_writer_duration_ends_and_stop_file_finishes_attempt(self):
        result = self.writer("--duration", "0.15")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertGreater(len(self.rows()), 0)
        self.assertEqual(self.events()[-1]["event"], "run_end")

    # Check that the stop file ends further write attempts.
    def test_writer_stop_file(self):
        stop_file = self.root / "stop"
        self.after_post = lambda: stop_file.touch()
        self.writer("--duration", "60", "--stop-file", stop_file)
        self.assertEqual(len(self.rows()), 1)
        self.assertTrue(self.events()[-1]["stop_requested"])

    # Check that a normal process stop preserves the writer result.
    @unittest.skipIf(sys.platform == "win32", "POSIX systemd SIGTERM behaviour")
    def test_writer_sigterm_saves_final_outcome(self):
        child = self.writer("--duration", "60", background=True)
        wait_for(lambda: (self.root / "ack.csv.start.json").exists())
        child.send_signal(signal.SIGTERM)
        child.communicate(timeout=5)
        self.assertEqual(self.events()[-1]["event"], "run_end")
        self.assertTrue(self.events()[-1]["stop_requested"])

    # Start a local observer with a temporary reference backup.
    def observer(self, *extra):
        import hashlib
        backup = self.root / "backup.sqlite3"
        with closing(sqlite3.connect(backup)) as db, db:
            db.execute("CREATE TABLE records(id INTEGER, client_ref TEXT, value TEXT, stored_at TEXT)")
            db.execute("INSERT INTO records VALUES(?,?,?,?)", tuple(self.records[0].values()))
        digest = hashlib.sha256(backup.read_bytes()).hexdigest()
        return self.run_tool("measure_recovery.py", "--url-file", self.url_file, "--backup", backup,
                             "--sha256", digest, "--output-dir", self.root / "measurement",
                             "--interval", "0.03", "--timeout", "1", "--successes", "2",
                              "--max-seconds", "5", *extra, background=True)

    # Exercise readiness, outage detection and verified recovery locally.
    def test_observer_ready_then_outage_then_verified_recovery(self):
        child = self.observer()
        output = self.root / "measurement"
        wait_for(lambda: (output / "ready.json").exists())
        ready = json.loads((output / "ready.json").read_text())
        self.assertEqual(ready["backup_records"], 1)
        self.healthy = False
        wait_for(lambda: '"event": "unhealthy"' in (output / "probes.jsonl").read_text())
        self.healthy = True
        stdout, stderr = child.communicate(timeout=5)
        self.assertEqual(child.returncode, 0, stderr + stdout)
        result = json.loads((output / "timing.json").read_text())
        self.assertEqual(result["outcome"], "recovered")
        self.assertGreater(result["observed_recovery_seconds"], 0)
        probes = [json.loads(line) for line in (output / "probes.jsonl").read_text().splitlines()]
        # Keep the HTTP status alongside every completed request and its timing.
        healthy = next(row for row in probes if row["event"] == "healthy")
        failed = next(row for row in probes if row["event"] == "unhealthy")
        self.assertEqual(healthy["http_status"], 200)
        self.assertEqual(failed["http_status"], 503)
        self.assertIn("started_at_utc", failed)
        self.assertIn("finished_at_utc", failed)

    # A no-outage run retains a null RTO and verifies data after the observation window.
    def test_observer_no_outage_still_verifies_backup_records(self):
        child = self.observer("--max-seconds", "0.15")
        stdout, stderr = child.communicate(timeout=5)
        self.assertNotEqual(child.returncode, 0)
        output = self.root / "measurement"
        result = json.loads((output / "timing.json").read_text())
        verification = json.loads((output / "verification.json").read_text())
        self.assertEqual(result["outcome"], "no_outage_observed")
        self.assertIsNone(result["observed_recovery_seconds"])
        self.assertTrue(verification["backup_records_verified"])
        self.assertEqual(verification["verification_context"], "end_of_observation_window")
        self.assertTrue((output / "recovered-records.json").exists())

    # Check that an interrupted observer still saves its outcome.
    @unittest.skipIf(sys.platform == "win32", "POSIX systemd SIGTERM behaviour")
    def test_observer_sigterm_retains_interrupted_result(self):
        child = self.observer()
        output = self.root / "measurement"
        wait_for(lambda: (output / "ready.json").exists())
        child.send_signal(signal.SIGTERM)
        child.communicate(timeout=5)
        self.assertEqual(json.loads((output / "timing.json").read_text())["outcome"], "interrupted")

    # Prepare a harmless command used to test scheduling.
    def scheduled(self, at, *extra):
        return self.run_tool("run_scheduled_step.py", "--at", at,
                             "--output-dir", self.root / "step", *extra,
                             "--", sys.executable, "-c", "from pathlib import Path; Path(" +
                             repr(str(self.root / "ran")) + ").write_text('once')")

    # Check that preview mode cannot execute the supplied command.
    def test_schedule_preview_never_runs(self):
        self.assertEqual(self.scheduled(datetime.now(timezone.utc).isoformat()).returncode, 0)
        self.assertFalse((self.root / "ran").exists())
        self.assertFalse((self.root / "step").exists())

    # Check that an expired schedule leaves the command unexecuted.
    def test_schedule_missed_deadline_never_runs(self):
        result = self.scheduled((datetime.now(timezone.utc) - timedelta(seconds=10)).isoformat(), "--execute")
        self.assertEqual(result.returncode, 1)
        self.assertFalse((self.root / "ran").exists())
        self.assertEqual(json.loads((self.root / "step/result.json").read_text())["outcome"], "missed_deadline_not_run")

    # Check one execution and its saved request timestamp.
    def test_schedule_runs_once_and_retains_request_timestamp(self):
        result = self.scheduled((datetime.now(timezone.utc) + timedelta(seconds=.2)).isoformat(), "--execute")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue((self.root / "ran").exists())
        evidence = json.loads((self.root / "step/result.json").read_text())
        self.assertIsNotNone(evidence["command_started_at_utc"])
        self.assertEqual(evidence["exit_code"], 0)

    # Report an empty monitoring response as an issue.
    def test_prometheus_empty_response_is_not_a_success(self):
        self.prom_empty = True
        start = (datetime.now(timezone.utc) - timedelta(minutes=10)).isoformat()
        end = (datetime.now(timezone.utc) - timedelta(minutes=5)).isoformat()
        result = self.run_tool("export_monitoring.py", "prometheus", "--url", self.url,
                               "--start", start, "--end", end, "--output-dir", self.root / "prom")
        self.assertEqual(result.returncode, 2)
        self.assertEqual(json.loads((self.root / "prom/metadata.json").read_text())["outcome"], "exported_with_issues")

    # Retain zero valued samples as valid measurements.
    def test_prometheus_preserves_zero_samples(self):
        args = SimpleNamespace(url=self.url, step=10, start=datetime.now(timezone.utc),
                               end=datetime.now(timezone.utc), output_dir=self.root)
        self.assertEqual(export.export_prometheus(args), [])
        self.assertEqual(json.loads((self.root / "health.json").read_text())["data"]["result"][0]["values"][0][1], "0")

    # Use a mocked AWS response to test missing data reporting.
    def test_cloudwatch_missing_data_flagged_without_an_aws_call(self):
        args = SimpleNamespace(instance=["server-old=i-123", "server-new=i-456", "worker=i-789"],
                               output_dir=self.root, start=datetime.now(timezone.utc),
                               end=datetime.now(timezone.utc), region="eu-west-1", profile="thesis-dr")
        response = SimpleNamespace(returncode=0, stderr="", stdout=json.dumps({"MetricDataResults": []}))
        with patch.object(export.subprocess, "run", return_value=response) as mocked:
            issues = export.export_cloudwatch(args)
        self.assertEqual(len(issues), 13)
        self.assertIn("--profile", mocked.call_args.args[0])
        queries = json.loads((self.root / "queries.json").read_text())
        self.assertEqual({q["MetricStat"]["Metric"]["Dimensions"][0]["Value"] for q in queries}, {"i-123", "i-456", "i-789"})


if __name__ == "__main__":
    unittest.main()
