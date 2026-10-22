import json
from pathlib import Path
from urllib.parse import urlsplit

folder = Path(__file__).resolve().parent
url = (Path.home() / "recovery-control/app-url.txt").read_text().strip()
parsed = urlsplit(url)
if parsed.scheme not in ("http", "https") or not parsed.hostname:
    raise SystemExit("Invalid application URL; previous target retained.")

content = json.dumps([{
    "targets": [url.rstrip("/") + "/healthz"],
    "labels": {"application": "dr-test-app"}
}])
target = folder / "targets/application.json"
if not target.exists() or target.read_text() != content:
    temporary = target.with_suffix(".tmp")
    temporary.write_text(content)
    temporary.replace(target)
    print("Application monitoring target updated.", flush=True)
