# full_cluster_split.py
#
# Usage (from the repository root):
#     py analysis/final-results/full_cluster_split.py
#
# Purpose:
#     Splits each analysed full-cluster trial into two phases:
#       (a) "before scripts": from the first failed health probe until the first
#           scripted recovery step on the new server. This covers instance
#           replacement, boot and the operator starting the recovery scripts.
#       (b) "scripts to verified": from the first scripted recovery step until the
#           observer completed record verification.
#     The results are printed only; no files are changed.

import csv
import json
import os
import statistics as st
import sys
from datetime import datetime
from pathlib import Path


# ----------------------------------
# 1. Locate the repository
#    Use the folder given on the command line or default to two folders above
#    this script (the script lives in analysis/final-results/).
# ---------------------------------------------------------------------------
root = sys.argv[1] if len(sys.argv) > 1 else str(Path(__file__).resolve().parents[2])

# Shorthand for reading ISO 8601 timestamps from the evidence files.
P = datetime.fromisoformat


# ---------------------------------------------------------------------------
# 2. Load the frozen results and keep only the full-cluster trials
#    selected-results.csv lists the 80 analysed trials; 20 are full-cluster.
# ---------------------------------------------------------------------------
results_file = os.path.join(root, "analysis/final-results/selected-results.csv")
rows = [
    r for r in csv.DictReader(open(results_file))
    if "full-cluster" in r["scenario"]
]


# ---------------------------------------------------------------------------
# 3. For each trial, read the observer timing and the server's recovery steps
#    - timing.json gives the first failed probe and the completed verification.
#    - recovery-steps.jsonl lists each scripted step on the new server, in order;
#      its first entry marks when the recovery scripts actually started.
# ---------------------------------------------------------------------------
groups = {}
for r in rows:
    # The trial folder is two levels above the summary file listed in the CSV.
    trial_dir = os.path.dirname(os.path.dirname(os.path.join(root, r["summary_path"])))

    timing = json.load(open(os.path.join(trial_dir, "observer/measurement/timing.json")))
    failed = P(timing["failure_detected_at_utc"])
    verified = P(timing["recovery_verified_at_utc"])

    steps_file = os.path.join(trial_dir, "server/recovery-steps.jsonl")
    steps = [json.loads(line) for line in open(steps_file)]
    first_step = P(steps[0]["at_utc"])

    # Phase (a): failure until the scripts started; phase (b): scripts until verified.
    before_scripts = (first_step - failed).total_seconds()
    scripts_to_verified = (verified - first_step).total_seconds()
    total = float(r["observed_recovery_seconds"])

    # Group trials by dataset size and approach (e.g. 1,000,000 records, gitops).
    key = (r["starting_seed_records"], r["approach"])
    groups.setdefault(key, []).append((r["trial_id"], before_scripts, scripts_to_verified, total))


# ---------------------------------------------------------------------------
# 4. Print the group medians, followed by every individual trial
# --------------------------------------------------------
for (records, approach), trials in sorted(groups.items()):
    print(
        f"{records} records, {approach}: "
        f"median before scripts {st.median(t[1] for t in trials):.0f} s, "
        f"scripts to verified {st.median(t[2] for t in trials):.0f} s, "
        f"total {st.median(t[3] for t in trials):.1f} s"
    )
    for trial_id, before, after, total in sorted(trials):
        print(f"    {trial_id:<40} before {before:5.0f}  after {after:5.0f}  total {total:6.1f}")
