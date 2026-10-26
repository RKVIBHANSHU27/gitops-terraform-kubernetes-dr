"""Save Prometheus or CloudWatch evidence for an explicit UTC trial window."""

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import subprocess
from urllib.parse import urlencode, urlsplit
from urllib.request import urlopen

PROM_QUERIES = {
    "health": 'probe_success{job="application-health"}',
    "health_duration": 'probe_duration_seconds{job="application-health"}',
    "health_scrape_up": 'up{job="application-health"}',
    "node_up": 'up{job="node-resources"}',
    "cpu_seconds": 'node_cpu_seconds_total{job="node-resources"}',
    "memory_available": 'node_memory_MemAvailable_bytes{job="node-resources"}',
    "memory_total": 'node_memory_MemTotal_bytes{job="node-resources"}',
    "root_available": 'node_filesystem_avail_bytes{job="node-resources",mountpoint="/"}',
    "root_size": 'node_filesystem_size_bytes{job="node-resources",mountpoint="/"}',
}


# Convert the requested window to UTC
def timestamp(value):
    result = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if result.tzinfo is None:
        raise ValueError("start/end must include a timezone")
    return result.astimezone(timezone.utc)


# Create evidence files without replacing earlier results
def save(path, value):
    with path.open("x", encoding="utf-8") as file:
        json.dump(value, file, indent=2)
        file.write("\n")


# Build EC2 metric queries for each supplied instance.
def cloudwatch_queries(instances):
    queries = []
    seen = set()
    # Associate each metric with an explicit EC2 instance.
    for specification in instances:
        label, instance = specification.split("=", 1)
        if not re.fullmatch(r"[A-Za-z0-9_-]+", label) or not re.fullmatch(r"i-[0-9a-f]+", instance):
            raise ValueError("Use --instance role=i-INSTANCE_ID; no spaces in role")
        if label in seen:
            raise ValueError("Instance labels must be unique; use server-old and server-new")
        seen.add(label)
        metrics = [("CPUUtilization", "Average"), ("NetworkIn", "Sum"),
                   ("NetworkOut", "Sum"), ("StatusCheckFailed", "Maximum")]
        if label.startswith(("worker", "observer")):
            metrics.append(("CPUCreditBalance", "Minimum"))
        for metric, statistic in metrics:
            queries.append({"Id": f"m{len(queries)}", "Label": f"{label}/{metric}",
                            "MetricStat": {"Metric": {"Namespace": "AWS/EC2", "MetricName": metric,
                            "Dimensions": [{"Name": "InstanceId", "Value": instance}]},
                            "Period": 300, "Stat": statistic}, "ReturnData": True})
    if not 1 <= len(queries) <= 100:
        raise ValueError("Supply between 1 and 20 instance specifications")
    return queries


# Download each Prometheus series for the trial window
def export_prometheus(args):
    issues = []
    save(args.output_dir / "queries.json", PROM_QUERIES)
    for name, query in PROM_QUERIES.items():
        params = urlencode({"query": query, "start": args.start.isoformat(),
                            "end": args.end.isoformat(), "step": args.step, "timeout": "30s"})
        with urlopen(args.url.rstrip("/") + "/api/v1/query_range?" + params, timeout=40) as response:
            data = json.load(response)
        # Keep the raw response, including empty results and warnings.
        save(args.output_dir / f"{name}.json", data)
        if data.get("status") != "success":
            issues.append(f"{name}: API error")
        elif not data.get("data", {}).get("result"):
            issues.append(f"{name}: no series returned")
        elif not any(row.get("values") for row in data["data"]["result"]):
            issues.append(f"{name}: no samples returned")
        for warning in data.get("warnings", []):
            issues.append(f"{name}: {warning}")
    return issues


# Request CloudWatch samples and retain AWS errors
def export_cloudwatch(args):
    queries = cloudwatch_queries(args.instance)
    query_path = args.output_dir / "queries.json"
    save(query_path, queries)
    command = ["aws", "cloudwatch", "get-metric-data", "--metric-data-queries",
               "file://" + query_path.resolve().as_posix(),
               "--start-time", args.start.isoformat(), "--end-time", args.end.isoformat(),
               "--region", args.region, "--scan-by", "TimestampAscending",
               "--output", "json", "--no-cli-pager", "--cli-connect-timeout", "10",
               "--cli-read-timeout", "60"]
    if args.profile:
        command += ["--profile", args.profile]
    # CLI pagination remains enabled. Retain all instance IDs including replaced nodes.
    completed = subprocess.run(command, capture_output=True, text=True, timeout=180)
    (args.output_dir / "aws-stderr.txt").write_text(completed.stderr, encoding="utf-8")
    if completed.returncode:
        raise RuntimeError("CloudWatch export failed; see aws-stderr.txt")
    data = json.loads(completed.stdout)
    save(args.output_dir / "metrics.json", data)
    issues = []
    returned = data.get("MetricDataResults", [])
    # Report missing metrics instead of treating them as zero.
    for query in queries:
        rows = [row for row in returned if row.get("Id") == query["Id"]]
        if not rows or not any(row.get("Values") for row in rows):
            issues.append(f'{query["Label"]}: no samples returned')
        for row in rows:
            if row.get("StatusCode") != "Complete":
                issues.append(f'{query["Label"]}: {row.get("StatusCode")}')
            if len(row.get("Values", [])) != len(row.get("Timestamps", [])):
                issues.append(f'{query["Label"]}: mismatched sample arrays')
            issues.extend(f'{query["Label"]}: {message}' for message in row.get("Messages", []))
    if data.get("NextToken"):
        issues.append("Response still contains a pagination token")
    issues.extend(str(message) for message in data.get("Messages", []))
    return issues


# Validate the export window and select the monitoring source.
def main():
    # Read command-line options for this operation.
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", choices=["prometheus", "cloudwatch"])
    parser.add_argument("--start", required=True, type=timestamp)
    parser.add_argument("--end", required=True, type=timestamp)
    parser.add_argument("--output-dir", required=True, type=Path)
    parser.add_argument("--url", default="http://127.0.0.1:9090")
    parser.add_argument("--step", type=int, default=10, help="Prometheus evaluation grid in seconds")
    parser.add_argument("--instance", action="append", help="CloudWatch role=i-ID; repeat for old and new nodes")
    parser.add_argument("--region", default="eu-west-1")
    parser.add_argument("--profile", help="AWS CLI profile; use thesis-dr on Windows")
    # Validate the requested time window and source options.
    args = parser.parse_args()
    if not 0 < (args.end - args.start).total_seconds() <= 86400:
        parser.error("Export window must be positive and at most 24 hours")
    if args.end > datetime.now(timezone.utc):
        parser.error("Export after the requested end time, not before")
    if not 1 <= args.step <= 300:
        parser.error("step must be between 1 and 300 seconds")
    if args.source == "cloudwatch" and not args.instance:
        parser.error("CloudWatch needs explicit --instance mappings")
    if args.source == "prometheus":
        url = urlsplit(args.url)
        if url.scheme not in ("http", "https") or not url.hostname or url.username or url.password:
            parser.error("Use a Prometheus HTTP URL without embedded credentials")
    # Reserve a new evidence directory for this export
    args.output_dir.mkdir(parents=True, exist_ok=False)
    metadata = {"source": args.source, "start_utc": args.start.isoformat(),
                "end_utc": args.end.isoformat(), "step_seconds": args.step if args.source == "prometheus" else 300,
                "instances": args.instance, "region": args.region if args.source == "cloudwatch" else None,
                "outcome": "export_error", "issues": [],
                "notes": ["Supporting monitoring evidence; does not replace observer timing or acknowledgement comparison.",
                          "Prometheus query_range values use an evaluation grid and lookback; they are not raw scrape timestamps.",
                          "Missing series or samples are not zero. Inspect coverage across the fault and both old/new nodes.",
                          "CloudWatch end is exclusive; publication delay and five-minute buckets limit timing precision."]}
    try:
        # Keep export issues alongside the raw measurements.
        metadata["issues"] = export_prometheus(args) if args.source == "prometheus" else export_cloudwatch(args)
        metadata["outcome"] = "exported_with_issues" if metadata["issues"] else "exported"
    except (OSError, ValueError, RuntimeError, subprocess.TimeoutExpired) as exc:
        metadata["issues"].append(str(exc))
    # Save metadata even when the export fails.
    finally:
        metadata["exported_at_utc"] = datetime.now(timezone.utc).isoformat()
        save(args.output_dir / "metadata.json", metadata)
    print(json.dumps(metadata, indent=2))
    return 0 if metadata["outcome"] == "exported" else 2


if __name__ == "__main__":
    raise SystemExit(main())
