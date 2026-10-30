"""Resume only the server handoff after its SSH terminal disconnected."""
import sys
import time
from pathlib import Path

sys.path.insert(0, "/home/ubuntu/gitops-terraform-kubernetes-dr/experiments")
import automate_service_trial as flow

trial = "gitops-service-selector-fault-1m-06"
directory = Path.home() / "recovery-evidence" / trial

# Verify the completed preparation and refuse a duplicate handoff.
flow.check_seed(directory / "seed-verification.json")
flow.gitops_ready()
flow.require_unused_key(flow.s3_key(trial, "server-started"))
if flow.unit_active(trial, "backup") or flow.unit_active(trial, "control"):
    raise RuntimeError("Server services already active; stop and inspect")

# Continue at the point where the original runner was waiting for the observer.
print("Waiting for Trial 06 observer marker.", flush=True)
flow.wait_marker(trial, "observer-started")
flow.run("bash", str(directory / "start-server.sh"))

# Publish the handoff only after both server services are active.
deadline = time.monotonic() + 60
while time.monotonic() < deadline:
    if ((directory / "fault-control" / "desired-service.json").exists()
            and flow.unit_active(trial, "backup")
            and flow.unit_active(trial, "control")):
        flow.publish(trial, "server-started")
        print("Server armed; observer may start writer.", flush=True)
        break
    time.sleep(1)
else:
    raise RuntimeError("Server did not arm within 60 seconds")
