import importlib.util
import json
import os
import tempfile
import threading
import unittest
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from http.server import ThreadingHTTPServer


SPEC = importlib.util.spec_from_file_location("dr_app", os.path.join(os.path.dirname(__file__), "..", "app.py"))
app = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(app)


# Give each test its own database and local HTTP server.
class AppTest(unittest.TestCase):
    # Start an isolated app instance for each test.
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        app.DB_PATH = os.path.join(self.temp.name, "records.sqlite3")
        app.initialize()
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), app.Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.base = f"http://127.0.0.1:{self.server.server_port}"

    # Stop the server before removing its temporary database.
    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join()
        self.temp.cleanup()

    # Send a request to the local test server.
    def request(self, path, payload=None):
        data = json.dumps(payload).encode() if payload is not None else None
        req = Request(self.base + path, data=data,
                      headers={"Content-Type": "application/json"})
        try:
            with urlopen(req) as response:
                return response.status, json.load(response)
        except HTTPError as response:
            with response:
                return response.code, json.load(response)

    # Check that reinitialising the database preserves saved records
    def test_committed_records_survive_database_reinitialization(self):
        code, first = self.request("/records", {"client_ref": "t-1", "value": "saved"})
        self.assertEqual(code, 201)
        self.assertEqual(first["id"], 1)
        app.initialize()  # Same database, as on process restart.
        code, result = self.request("/records")
        self.assertEqual(code, 200)
        self.assertEqual([r["client_ref"] for r in result["records"]], ["t-1"])
        self.assertEqual(self.request("/status")[1]["latest_id"], 1)
        self.assertEqual(self.request("/latest")[1]["record"]["client_ref"], "t-1")

    # Check that a duplicate reference is rejected without adding a row.
    def test_duplicate_ref_does_not_create_another_record(self):
        payload = {"client_ref": "t-1", "value": "saved"}
        self.assertEqual(self.request("/records", payload)[0], 201)
        self.assertEqual(self.request("/records", payload)[0], 409)
        self.assertEqual(self.request("/status")[1]["count"], 1)


if __name__ == "__main__":
    unittest.main()
