# worker_cpu_check.py
#
# Usage (from the repository root):
#     py analysis/final-results/worker_cpu_check.py
#
# Purpose:
#     Checks whether the replacement worker (a burstable t3.small instance) was
#     CPU-throttled during each analysed full-cluster trial. Throttling of a T3
#     instance that has run out of CPU credits shows up as "steal" time in the
#     Prometheus metric node_cpu_seconds_total. The results are printed only;
#     no files are changed.

import csv
import json
import os
import sys
from collections import defaultdict
from pathlib import Path


# ---------------------------------------------------------------------------
# 1. Locate the repository
#    Use the folder given on the command line, or default to two folders above
#    this script (the script lives in analysis/final-results/).
# ---------------------------------------------------------------------------
root = sys.argv[1] if len(sys.argv) > 1 else str(Path(__file__).resolve().parents[2])


# ---------------------------------------------------------------------------
# 2. Load the frozen results and keep only the 20 full-cluster trials
# ---------------------------------------------------------------------------
rows = [
    r for r in csv.DictReader(open(root + "/analysis/final-results/selected-results.csv"))
    if "full-cluster" in r["scenario"]
]

for r in sorted(rows, key=lambda r: (r["starting_seed_records"], r["approach"], r["trial_id"])):
    # -----------------------------------------------------------------------
    # 3. Open this trial's Prometheus CPU export
    # -----------------------------------------------------------------------
    trial_dir = os.path.dirname(os.path.dirname(os.path.join(root, r["summary_path"])))
    cpu_file = trial_dir + "/monitoring/prometheus/cpu_seconds.json"
    if not os.path.exists(cpu_file):
        print(r["trial_id"], "no prometheus")
        continue
    series = json.load(open(cpu_file))["data"]["result"]

    # -----------------------------------------------------------------------
    # 4. Sum CPU seconds per worker instance, per CPU mode, per timestamp
    #    (adds up all CPU cores; modes include idle, user, system and steal)
    # -----------------------------------------------------------------------
    instances = defaultdict(lambda: defaultdict(dict))
    for s in series:
        metric = s["metric"]
        if metric.get("role") != "worker":
            continue
        for timestamp, value in s["values"]:
            mode_values = instances[metric["ec2_instance_id"]][metric["mode"]]
            mode_values[timestamp] = mode_values.get(timestamp, 0) + float(value)

    # -----------------------------------------------------------------------
    # 5. Pick the replacement worker
    #    The export covers the old and the new worker; the new one is the
    #    instance whose first sample appears latest.
    # -----------------------------------------------------------------------
    first_seen = {i: min(min(d) for d in modes.values()) for i, modes in instances.items()}
    new_worker = max(first_seen, key=first_seen.get)
    modes = instances[new_worker]
    timestamps = sorted(modes["idle"])

    # -----------------------------------------------------------------------
    # 6. For each 10-second interval, calculate the share of CPU time stolen
    #    steal share = increase in steal seconds / increase in all CPU seconds
    # -----------------------------------------------------------------------
    steal_shares = []
    for a, b in zip(timestamps, timestamps[1:]):
        total = sum(modes[m].get(b, 0) - modes[m].get(a, 0) for m in modes)
        if total > 0:
            steal_shares.append((modes["steal"].get(b, 0) - modes["steal"].get(a, 0)) / total)

    # -----------------------------------------------------------------------
    # 7. Count intervals with more than 30% steal (treated as throttling) and print
    # -----------------------------------------------------------------------
    throttled = sum(1 for share in steal_shares if share > 0.3)
    print("%-34s %7.1fs  replacement-worker samples=%3d max_steal=%.2f intervals>30%%steal=%d"
          % (r["trial_id"], float(r["observed_recovery_seconds"]), len(steal_shares),
             max(steal_shares) if steal_shares else -1, throttled))
