"""Compare manifest-declared application settings with a Kubernetes snapshot.

Inputs are JSON from kubectl client dry-run and kubectl get. Both JSON Lists
and consecutive JSON documents are accepted. This script does not call AWS,
change Kubernetes resources, or test database contents or application health.
"""

import argparse
import hashlib
import json
import re
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path


REQUIRED = {
    ("PersistentVolumeClaim", "thesis-dr", "dr-test-data-restored"),
    ("Deployment", "thesis-dr", "dr-test-app"),
    ("Service", "thesis-dr", "dr-test-app"),
}


# Read Kubernetes Lists or consecutive JSON documents.
def objects(text):
    decoder = json.JSONDecoder()
    text = text.lstrip()
    result = []
    while text:
        value, end = decoder.raw_decode(text)
        if not isinstance(value, dict):
            raise ValueError("Expected Kubernetes JSON objects")
        if value.get("kind") == "List":
            result.extend(value["items"])
        else:
            result.append(value)
        text = text[end:].lstrip()
    return result


# Identify resources by kind, namespace and name.
def index(items):
    result = {}
    for item in items:
        meta = item["metadata"]
        key = (item["kind"], meta.get("namespace", "default"), meta["name"])
        if key in result:
            raise ValueError(f"Duplicate resource: {key}")
        result[key] = item
    return result


# Convert Kubernetes resource quantities to comparable numbers.
def quantity(value):
    match = re.fullmatch(r"([+-]?(?:\d+(?:\.\d*)?|\.\d+))([eE][+-]?\d+|[numkKMGTEP]|[KMGTPE]i)?", str(value))
    if not match:
        return None
    number, unit = match.groups()
    unit = unit or ""
    factors = {"": 1, "n": Decimal("1e-9"), "u": Decimal("1e-6"),
               "m": Decimal("1e-3"), "k": 1000, "K": 1000}
    factors.update({unit: 1000 ** power for power, unit in enumerate("MGTPE", 2)})
    factors.update({unit + "i": 1024 ** power for power, unit in enumerate("KMGTPE", 1)})
    factor = Decimal(10) ** int(unit[1:]) if re.fullmatch(r"[eE][+-]?\d+", unit) else factors[unit]
    return Decimal(number) * factor


# Compare declared fields while allowing generated API defaults.
def compare(expected, actual, path, checks, differences):
    # Compare required fields and detect missing keys.
    if isinstance(expected, dict):
        if not isinstance(actual, dict):
            differences.append({"field": path, "expected": expected, "actual": actual})
            return
        # Extra selector keys can prevent routing or scheduling. Compare these
        # maps exactly, rather than treating them as harmless API defaults.
        if path.endswith(("/selector", "/matchLabels", "/nodeSelector")):
            for key in sorted(set(actual) - set(expected)):
                differences.append({"field": path + "/" + key,
                                    "expected_absent": True, "actual": actual[key]})
        for key, value in expected.items():
            if path.endswith("/metadata") and key in {
                "creationTimestamp", "resourceVersion", "uid", "generation", "managedFields"
            }:
                continue
            child = path + "/" + key
            if key not in actual:
                differences.append({"field": child, "expected": value, "actual_missing": True})
            else:
                compare(value, actual[key], child, checks, differences)
    # Compare list contents while handling named entries separately.
    elif isinstance(expected, list):
        if not isinstance(actual, list):
            differences.append({"field": path, "expected": expected, "actual": actual})
            return
        if len(expected) != len(actual):
            differences.append({"field": path + "/length", "expected": len(expected), "actual": len(actual)})
        named = all(isinstance(item, dict) and "name" in item for item in expected + actual)
        # Match named entries by name rather than their list position.
        if named:
            wanted = {item["name"]: item for item in expected}
            found = {item["name"]: item for item in actual}
            if len(wanted) != len(expected) or len(found) != len(actual):
                raise ValueError(f"Duplicate names in list: {path}")
            for name, value in wanted.items():
                if name not in found:
                    differences.append({"field": path + "/" + name, "actual_missing": True})
                else:
                    compare(value, found[name], path + "/" + name, checks, differences)
        else:
            for i, (left, right) in enumerate(zip(expected, actual)):
                compare(left, right, path + "/" + str(i), checks, differences)
    else:
        checks.append(path)
        equal = type(expected) is type(actual) and expected == actual
        if "/resources/" in path and path.endswith(("/cpu", "/memory", "/storage")):
            # Compare equivalent CPU, memory and storage units numerically.
            left, right = quantity(expected), quantity(actual)
            if left is not None and right is not None:
                equal = left == right
        if not equal:
            differences.append({"field": path, "expected": expected, "actual": actual})


# Check the expected Deployment, Service and PVC.
def evaluate(expected_items, actual_items):
    expected, actual = index(expected_items), index(actual_items)
    if set(expected) != REQUIRED:
        raise ValueError("Expected manifest must contain exactly the thesis application Deployment, Service and PVC")
    checks, differences = [], []
    # Check resource identity before comparing its declared settings.
    for key, wanted in expected.items():
        label = "/".join(key)
        if not wanted.get("spec"):
            raise ValueError(f"Expected spec is empty: {label}")
        if key not in actual:
            differences.append({"resource": label, "actual_missing": True})
            continue
        found = actual[key]
        compare(wanted["apiVersion"], found.get("apiVersion"), label + "/apiVersion", checks, differences)
        for field in ("labels",):
            if field in wanted["metadata"]:
                compare(wanted["metadata"][field], found["metadata"].get(field), label + "/metadata/" + field, checks, differences)
        compare(wanted["spec"], found.get("spec"), label + "/spec", checks, differences)
    return checks, differences


# Compare saved snapshots and record their hashes with the result.
def main():
    # Read command-line options for this operation.
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--expected", required=True, type=Path)
    parser.add_argument("--actual", required=True, type=Path)
    parser.add_argument("--revision", required=True, help="Full Git SHA used to produce the expected JSON")
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    if not re.fullmatch(r"[0-9a-f]{40}", args.revision):
        parser.error("revision must be a full 40-character Git SHA")
    if args.output.exists():
        parser.error("output already exists; preserve it and choose a new path")
    result = {
        "checked_at_utc": datetime.now(timezone.utc).isoformat(),
        "expected_git_revision": args.revision,
        "configuration_matches": None,
        "scope": "Manifest-declared spec fields and resource identity; extra selector keys and named-list entries are checked. Undeclared API defaults and generated metadata are excluded.",
        "limitations": ["Checks configuration, not running container identity, availability or database integrity.",
                       "Expected revision is supplied by the caller; retain git-show output and both JSON inputs as provenance.",
                       "Snapshots are not an atomic view of all three resources; unrelated cluster resources are not audited."],
    }
    try:
        # Hash the exact input snapshots for traceability.
        wanted, found = args.expected.read_bytes(), args.actual.read_bytes()
        result["expected_json_sha256"] = hashlib.sha256(wanted).hexdigest()
        result["actual_json_sha256"] = hashlib.sha256(found).hexdigest()
        checks, differences = evaluate(objects(wanted.decode("utf-8-sig")), objects(found.decode("utf-8-sig")))
        result.update(configuration_matches=not differences, fields_checked=checks,
                      differences=differences, outcome="match" if not differences else "mismatch")
        exit_code = 0 if not differences else 1
    except (ValueError, KeyError, TypeError, OSError) as exc:
        result.update(outcome="error", error=str(exc))
        exit_code = 2
    args.output.parent.mkdir(parents=True, exist_ok=True)
    # Save the comparison result without replacing earlier evidenc
    with args.output.open("x", encoding="utf-8") as output:
        json.dump(result, output, indent=2)
        output.write("\n")
    print(json.dumps({key: result.get(key) for key in
                      ("outcome", "configuration_matches", "differences", "error")}, indent=2))
    print(f"Evidence: {args.output}")
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
