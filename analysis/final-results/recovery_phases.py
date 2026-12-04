# recovery_phases.py
#
# Usage (from the repository root):
#     py analysis/final-results/recovery_phases.py
#
# Purpose:
#     Splits the observed recovery duration of each of the 80 analysed trials into:
#       - outage:       first failed probe -> first healthy probe
#       - confirmation: first healthy probe -> third consecutive healthy probe
#       - verification: third healthy probe -> completed record verification
#     It then prints the median of each phase for every scenario, dataset and
#     approach. The results are printed only; no files are changed.

import csv
import json
import os
import statistics as st
import sys
from collections import defaultdict
from datetime import datetime
from pathlib import Path


# ---------------------------------------------------------------------------
# 1. Locate the repository
#    Use the folder given on the command line or default to two folders above
#    this script (the script lives in analysis/final-results/).
# ---------------------------------------------------------------------------
root = sys.argv[1] if len(sys.argv) > 1 else str(Path(__file__).resolve().parents[2])


def P(s):
    """Read an ISO 8601 timestamp from the evidence files."""
    return datetime.fromisoformat(s)


def finished(probe):
    """Time a probe completed (falls back to its start time if not recorded)."""
    return P(probe.get("finished_at_utc", probe["at_utc"]))


# ---------------------------------------------------------------------------
# 2. Load the list of the 80 analysed trials from the frozen results
# ---------------------------------------------------------------------------
rows = list(csv.DictReader(open(os.path.join(root, "analysis/final-results/selected-results.csv"))))

groups = defaultdict(list)   # (scenario, records, approach) -> list of phase timings
events = set()               # every probe event type seen, printed as a sanity check

for r in rows:
    # -----------------------------------------------------------------------
    # 3. Read this trial's observer files
    #    timing.json   : first failed probe and completed verification
    #    probes.jsonl  : every health probe with its result and timestamps
    # -----------------------------------------------------------------------
    trial_dir = os.path.dirname(os.path.dirname(os.path.join(root, r["summary_path"])))
    measurement = os.path.join(trial_dir, "observer/measurement")

    timing = json.load(open(os.path.join(measurement, "timing.json")))
    failed = P(timing["failure_detected_at_utc"])
    verified = P(timing["recovery_verified_at_utc"])

    probes = [json.loads(line) for line in open(os.path.join(measurement, "probes.jsonl"))]
    for p in probes:
        events.add(p["event"])

    # Only probes after the first failure matter for recovery.
    after_failure = [p for p in probes if P(p["at_utc"]) > failed]

    # -----------------------------------------------------------------------
    # 4. Find the first healthy probe (end of the outage)
    # -----------------------------------------------------------------------
    first_healthy = next((p for p in after_failure if p["event"] == "healthy"), None)

    # -----------------------------------------------------------------------
    # 5. Find the third consecutive healthy probe (start of verification)
    #    The counter resets whenever an unhealthy probe interrupts the run.
    # -----------------------------------------------------------------------
    count, third_healthy = 0, None
    for p in after_failure:
        if p["event"] == "healthy":
            count += 1
            if count == 3:
                third_healthy = p
                break
        else:
            count = 0

    # -----------------------------------------------------------------------
    # 6. Calculate the three phases in seconds
    # -----------------------------------------------------------------------
    outage = (finished(first_healthy) - failed).total_seconds() if first_healthy else None
    confirmation = (finished(third_healthy) - finished(first_healthy)).total_seconds() if third_healthy else None
    verification = (verified - finished(third_healthy)).total_seconds() if third_healthy else None

    key = (r["scenario"].split("-scenario")[0], r["starting_seed_records"], r["approach"])
    groups[key].append((float(r["observed_recovery_seconds"]), outage, confirmation, verification))


# ---------------------------------------------------------------------------
# 7. Print the medians and ranges per scenario, dataset and approach
#    Medians are taken per phase, so they need not add up exactly to the total.
# ---------------------------------------------------------------------------
print("events", events)
for key in sorted(groups):
    trials = groups[key]

    def med(i):
        return st.median([t[i] for t in trials if t[i] is not None])

    print(key, len(trials),
          "total %.1f  outage %.1f  confirm %.1f  verify %.1f  sum %.1f"
          % (med(0), med(1), med(2), med(3), med(1) + med(2) + med(3)))
    print("   outage range %.1f-%.1f" % (min(t[1] for t in trials), max(t[1] for t in trials)),
          " verify range %.1f-%.1f" % (min(t[3] for t in trials), max(t[3] for t in trials)))
