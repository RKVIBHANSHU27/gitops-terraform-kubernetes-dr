"""Run one explicitly supplied command at a recorded deadline; never retry it."""

import argparse
import json
import math
import os
from pathlib import Path
import signal
import subprocess
import time
from datetime import datetime, timedelta, timezone


# Require a timezone aware deadline.
def timestamp(value):
    result = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if result.tzinfo is None:
        raise ValueError("Timestamp must include a timezone")
    return result.astimezone(timezone.utc)


def now():
    return datetime.now(timezone.utc)


# Prepare one scheduled command; execution must be requested explicitly.
def main():
    # Read command-line options for this operation.
    parser = argparse.ArgumentParser(description=__doc__)
    when = parser.add_mutually_exclusive_group(required=True)
    when.add_argument("--at", help="Timezone-aware scheduled UTC timestamp")
    when.add_argument("--reference-json", type=Path, help="Existing timestamp evidence")
    parser.add_argument("--time-field", help="Top-level timestamp field in reference JSON")
    parser.add_argument("--delay", type=float, default=0, help="Seconds after reference timestamp")
    parser.add_argument("--max-lateness", type=float, default=5)
    parser.add_argument("--output-dir", required=True, type=Path)
    parser.add_argument("--execute", action="store_true", help="Actually run the command; default previews only")
    parser.add_argument("command", nargs=argparse.REMAINDER, help="After --, give executable and arguments")
    args = parser.parse_args()
    command = args.command[1:] if args.command[:1] == ["--"] else args.command
    if not command:
        parser.error("Supply a command after --")
    if any(not math.isfinite(v) or v < 0 for v in (args.delay, args.max_lateness)):
        parser.error("delay and max-lateness must be finite and nonnegative")
    if bool(args.reference_json) != bool(args.time_field):
        parser.error("reference-json and time-field must be used together")
    # Derive the deadline from a timestamp or prior evidence.
    reference = None
    if args.reference_json:
        reference = json.loads(args.reference_json.read_text(encoding="utf-8-sig"))
        due = timestamp(reference[args.time_field])
    else:
        due = timestamp(args.at)
    due += timedelta(seconds=args.delay)
    plan = {"scheduled_at_utc": due.isoformat(), "command": command,
            "working_directory": str(Path.cwd()), "max_lateness_seconds": args.max_lateness,
            "reference_file": str(args.reference_json) if args.reference_json else None,
            "reference": reference, "time_field": args.time_field, "delay_seconds": args.delay,
            "note": "Command start is a request timestamp, not proof of fault onset or recovery."}
    print(json.dumps(plan, indent=2), flush=True)
    # Preview the command without reserving files or executing it.
    if not args.execute:
        print("PREVIEW ONLY. No command run and no output directory created.")
        return 0

    # Reserve unique evidence before waiting. Re-running requires a new directory.
    args.output_dir.mkdir(parents=True, exist_ok=False)
    with (args.output_dir / "plan.json").open("x", encoding="utf-8") as file:
        json.dump(plan, file, indent=2)
    cancelled = False

    # Record a cancellation request for the scheduling loop.
    def stop(signum, frame):
        nonlocal cancelled
        cancelled = True

    # Handle interruption while waiting or running the command.
    signal.signal(signal.SIGINT, stop)
    signal.signal(signal.SIGTERM, stop)
    result = {"outcome": "waiting", "scheduled_at_utc": due.isoformat(),
              "command_started_at_utc": None, "command_finished_at_utc": None,
              "exit_code": None}
    child = None
    origin_wall, origin_clock = now(), time.monotonic()
    try:
        while True:
            if cancelled:
                result["outcome"] = "cancelled_before_start"
                return 1
            current = now()
            # Stop if a clock adjustment makes the schedule unreliable.
            drift = (current - origin_wall).total_seconds() - (time.monotonic() - origin_clock)
            if abs(drift) > 1:
                result.update(outcome="clock_changed_before_start", clock_change_seconds=drift)
                return 1
            remaining = (due - current).total_seconds()
            if remaining <= 0:
                break
            time.sleep(min(0.2, remaining))
        lateness = (now() - due).total_seconds()
        result["lateness_seconds"] = lateness
        # A missed deadline must not launch a late fault
        if lateness > args.max_lateness:
            result["outcome"] = "missed_deadline_not_run"
            return 1
        if cancelled:
            result["outcome"] = "cancelled_before_start"
            return 1
        with (args.output_dir / "events.jsonl").open("x", encoding="utf-8") as journal:
            result["command_started_at_utc"] = now().isoformat()
            journal.write(json.dumps({"event": "command_start_requested", **result}) + "\n")
            journal.flush()
            os.fsync(journal.fileno())
            # No shell interpolation. Stdout/stderr are inherited for live recovery output.
            child = subprocess.Popen(command)
            result["pid"] = child.pid
            while child.poll() is None:
                if cancelled:
                    # Terminating a CLI cannot undo an AWS request already accepted.
                    child.terminate()
                    try:
                        child.wait(timeout=10)
                    except subprocess.TimeoutExpired:
                        child.kill()
                        child.wait()
                    break
                time.sleep(0.2)
            # Record completion separately from verified application recovery.
            result.update(exit_code=child.returncode, command_finished_at_utc=now().isoformat(),
                          outcome="interrupted_command_outcome_uncertain" if cancelled else
                          "command_succeeded" if child.returncode == 0 else "command_failed")
            journal.write(json.dumps({"event": "command_finished", **result}) + "\n")
            journal.flush()
            os.fsync(journal.fileno())
        return 0 if result["outcome"] == "command_succeeded" else 1
    except OSError as exc:
        result.update(outcome="command_launch_error", error=str(exc))
        return 1
    # Keep the final scheduler outcome on every exit path
    finally:
        result["finished_at_utc"] = now().isoformat()
        with (args.output_dir / "result.json").open("x", encoding="utf-8") as file:
            json.dump(result, file, indent=2)
            file.write("\n")
        print(json.dumps(result, indent=2), flush=True)


if __name__ == "__main__":
    raise SystemExit(main())
