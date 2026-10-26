import json
from pathlib import Path
from urllib.parse import urlsplit

folder = Path(__file__).resolve().parent
# Follow the worker address maintained by discovery.
url = (Path.home() / "recovery-control/app-url.txt").read_text().strip()
# Validate the endpoint before changing the monitoring target.
parsed = urlsplit(url)
if parsed.scheme not in ("http", "https") or not parsed.hostname:
    raise SystemExit("Invalid application URL; previous target retained.")

# Point the blackbox probe at the application health endpoint
content = json.dumps([{
    "targets": [url.rstrip("/") + "/healthz"],
    "labels": {"application": "dr-test-app"}
}])
target = folder / "targets/application.json"
if not target.exists() or target.read_text() != content:
    # Replace the complete target file so Prometheus never reads a partial update.
    temporary = target.with_suffix(".tmp")
    temporary.write_text(content)
    temporary.replace(target)
    print("Application monitoring target updated.", flush=True)
