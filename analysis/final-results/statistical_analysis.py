"""Exploratory recovery-duration comparisons.

Two-sided exact Mann–Whitney U tests, followed by Holm correction.
GitOps is the first sample, so U refers to GitOps durations.

Effect size: probability of superiority A = U / (n_gitops * n_baseline),
the probability that a randomly chosen GitOps trial took longer than a
randomly chosen baseline trial (0.5 = no difference).

Sensitivity check: two-sided Brunner–Munzel test, which does not assume
equal variances, also Holm-corrected. Its p-value relies on a
t-approximation that is unreliable with very small groups (n = 5),
so those rows are flagged.

Interpretation assumes independent trial measurements.
Blocked execution order and selected completed trials limit inference.
"""

import csv
import hashlib
import math
from pathlib import Path

from scipy.stats import brunnermunzel, mannwhitneyu


# Confirm that the input is the original frozen dataset.
input_path = Path(__file__).resolve().parent / "selected-results.csv"

expected_hash = (
    "e96b9024ee793abdd549033ea20891cae2126"
    "e53562fbe9a97c7e32215513cfb"
)

if hashlib.sha256(input_path.read_bytes()).hexdigest() != expected_hash:
    raise ValueError("Input does not match the frozen CSV. Check the file.")

with input_path.open(encoding="utf-8", newline="") as source:
    rows = list(csv.DictReader(source))

if len(rows) != 80 or len({row["trial_id"] for row in rows}) != 80:
    raise ValueError("Expected 80 unique selected trials.")


# Define all five comparisons before calculating their results.
groups = [
    ("Service-selector / 1M",
     "service-selector-fault-scenario1", 1_000_000, 10),
    ("Deployment deletion / 1M",
     "deployment-deletion-scenario2", 1_000_000, 10),
    ("Worker reboot / 1M",
     "worker-reboot-scenario3", 1_000_000, 10),
    ("Full-cluster / 100k",
     "full-cluster-scenario4", 100_000, 5),
    ("Full-cluster / 1M",
     "full-cluster-scenario4", 1_000_000, 5),
]

results = []

for label, scenario, records, expected_count in groups:
    samples = {}

    for approach in ("baseline", "gitops"):
        values = [
            float(row["observed_recovery_seconds"])
            for row in rows
            if row["scenario"] == scenario
            and int(row["starting_seed_records"]) == records
            and row["approach"] == approach
        ]

        if len(values) != expected_count:
            raise ValueError(f"Unexpected trial count: {label}, {approach}")

        if not all(math.isfinite(value) and value > 0 for value in values):
            raise ValueError(f"Invalid duration: {label}, {approach}")

        samples[approach] = values

    baseline = samples["baseline"]
    gitops = samples["gitops"]

    # This exact calculation requires no tied values.
    combined = baseline + gitops
    if len(set(combined)) != len(combined):
        raise ValueError(f"Tied durations require a different method: {label}")

    test = mannwhitneyu(
        gitops,
        baseline,
        alternative="two-sided",
        method="exact",
    )

    sensitivity = brunnermunzel(
        gitops,
        baseline,
        alternative="two-sided",
    )

    results.append({
        "comparison": label,
        "n": expected_count,
        "u_gitops": float(test.statistic),
        "a": float(test.statistic) / (len(gitops) * len(baseline)),
        "p_raw": float(test.pvalue),
        "bm_raw": float(sensitivity.pvalue),
    })


# Holm adjustment across the complete family of five comparisons.
# Sort p-values, multiply by the remaining number of comparisons,
# and enforce non-decreasing adjusted values.
def holm(raw_key, adjusted_key):
    order = sorted(range(len(results)), key=lambda i: results[i][raw_key])
    previous_adjusted = 0.0

    for rank, index in enumerate(order):
        remaining = len(results) - rank
        adjusted = min(1.0, remaining * results[index][raw_key])
        adjusted = max(previous_adjusted, adjusted)

        results[index][adjusted_key] = adjusted
        previous_adjusted = adjusted


holm("p_raw", "p_holm")
holm("bm_raw", "bm_holm")


# Print results without changing or overwriting any source files.
print("Main test: exact Mann-Whitney U with Holm correction")
print(f"{'Comparison':<28} {'U':>7} {'A':>6} {'Raw p':>12} {'Holm p':>12}")

for result in results:
    print(
        f"{result['comparison']:<28} "
        f"{result['u_gitops']:>7.1f} "
        f"{result['a']:>6.2f} "
        f"{result['p_raw']:>12.6f} "
        f"{result['p_holm']:>12.6f}"
    )

print("\nSensitivity check: Brunner-Munzel with Holm correction")
print(f"{'Comparison':<28} {'Raw p':>12} {'Holm p':>12}  Note")

for result in results:
    note = "unreliable at n = 5" if result["n"] < 10 else ""
    print(
        f"{result['comparison']:<28} "
        f"{result['bm_raw']:>12.6f} "
        f"{result['bm_holm']:>12.6f}  {note}"
    )

print("\nExploratory results; independence is assumed, not established.")
print("Non-significant results do not demonstrate equivalent performance.")