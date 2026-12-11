#!/usr/bin/env python3
"""
Derive the KPI-15 metrics from events.csv alone.

events.csv is the recording made by an MQTT client subscribed to '#'. It is
independent of the Mission Controller and of the vehicle simulator: it contains
only what actually crossed the broker. Every number this script prints can be
re-derived from that file by a third party.

Usage:  python3 analyze_events.py <run_dir>
"""
import csv, json, sys, collections

run_dir = sys.argv[1]
rows = list(csv.DictReader(open(f"{run_dir}/events.csv")))
for r in rows:
    r["t"] = float(r["t_since_start_s"]) if r["t_since_start_s"] else 0.0

kinds = collections.Counter(r["kind"] for r in rows)

# ── entities observed on the bus ────────────────────────────────────────────
robots_tasked = {r["entity"] for r in rows if r["kind"] == "task_request" and r["entity"]}
robots_seen = {r["entity"] for r in rows if r["kind"] in ("task_request", "kinematic_state") and r["entity"]}
operators = {r["entity"] for r in rows if r["kind"] == "operator_command" and r["entity"]}

# ── per-vehicle task intervals ──────────────────────────────────────────────
# A task is open from its first task_request until the vehicle reports a
# terminal status for it. A repeated task_request for a task_id already open is
# a re-send after an operator Resume and does not open a second task.
open_at = {}          # task_id -> (ugv, t_start)
intervals = collections.defaultdict(list)   # ugv -> [(start, end)]
resends = 0
for r in rows:
    if r["kind"] == "task_request" and r["detail"]:
        tid = r["detail"]
        if tid in open_at:
            resends += 1
            continue
        open_at[tid] = (r["entity"], r["t"])
    elif r["kind"] == "task_status" and "|" in r["detail"]:
        status, tid = r["detail"].split("|", 1)
        if status.lower() in ("completed", "succeeded", "failed") and tid in open_at:
            ugv, t0 = open_at.pop(tid)
            intervals[ugv].append((t0, r["t"]))

# unterminated tasks still open at end of run
still_open = len(open_at)

# ── overlap check: two tasks open on the same vehicle at once ───────────────
overlaps = []
for ugv, iv in intervals.items():
    iv.sort()
    for a, b in zip(iv, iv[1:]):
        if b[0] < a[1] - 1e-6:
            overlaps.append({"ugv": ugv, "first": a, "second": b})

# ── concurrency over time (1 s sampling) ────────────────────────────────────
t_end = max((r["t"] for r in rows), default=0.0)
samples = []
t = 0.0
while t <= t_end:
    n = sum(1 for ugv, iv in intervals.items() if any(s <= t <= e for s, e in iv))
    samples.append((round(t, 1), n))
    t += 1.0
peak_vehicles_busy = max((n for _, n in samples), default=0)

# ── throughput over the steady window (exclude first and last 10 s) ─────────
reqs = sorted(r["t"] for r in rows if r["kind"] == "task_request")
lo, hi = 10.0, max(t_end - 10.0, 10.0)
steady = [x for x in reqs if lo <= x <= hi]
throughput = len(steady) / (hi - lo) if hi > lo else 0.0

# ── human-in-the-loop: approval -> instruction released ─────────────────────
approvals = [r for r in rows if r["kind"] == "operator_command" and r["detail"] == "approve"]
first_approve = min((r["t"] for r in approvals), default=None)
last_approve = max((r["t"] for r in approvals), default=None)
# instruction statuses that went InProgress after the approvals began
released = [r for r in rows if r["kind"] == "instruction_status"
            and r["detail"] == "InProgress" and "waa" in r["entity"]
            and first_approve is not None and r["t"] >= first_approve]
released_ids = {r["entity"] for r in released}

mission_status = collections.Counter(r["detail"] for r in rows if r["kind"] == "mission_status")

out = {
    "source": "events.csv (independent MQTT recording, broker-side)",
    "window_s": round(t_end, 1),
    "message_counts_by_kind": dict(kinds),
    "total_messages": len(rows),
    "entities_observed": {
        "robots_that_received_tasks": len(robots_tasked),
        "robots_seen_on_bus": len(robots_seen),
        "human_operators_that_issued_commands": len(operators),
        "total": len(robots_seen) + len(operators),
    },
    "tasks": {
        "task_requests_published": kinds.get("task_request", 0),
        "tasks_completed": sum(len(v) for v in intervals.values()),
        "tasks_still_open_at_end": still_open,
        "task_resends_after_resume": resends,
    },
    "one_task_per_vehicle": {
        "overlapping_task_pairs_detected": len(overlaps),
        "examples": overlaps[:5],
        "verdict": "HELD" if not overlaps else "VIOLATED",
    },
    "concurrency": {
        "peak_vehicles_with_task_in_flight": peak_vehicles_busy,
        "peak_entities_engaged": peak_vehicles_busy + len(operators),
    },
    "throughput_steady_state": {
        "window_s": [lo, round(hi, 1)],
        "task_requests": len(steady),
        "task_requests_per_second": round(throughput, 1),
    },
    "human_in_the_loop": {
        "approve_commands": len(approvals),
        "approval_burst_s": round(last_approve - first_approve, 3) if approvals else None,
        "assessments_released_after_approval": len(released_ids),
        "pause_commands": sum(1 for r in rows if r["kind"] == "operator_command" and r["detail"] == "pause"),
        "resume_commands": sum(1 for r in rows if r["kind"] == "operator_command" and r["detail"] == "resume"),
    },
    "mission_status_messages": dict(mission_status),
}

json.dump(out, open(f"{run_dir}/results_broker_side.json", "w"), indent=2)
with open(f"{run_dir}/concurrency_from_events.csv", "w", newline="") as f:
    w = csv.writer(f); w.writerow(["t_s", "vehicles_with_task_in_flight"]); w.writerows(samples)

print(json.dumps(out, indent=2))
