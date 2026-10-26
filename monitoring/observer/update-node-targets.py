import json
import subprocess
from pathlib import Path

folder = Path(__file__).resolve().parent
target = folder / "targets/nodes.json"

# Discover running cluster nodes using their experiment tags.
result = subprocess.run([
    "/usr/local/bin/aws", "ec2", "describe-instances",
    "--region", "eu-west-1",
    "--filters",
    "Name=tag:Project,Values=thesis-dr",
    "Name=tag:Name,Values=thesis-dr-k3s,thesis-dr-k3s-worker",
    "Name=instance-state-name,Values=running",
    "--output", "json", "--no-cli-pager",
    "--cli-connect-timeout", "5", "--cli-read-timeout", "5"
], check=True, capture_output=True, text=True, timeout=30)

# Flatten the EC2 response into a list of candidate nodes
instances = [
    instance
    for reservation in json.loads(result.stdout)["Reservations"]
    for instance in reservation["Instances"]
]

# Keep previous targets if discovery cannot identify a unique node.
previous = json.loads(target.read_text()) if target.exists() else []
groups = {group["labels"]["role"]: group for group in previous}

# Match each node role and attach its exporter address and instance ID.
for role, name in [
    ("server", "thesis-dr-k3s"),
    ("worker", "thesis-dr-k3s-worker")
]:
    matches = [
        instance for instance in instances
        if {tag["Key"]: tag["Value"] for tag in instance.get("Tags", [])}
        .get("Name") == name
    ]
    if len(matches) == 1 and matches[0].get("PrivateIpAddress"):
        instance = matches[0]
        groups[role] = {
            "targets": [instance["PrivateIpAddress"] + ":9100"],
            "labels": {
                "role": role,
                "ec2_instance_id": instance["InstanceId"]
            }
        }
    else:
        print(f"{role}: no unique running instance; previous target retained.")

content = json.dumps(list(groups.values()), sort_keys=True)
# Write only changed target data, replacing the complete file
if not target.exists() or target.read_text() != content:
    temporary = target.with_suffix(".tmp")
    temporary.write_text(content)
    temporary.replace(target)
    print("Node monitoring targets updated.", flush=True)
