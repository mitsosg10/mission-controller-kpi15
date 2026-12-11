#!/usr/bin/env python3
"""
KPI-15 verification run.

Target: >= 100 entities (robots + humans) collaborating simultaneously on one
Mission Controller instance.

WHAT IS REAL IN THIS RUN
  - The MQTT broker (amqtt), listening on TCP 127.0.0.1:1883.
  - The Mission Controller, started as a separate OS process via `main.py`,
    with its real MQTT client, validator, mission workers, per-UGV task queues,
    barrier engine and status publishing. No MC code is stubbed or patched.
  - All traffic is real MQTT over TCP, QoS 1.

WHAT IS SIMULATED
  - The UGVs. Each is an independent MQTT client that subscribes to its own
    task_request topic, acknowledges with task_status Executing, waits a
    configured service time, then reports Completed. It does not move, has no
    physics, and no perception.
  - The human operators. Each is an independent MQTT client that publishes
    operator commands (approve / pause / resume) on the operator topic.
  - The C2. One MQTT client that publishes the mission requests.

EVIDENCE
  Every MQTT message that crosses the broker is captured by an independent
  recorder client subscribed to '#', and written to events.csv with a broker
  arrival timestamp. All metrics in results.json are derived from that file,
  not from counters inside the Mission Controller.

Usage:
    python3 run_kpi15.py --robots 150 --operators 50 --duration 90
"""

import argparse, csv, json, os, platform, queue, shutil, signal, subprocess
import sys, threading, time, uuid
from collections import defaultdict
from datetime import datetime, timezone

import paho.mqtt.client as mqtt

BROKER_HOST = os.environ.get("KPI15_BROKER_HOST", "127.0.0.1")
BROKER_PORT = int(os.environ.get("KPI15_BROKER_PORT", "1883"))
MC_DIR = os.environ.get("KPI15_MC_DIR", "/home/claude/mc")


# ───────────────────────── recorder (independent evidence) ──────────────────
class Recorder:
    """Subscribes to '#' and writes every message to events.csv."""

    def __init__(self, path):
        self.rows = []
        self.lock = threading.Lock()
        self.path = path
        self.t0 = None
        self.client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, "kpi-recorder")
        self.client.on_connect = lambda c, u, f, rc, p: c.subscribe("#", qos=1)
        self.client.on_message = self._on_message

    def _on_message(self, client, userdata, msg):
        now = time.time()
        topic = msg.topic
        kind, entity, detail = self._classify(topic, msg.payload)
        with self.lock:
            self.rows.append((f"{now:.6f}",
                              f"{now - self.t0:.6f}" if self.t0 else "",
                              topic, kind, entity, detail, len(msg.payload)))

    @staticmethod
    def _classify(topic, payload):
        """Return (kind, entity, detail) for one message. Pure topic/payload parsing."""
        try:
            data = json.loads(payload.decode()).get("data", {})
        except Exception:
            data = {}
        parts = topic.split("/")
        if topic.startswith("ugv/") and "/task_request/" in topic:
            return "task_request", parts[1], data.get("task_id", "")
        if topic.startswith("ugv/") and "/task_status/" in topic:
            return "task_status", parts[1], f"{data.get('status','')}|{data.get('task_id','')}"
        if topic.startswith("ugv/") and topic.endswith("/ptz_control"):
            return "ptz_control", parts[1], f"pan={data.get('pan','')}"
        if topic.startswith("ugv/") and topic.endswith("/kinematic_state"):
            return "kinematic_state", parts[1], ""
        if topic.startswith("mission/request/"):
            return "mission_request", data.get("mission_id", parts[-1]), ""
        if topic.startswith("mission/status/"):
            return "mission_status", data.get("mission_id", parts[-1]), data.get("status", "")
        if topic.startswith("instruction/status/"):
            return "instruction_status", data.get("instruction_id", parts[-1]), data.get("status", "")
        if topic.startswith("operator/"):
            return "operator_command", parts[1], data.get("action", "")
        return "other", "", ""

    def start(self):
        self.t0 = time.time()
        self.client.connect(BROKER_HOST, BROKER_PORT, 60)
        self.client.loop_start()
        time.sleep(1.0)

    def stop_and_write(self):
        time.sleep(1.0)
        self.client.loop_stop()
        self.client.disconnect()
        with self.lock, open(self.path, "w", newline="") as f:
            w = csv.writer(f)
            w.writerow(["wall_clock_epoch", "t_since_start_s", "topic",
                        "kind", "entity", "detail", "payload_bytes"])
            w.writerows(self.rows)
        return len(self.rows)


# ───────────────────────── simulated UGV ────────────────────────────────────
class SimulatedUGV:
    """
    One MQTT client per vehicle.

    Behaviour: on task_request -> publish task_status 'Executing' immediately,
    wait service_time_s, publish 'Completed'. Also publishes kinematic_state
    at telemetry_hz. No motion model, no perception, no failure injection.
    """

    def __init__(self, ugv_id, service_time_s, telemetry_hz, stats):
        self.ugv_id = ugv_id
        self.service_time_s = service_time_s
        self.telemetry_hz = telemetry_hz
        self.stats = stats
        self.running = True
        self.active = {}          # task_id -> {"cancelled": bool}
        self.lock = threading.Lock()
        self.subscribed = threading.Event()
        self.client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, f"sim-{ugv_id}")
        self.client.on_connect = self._on_connect
        self.client.on_subscribe = lambda c, u, mid, rc, p: self.subscribed.set()
        self.client.on_message = self._on_message

    def _on_connect(self, client, userdata, flags, rc, props):
        client.subscribe(f"ugv/{self.ugv_id}/task_request/#", qos=1)

    def _status(self, task_id, status):
        payload = {
            "header": {"sender_id": self.ugv_id, "msg_id": str(uuid.uuid4()),
                       "utc_timestamp": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                       "msg_type": "update", "msg_content": "ugv/task_status"},
            "data": {"task_id": task_id, "status": status, "name": ""},
        }
        self.client.publish(f"ugv/{self.ugv_id}/task_status/{task_id}",
                            json.dumps(payload), qos=1)

    def _on_message(self, client, userdata, msg):
        """
        Faithful vehicle behaviour for the task protocol:

        - A task_request with a payload starts execution of that task_id.
        - An EMPTY payload on a task_request topic is the Mission Controller
          cancelling that task (it does this on operator Pause). The vehicle
          abandons the task and reports nothing.
        - A task_request repeating a task_id that is already in flight is a
          re-send of the same task, not a second concurrent task. The Mission
          Controller re-sends the original task_id on operator Resume. Counting
          it as a new task would wrongly show two tasks on one vehicle.
        """
        topic_parts = msg.topic.split("/")
        topic_task_id = topic_parts[-1] if len(topic_parts) >= 4 else None

        # Empty payload == cancel this task
        if not msg.payload or not msg.payload.strip():
            if topic_task_id:
                with self.lock:
                    if topic_task_id in self.active:
                        self.active[topic_task_id]["cancelled"] = True
                        self.active.pop(topic_task_id, None)
                with self.stats["lock"]:
                    self.stats["cancels"] += 1
            return

        try:
            data = json.loads(msg.payload.decode()).get("data", {})
        except Exception:
            return
        task_id = data.get("task_id") or topic_task_id
        if not task_id:
            return

        with self.lock:
            if task_id in self.active:          # re-send of a task already running
                with self.stats["lock"]:
                    self.stats["resends"] += 1
                return
            state = {"cancelled": False}
            self.active[task_id] = state
            n = len(self.active)

        with self.stats["lock"]:
            self.stats["per_ugv_tasks"][self.ugv_id] += 1
            self.stats["peak_inflight"][self.ugv_id] = max(
                self.stats["peak_inflight"][self.ugv_id], n)
            if n > 1:
                self.stats["violations"].append(
                    (self.ugv_id, task_id, n, sorted(self.active.keys())))

        def execute():
            self._status(task_id, "Executing")
            time.sleep(self.service_time_s)
            with self.lock:
                if state["cancelled"]:
                    return
                self.active.pop(task_id, None)
            self._status(task_id, "Completed")

        threading.Thread(target=execute, daemon=True).start()

    def _telemetry(self):
        period = 1.0 / self.telemetry_hz if self.telemetry_hz > 0 else None
        if period is None:
            return
        while self.running:
            payload = {
                "header": {"sender_id": self.ugv_id, "msg_id": str(uuid.uuid4()),
                           "msg_type": "update", "msg_content": "ugv/kinematic_state"},
                "data": {"location": {"latitude": 48.8181, "longitude": 2.3968, "altitude": 0}},
            }
            self.client.publish(f"ugv/{self.ugv_id}/kinematic_state",
                                json.dumps(payload), qos=0)
            time.sleep(period)

    def start(self):
        self.client.connect(BROKER_HOST, BROKER_PORT, 60)
        self.client.loop_start()
        threading.Thread(target=self._telemetry, daemon=True).start()

    def stop(self):
        self.running = False
        try:
            self.client.loop_stop(); self.client.disconnect()
        except Exception:
            pass


# ───────────────────────── simulated human operator ─────────────────────────
class SimulatedOperator:
    """One MQTT client per human operator."""

    def __init__(self, operator_id):
        self.operator_id = operator_id
        self.client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, f"op-{operator_id}")

    def start(self):
        self.client.connect(BROKER_HOST, BROKER_PORT, 60)
        self.client.loop_start()

    def command(self, mission_id, action, instruction_id=None):
        data = {"action": action}
        if instruction_id:
            data["instruction_id"] = instruction_id
        payload = {
            "header": {"sender_id": self.operator_id, "msg_id": str(uuid.uuid4()),
                       "utc_timestamp": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                       "msg_type": "command", "msg_content": "operator/command"},
            "data": data,
        }
        self.client.publish(f"operator/{self.operator_id}/mission/{mission_id}",
                            json.dumps(payload), qos=1)

    def stop(self):
        try:
            self.client.loop_stop(); self.client.disconnect()
        except Exception:
            pass


# ───────────────────────── mission payloads ─────────────────────────────────
def patrol_mission(mid, ugv_id, idx):
    return {
        "header": {"sender_id": "C2", "msg_id": str(uuid.uuid4()),
                   "utc_timestamp": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                   "msg_type": "request", "msg_content": "mission/request"},
        "data": {"mission_id": mid, "name": f"Perimeter patrol {idx}",
                 "mode": "Solo", "wanted_state": "New",
                 "instructions": [{
                     "instruction_id": f"i-pat-{idx:04d}", "type": "Patrol",
                     "name": f"Patrol {idx}", "ugvs": [ugv_id], "tolerance": "0.5",
                     "path": [[48.8181 + idx * 1e-4, 2.3968],
                              [48.8182 + idx * 1e-4, 2.3969],
                              [48.8183 + idx * 1e-4, 2.3970]]}]}}


def gated_waa_mission(mid, ugv_id, operator_id, idx):
    """Wide Area Assessment held at a human-approval barrier."""
    inst_id = f"i-waa-{idx:04d}"
    return {
        "header": {"sender_id": "C2", "msg_id": str(uuid.uuid4()),
                   "utc_timestamp": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                   "msg_type": "request", "msg_content": "mission/request"},
        "data": {"mission_id": mid, "name": f"Assessment {idx}",
                 "mode": "Solo", "wanted_state": "New",
                 "instructions": [
                     {"instruction_id": f"i-nav-{idx:04d}", "type": "NavigateTo",
                      "name": f"Approach {idx}", "ugvs": [ugv_id],
                      "latitude": f"{48.8181 + idx * 1e-4:.6f}", "longitude": "2.3968"},
                     {"instruction_id": inst_id, "type": "WideAreaAssessment",
                      "name": f"Assess {idx}", "ugvs": [ugv_id],
                      "latitude": f"{48.8181 + idx * 1e-4:.6f}", "longitude": "2.3968",
                      "ptz_rotation": "manual",
                      "ptz_sweep": [{"pan": "-45", "dwell_s": 0.5},
                                    {"pan": "0", "dwell_s": 0.5},
                                    {"pan": "45", "dwell_s": 0.5}],
                      "requires_barrier": [f"b-{idx:04d}"]}],
                 "barriers": [{"id": f"b-{idx:04d}", "participants": [ugv_id],
                               "conditions": [{"type": "operator_approval",
                                               "source": {"operator_id": operator_id,
                                                          "instruction_id": inst_id},
                                               "when": {"operator_action": "approve"}}],
                               "rule": "all"}]}, }


# ───────────────────────── main ─────────────────────────────────────────────
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--robots", type=int, default=150)
    ap.add_argument("--operators", type=int, default=50)
    ap.add_argument("--duration", type=float, default=90.0, help="measurement window, seconds")
    ap.add_argument("--service-time", type=float, default=1.5,
                    help="simulated seconds for a vehicle to execute one task")
    ap.add_argument("--telemetry-hz", type=float, default=1.0)
    ap.add_argument("--outdir", default=None,
                    help="where to write this run's evidence "
                         "(default: ./logs/run_<timestamp>)")
    ap.add_argument("--mc-path", default=MC_DIR,
                    help="directory holding the Mission Controller's main.py "
                         "(default: $KPI15_MC_DIR or %(default)s)")
    args = ap.parse_args()

    run_id = datetime.now().strftime("%Y%m%dT%H%M%S")
    outdir = args.outdir or os.path.join(os.getcwd(), "logs", f"run_{run_id}")
    os.makedirs(outdir, exist_ok=True)
    log_path = os.path.join(outdir, "run.log")
    logf = open(log_path, "w")

    def log(msg):
        line = f"[{time.time() - T0:8.2f}s] {msg}" if 'T0' in globals() else msg
        print(line, flush=True)
        logf.write(line + "\n"); logf.flush()

    global T0
    T0 = time.time()
    log(f"=== KPI-15 verification run {run_id} ===")
    log(f"robots={args.robots} operators={args.operators} "
        f"entities={args.robots + args.operators} duration={args.duration}s "
        f"service_time={args.service_time}s telemetry={args.telemetry_hz}Hz")

    # ── environment record ──────────────────────────────────────────────────
    import importlib.metadata as md
    env = {
        "run_id": run_id,
        "utc_start": datetime.now(timezone.utc).isoformat(),
        "python": sys.version.split()[0],
        "platform": platform.platform(),
        "processor": platform.processor() or "n/a",
        "cpu_count": os.cpu_count(),
        "broker": f"amqtt {md.version('amqtt')} on {BROKER_HOST}:{BROKER_PORT} (TCP, QoS1, anonymous)",
        "paho_mqtt": md.version("paho-mqtt"),
        "parameters": vars(args),
    }
    try:
        with open("/proc/meminfo") as f:
            env["mem_total_kB"] = int(f.readline().split()[1])
    except Exception:
        pass
    json.dump(env, open(os.path.join(outdir, "environment.json"), "w"), indent=2)

    # ── 1. recorder ─────────────────────────────────────────────────────────
    rec = Recorder(os.path.join(outdir, "events.csv"))
    rec.start()
    log("recorder subscribed to '#'")

    # ── 2. Mission Controller as a separate process ─────────────────────────
    mc_env = dict(os.environ,
                  MQTT_BROKER_IP=BROKER_HOST, MQTT_BROKER_PORT=str(BROKER_PORT),
                  MQTT_USERNAME="", MQTT_PASSWORD="",
                  TASK_TIMEOUT_SECONDS="300", PYTHONUNBUFFERED="1")
    mc_log = open(os.path.join(outdir, "mission_controller.log"), "w")
    mc = subprocess.Popen([sys.executable, "-u", "main.py"], cwd=args.mc_path,
                          stdout=mc_log, stderr=subprocess.STDOUT, env=mc_env)
    log(f"Mission Controller started as PID {mc.pid} (separate OS process)")
    time.sleep(8)
    if mc.poll() is not None:
        log("!! Mission Controller exited early - see mission_controller.log")
        sys.exit(1)

    # ── 3. fleet of simulated vehicles ──────────────────────────────────────
    stats = {"lock": threading.Lock(),
             "per_ugv_tasks": defaultdict(int),
             "peak_inflight": defaultdict(int),
             "violations": [],
             "resends": 0,        # same task_id re-sent after an operator Resume
             "cancels": 0}        # empty-payload task cancellations (operator Pause)
    robots = [f"ugv-{i:04d}" for i in range(args.robots)]
    sims = [SimulatedUGV(r, args.service_time, args.telemetry_hz, stats) for r in robots]
    for s in sims:
        s.start()
    # Wait for every vehicle's SUBSCRIBE to be acknowledged by the broker before
    # any mission is published. Without this gate a vehicle can miss its first
    # task_request, which looks like a Mission Controller stall but is a defect
    # of the test harness.
    t_sub = time.time()
    not_ready = [s.ugv_id for s in sims if not s.subscribed.wait(timeout=30)]
    if not_ready:
        log(f"!! {len(not_ready)} vehicles failed to subscribe: {not_ready[:5]}")
        sys.exit(1)
    log(f"{len(sims)} simulated vehicles connected and subscribed "
        f"(all SUBACKs in {time.time() - t_sub:.2f}s)")

    operators = [SimulatedOperator(f"operator-{i:03d}") for i in range(args.operators)]
    for o in operators:
        o.start()
    log(f"{len(operators)} simulated human operators connected to the broker")

    # ── 4. C2 publishes the missions ────────────────────────────────────────
    c2 = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, "c2-publisher")
    c2.connect(BROKER_HOST, BROKER_PORT, 60); c2.loop_start()

    gated = {}          # mission_id -> (operator, instruction_id)
    patrols = []
    t_admit = time.time()
    for i, ugv in enumerate(robots):
        mid = f"m-{i:04d}"
        if i % 3 == 2 and operators:                      # one third human-gated
            op = operators[i % len(operators)].operator_id
            payload = gated_waa_mission(mid, ugv, op, i)
            gated[mid] = (op, f"i-waa-{i:04d}")
        else:
            payload = patrol_mission(mid, ugv, i)
            patrols.append(mid)
        c2.publish(f"mission/request/{mid}", json.dumps(payload), qos=1)
    log(f"C2 published {len(robots)} mission requests in {time.time() - t_admit:.2f}s "
        f"({len(patrols)} patrol, {len(gated)} human-gated assessment)")

    # ── 5. concurrency sampling ─────────────────────────────────────────────
    conc_path = os.path.join(outdir, "concurrency.csv")
    concf = open(conc_path, "w", newline="")
    cw = csv.writer(concf)
    cw.writerow(["t_since_start_s", "robots_with_task_in_flight",
                 "robots_active_cumulative", "operators_connected", "entities_engaged"])
    sampling = {"stop": False, "peak": 0, "samples": []}

    def sampler():
        while not sampling["stop"]:
            t = time.time() - T0
            with stats["lock"]:
                active_cum = len([u for u, n in stats["per_ugv_tasks"].items() if n > 0])
            inflight = sum(1 for s in sims if s.active)
            engaged = active_cum + len(operators)
            sampling["peak"] = max(sampling["peak"], engaged)
            sampling["samples"].append((t, inflight, active_cum, engaged))
            cw.writerow([f"{t:.2f}", inflight, active_cum, len(operators), engaged])
            concf.flush()
            time.sleep(1.0)

    threading.Thread(target=sampler, daemon=True).start()

    time.sleep(12)
    with stats["lock"]:
        active = len([u for u, n in stats["per_ugv_tasks"].items() if n > 0])
    log(f"{active}/{len(robots)} vehicles have received at least one task; "
        f"{len(gated)} assessments waiting at their human-approval barrier")

    # ── 6. humans act: concurrent approvals ─────────────────────────────────
    t_app = time.time()
    threads = []
    for op in operators:
        mine = [(mid, iid) for mid, (o, iid) in gated.items() if o == op.operator_id]

        def approve(op=op, mine=mine):
            for mid, iid in mine:
                op.command(mid, "approve", instruction_id=iid)

        th = threading.Thread(target=approve, daemon=True)
        threads.append(th); th.start()
    for th in threads:
        th.join()
    log(f"{len(operators)} operators issued {len(gated)} approvals concurrently "
        f"in {time.time() - t_app:.2f}s")

    # ── 7. humans act again: pause / resume on live patrols ─────────────────
    time.sleep(10)
    sample = patrols[:len(operators)]
    t_pr = time.time()
    for op, mid in zip(operators, sample):
        op.command(mid, "pause")
    time.sleep(3)
    for op, mid in zip(operators, sample):
        op.command(mid, "resume")
    log(f"{len(sample)} missions paused and resumed by operators in "
        f"{time.time() - t_pr:.2f}s")

    # ── 8. hold the measurement window ──────────────────────────────────────
    remaining = args.duration - (time.time() - T0)
    if remaining > 0:
        log(f"holding steady state for {remaining:.0f}s ...")
        time.sleep(remaining)

    # ── 9. resource snapshot of the MC process ──────────────────────────────
    proc = {}
    try:
        with open(f"/proc/{mc.pid}/status") as f:
            for line in f:
                if line.startswith(("VmRSS", "Threads")):
                    k, v = line.split(":", 1)
                    proc[k.strip()] = v.strip()
        with open(f"/proc/{mc.pid}/stat") as f:
            fields = f.read().split()
            ticks = os.sysconf("SC_CLK_TCK")
            proc["cpu_seconds_user"] = round(int(fields[13]) / ticks, 2)
            proc["cpu_seconds_sys"] = round(int(fields[14]) / ticks, 2)
    except Exception as e:
        proc["error"] = str(e)
    log(f"Mission Controller process: {proc}")

    # ── 10. shutdown ────────────────────────────────────────────────────────
    sampling["stop"] = True
    time.sleep(1.2)
    concf.close()

    log("stopping fleet, operators and Mission Controller")
    for s in sims:
        s.stop()
    for o in operators:
        o.stop()
    c2.loop_stop(); c2.disconnect()
    mc.send_signal(signal.SIGINT)
    try:
        mc.wait(timeout=15)
    except subprocess.TimeoutExpired:
        mc.kill()
    mc_log.close()

    n_events = rec.stop_and_write()
    log(f"recorder captured {n_events} MQTT messages -> events.csv")

    # ── 11. results from the simulator side (events.csv is analysed separately)
    with stats["lock"]:
        results = {
            "run_id": run_id,
            "entities": {"robots": args.robots, "operators": args.operators,
                         "total": args.robots + args.operators},
            "robots_that_executed_tasks": len([u for u, n in stats["per_ugv_tasks"].items() if n > 0]),
            "tasks_executed_total": sum(stats["per_ugv_tasks"].values()),
            "max_concurrent_tasks_on_any_vehicle": max(stats["peak_inflight"].values()) if stats["peak_inflight"] else 0,
            "one_task_per_vehicle_violations": len(stats["violations"]),
            "violation_detail": stats["violations"][:10],
            "task_resends_after_resume": stats["resends"],
            "task_cancellations_on_pause": stats["cancels"],
            "peak_entities_engaged_sampled": sampling["peak"],
            "measurement_window_s": round(time.time() - T0, 1),
            "mission_controller_process": proc,
            "mqtt_messages_recorded": n_events,
        }
    json.dump(results, open(os.path.join(outdir, "results_simulator_side.json"), "w"), indent=2)
    log("results_simulator_side.json written")
    log(f"=== run complete: {outdir} ===")
    logf.close()
    print(f"\nOUTPUT_DIR={outdir}")


if __name__ == "__main__":
    main()
