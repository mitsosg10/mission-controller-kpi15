# KPI-15 — Test Protocol and Evidence

**KPI-15.** *Develop a module enabling synergistic collaboration of human and robot systems in hazardous environments. Number of entities (robots and humans) simultaneously collaborating ≥ 100.*

**Module under test.** Mission Controller (MC), UGV segment.
**Protocol version.** 2.0 (broker-in-the-loop).
**Run dates.** 2026-12-04.
**Author's note.** This protocol supersedes the earlier in-process measurement (protocol 1.0), in which the MQTT layer was replaced by a stub. In this version the message broker is real and the Mission Controller runs as a separate operating-system process. Section 8 states the difference explicitly, because the headline numbers are not comparable between the two.

---

## 1. What the reviewers asked

1. *How was the test done?* — Sections 3 to 6.
2. *What exactly was simulated?* — Section 4, stated without hedging.
3. *Where are the logs?* — Section 7 (file manifest, raw artefacts attached).

---

## 2. Operational definitions

The KPI wording needs to be made measurable before anything can be claimed.

| Term in the KPI | Definition used in this test | How it is measured |
|---|---|---|
| **Entity** | One independently addressed participant on the mission bus: either a robot (its own MQTT client and topic namespace) or a human operator (its own MQTT client and operator topic) | Count of distinct `ugv_id` values that received at least one task, plus distinct `operator_id` values that issued at least one command, taken from the recorded message log |
| **Robot** | A UGV addressed as `ugv/<ugv_id>/…` that accepts tasks and reports status | — |
| **Human** | An operator addressed as `operator/<operator_id>/mission/<mission_id>` that approves, pauses, resumes or cancels | — |
| **Simultaneously** | Within the same measurement window, with overlap demonstrated at a single sampled instant | 1 Hz sampling of how many distinct vehicles have an open task at that instant, derived from the log |
| **Collaborating** | Participating in the same coordinated mission set under one Mission Controller, including human decisions that gate robot actions | Human approvals release robot instructions held at barriers; operator pause/resume acts on live robot missions |

**Acceptance criteria, fixed before the runs:**

- **A1** — At least 100 distinct entities observed on the bus in one run.
- **A2** — Every robot that was given a mission executes at least one task.
- **A3** — The one-task-per-vehicle invariant holds: no vehicle ever has two tasks open at the same time.
- **A4** — Human-in-the-loop coupling is demonstrated: instructions held at an operator-approval barrier are released only after the operator's command, and the release is observed in the log.
- **A5** — No mission fails for reasons internal to the Mission Controller during the window.

---

## 3. System under test and test architecture

```
   ┌──────────────┐   mission/request/#      ┌──────────────────┐
   │  C2 client   │ ───────────────────────► │                  │
   │  (simulated) │                          │                  │
   └──────────────┘                          │   MQTT broker    │
   ┌──────────────┐   operator/<id>/...      │   amqtt 0.12.2   │
   │  50 operator │ ───────────────────────► │   127.0.0.1:1883 │
   │  clients     │                          │   TCP, QoS 1     │
   │  (simulated) │                          │                  │
   └──────────────┘                          │     REAL         │
   ┌──────────────┐   ugv/<id>/task_status   │                  │
   │ 150 vehicle  │ ◄──────────────────────► │                  │
   │ clients      │   ugv/<id>/task_request  │                  │
   │ (simulated)  │   ugv/<id>/kinematic_… │                  │
   └──────────────┘                          └────────┬─────────┘
                                                      │
                                       ┌──────────────┴──────────────┐
                                       │   Mission Controller        │
                                       │   separate OS process       │
                                       │   python3 main.py           │
                                       │   REAL, UNMODIFIED          │
                                       └─────────────────────────────┘
                                                      │
                                       ┌──────────────┴──────────────┐
                                       │  Recorder client            │
                                       │  subscribed to '#'          │
                                       │  → events.csv               │
                                       └─────────────────────────────┘
```

Every arrow is real MQTT traffic over TCP. Nothing is passed between components in memory.

---

## 4. What is real and what is simulated

This is the question the reviewers asked most directly, so it is answered component by component, with no aggregation.

### 4.1 Real — not stubbed, not patched, not mocked

| Component | Detail |
|---|---|
| **Mission Controller** | Started as a separate OS process (`python3 main.py`) from the delivered source tree. Its own MQTT client (`paho-mqtt 2.1.0`), mission validator, mission worker threads, per-UGV task queues, barrier engine, instruction dispatcher and status publishing all execute normally. No source file is modified for the test, and no test code is imported into the MC process. |
| **MQTT broker** | `amqtt 0.12.2`, a real MQTT 3.1.1 broker, listening on TCP `127.0.0.1:1883`. All sessions are real TCP connections. |
| **Transport** | Real MQTT over TCP, QoS 1 for mission, task and operator traffic, QoS 0 for vehicle telemetry. Real serialisation, real network stack, real broker fan-out. |
| **Protocol** | The mission request, task request, task status, instruction status, mission status, PTZ control and operator command payloads are the production message formats. |

### 4.2 Simulated

| Component | What is simulated | What is **not** modelled — limitations |
|---|---|---|
| **UGVs (robots)** | One MQTT client per vehicle. Subscribes to its own `task_request` topic. On receiving a task it publishes `task_status: Executing`, waits a fixed service time (**1.5 s**), then publishes `Completed`. It honours task cancellation (empty payload on the task topic) and treats a repeated `task_id` as a re-send rather than a new task. It publishes `kinematic_state` at 1 Hz from a fixed position. | **No motion, no kinematics, no physics.** No navigation, no perception, no camera, no battery, no localisation error. Service time is constant, not distributed. **No failure injection**: the vehicles never report `Failed`, never go silent, never disconnect. Position telemetry is a constant, so it does not exercise `pose_within` barriers meaningfully. |
| **Human operators** | One MQTT client per operator, publishing real operator commands (`approve`, `pause`, `resume`) on the operator topic. Approvals for all gated missions are issued concurrently, one thread per operator. | **No human reaction time, no decision latency, no user interface.** The operator is a message source only. It does not read status before deciding. |
| **C2** | One MQTT client publishing the mission requests. | Publishes all missions in one burst; does not model a realistic tasking cadence. |

### 4.3 Not exercised in this run

- **ScanArea planning.** The reinforcement-learning planner is not loaded, because its model files are not present in the test environment. The Mission Controller continues without it; no mission in this test uses `ScanArea`, and the KPI claim does not depend on it.
- **Real radio or field network.** The broker is on loopback. Latency, packet loss, roaming and bandwidth limits of a field network are not represented.

---

## 5. Mission mix

Chosen so that both continuous robot activity and human-gated activity are present at the same time.

| Share | Mission | Behaviour during the window |
|---|---|---|
| Two thirds of robots | **Patrol** — 3 waypoints, loops until cancelled | Continuous task traffic for the whole run. Each waypoint is one `NavigateTo` task; the next is only sent after the vehicle reports the previous one complete. |
| One third of robots | **NavigateTo → WideAreaAssessment**, with the assessment held at an `operator_approval` barrier | Approaches the observation point, then **waits for a named human operator**. On approval it performs a 3-pose PTZ sweep and completes. |

Each gated assessment is bound to one specific operator ID, so the release is attributable to that operator's command and cannot happen by accident.

---

## 6. Procedure

Executed by `run_kpi15.py`, single command, fully scripted.

| Step | Action |
|---|---|
| 1 | Record the environment (OS, CPU count, memory, Python, broker and client library versions, all run parameters) → `environment.json` |
| 2 | Start the recorder client, subscribed to `#` |
| 3 | Start the Mission Controller as a separate process; wait 8 s for broker connection and subscription |
| 4 | Connect all vehicle clients; **wait for every SUBACK** before proceeding |
| 5 | Connect all operator clients |
| 6 | C2 publishes all mission requests |
| 7 | Sample concurrency at 1 Hz → `concurrency.csv` |
| 8 | t+12 s: record how many vehicles are active and how many assessments are held at their barriers |
| 9 | All operators issue their approvals **concurrently**, one thread each |
| 10 | t+10 s later: operators pause, then resume, a sample of live patrol missions |
| 11 | Hold steady state to the end of the window |
| 12 | Snapshot the MC process (RSS, thread count, CPU seconds) from `/proc` |
| 13 | Stop everything; write logs and both results files |

Step 4 matters: in an earlier attempt the missions were published before some vehicles' subscriptions were acknowledged, so those vehicles never saw their first task and appeared stalled. That was a defect of the test harness, not of the Mission Controller, and the SUBACK gate removes it.

---

## 7. Evidence produced per run

| File | Content |
|---|---|
| `events.csv` | **Primary evidence.** Every MQTT message that crossed the broker, with arrival timestamp, topic, classified kind, entity and payload size. Produced by a client independent of both the MC and the vehicle simulator. |
| `results_broker_side.json` | All KPI metrics, derived from `events.csv` only, by `analyze_events.py` |
| `results_simulator_side.json` | The same quantities counted independently inside the vehicle simulator — a cross-check |
| `concurrency.csv` | 1 Hz sampling of engaged entities during the run |
| `concurrency_from_events.csv` | The same curve re-derived from the message log |
| `mission_controller.log` | Full stdout of the Mission Controller process |
| `run.log` | Timestamped procedure trace |
| `environment.json` | Environment and parameters |
| `broker.log` | Broker log |

Two independent derivations of the headline numbers are provided deliberately: one from inside the test harness, one from the message recording. They agree.

---

## 8. Relationship to the earlier figure

An earlier internal measurement reported *274 task requests per second at 100 entities*. That run replaced the MQTT layer with an in-process stub and used a 0.2 s vehicle service time. It measured how fast the orchestration logic could cycle, and nothing else.

**The numbers in this protocol are not comparable to it and are lower by design.** With a real broker and a realistic 1.5 s vehicle service time, task throughput is bounded by the simulated vehicles, not by the Mission Controller: *n* vehicles each taking 1.5 s per task cannot generate more than *n*/1.5 task requests per second however fast the controller is. The observed rates match that bound, which is the expected result and is **evidence that the controller is not the limiting factor**.

For headroom, the meaningful figure is the Mission Controller's own resource consumption (Section 9), not throughput.

---

## 9. Results

Two runs. Both on the same host: 2 CPU cores, 8 GB RAM, Linux 6.18, Python 3.13.18.

| Measure | Run A — KPI threshold | Run B — headroom |
|---|---|---|
| Robots / human operators | 80 / 20 | 150 / 50 |
| **Entities observed on the bus** | **100** | **200** |
| Robots that executed at least one task | 80 / 80 | 150 / 150 |
| **Peak vehicles with a task in flight at one instant** | **80** | **149** |
| Overlapping tasks on any one vehicle | **0** | **0** |
| Task requests dispatched | 4,700 | 9,676 |
| Sustained task rate | 33.9 /s | 58.2 /s |
| MQTT messages recorded | 39,256 | 81,102 |
| Human approvals issued concurrently | 26 in 0.075 s | 50 in 0.155 s |
| Gated assessments released by those approvals | 26 / 26 | 50 / 50 |
| Missions paused and resumed by operators | 20 | 50 |
| Missions failed for internal reasons | 0 | 0 |
| MC process threads | 112 | 204 |
| MC resident memory | 45.8 MB | 51.5 MB |
| **MC CPU consumed over the 120 s window** | **8.6 CPU-s = 7.1 % of one core** | **16.3 CPU-s = 13.6 % of one core** |

### Acceptance criteria

| | Criterion | Run A | Run B |
|---|---|---|---|
| A1 | ≥ 100 entities observed | **PASS** (100) | **PASS** (200) |
| A2 | Every tasked robot executes ≥ 1 task | **PASS** (80/80) | **PASS** (150/150) |
| A3 | One-task-per-vehicle invariant holds | **PASS** (0 overlaps) | **PASS** (0 overlaps) |
| A4 | Human approval releases gated instructions | **PASS** (26/26) | **PASS** (50/50) |
| A5 | No internally caused mission failure | **PASS** | **PASS** |

### Reading the numbers

**Entity count.** 100 and 200 distinct entities were observed on the bus, counted from the message log by distinct `ugv_id` and `operator_id`. KPI-15 requires 100; Run B doubles it.

**Simultaneity.** At the peak sampled instant, 80 (Run A) and 149 (Run B) distinct vehicles each had an open task at the same moment — not merely active within the window. Steady state settles lower (54 and 100 vehicles respectively) because the gated assessments complete and their vehicles go idle, while the patrol missions continue indefinitely. The full 1 Hz curve is in `concurrency_from_events.csv`.

**Throughput is vehicle-bound, not controller-bound.** With a 1.5 s vehicle service time, *n* busy vehicles cannot generate more than *n* / 1.5 task requests per second. Run B's steady state of ~100 busy vehicles gives a ceiling of ~67 /s; the observed 58.2 /s sits just under it. The controller is not the constraint.

**Headroom is visible in CPU, not in throughput.** Doubling the entity count doubled the controller's CPU consumption — 7.1 % to 13.6 % of a single core — which is linear and leaves roughly a factor of seven of headroom on one core of this small 2-core host before CPU becomes the limit. Memory grew by 5.7 MB for 100 additional entities. Thread count tracks missions at approximately 1.35 threads per active mission.

**Human coupling.** In Run B, 50 assessments sat at their barriers and none advanced until its own named operator approved it; all 50 then advanced. Approval to release was observed in the log for every one. This is the mechanism that makes the collaboration synergistic rather than parallel, and it is the part of the KPI that an entity count alone does not demonstrate.

---

## 10. Threats to validity

Stated so the reviewers do not have to find them.

1. **Vehicle behaviour is idealised.** Constant service time, no failures, no disconnections, no late replies. A field fleet will produce failures and timeouts that this run does not exercise. The failure paths are covered separately by the functional test suite (19 checks), not here.
2. **Loopback network.** No latency, loss or bandwidth constraint. A field deployment adds all three.
3. **Host is small.** 2 CPU cores. This bounds the achievable throughput and is reported alongside the result; it does not affect the entity count, which is what the KPI asks for.
4. **Telemetry is static.** Vehicles report a fixed position, so `pose_within` barrier evaluation is exercised for cost but not for correctness.
5. **The operators are message sources.** The KPI counts humans as collaborating entities; this test demonstrates the *mechanism* by which a human gates and controls robot activity, not human factors or usability.
6. **One mission per robot.** Each robot runs one mission at a time, which is the controller's intended model, but it means the entity count and the mission count are coupled.

What this test **does** establish: one Mission Controller instance, over a real broker, accepts, validates, dispatches and tracks missions for ≥ 100 independently addressed entities at once, maintains per-vehicle task isolation throughout, and correctly couples human decisions to robot execution.

---

## 11. Reproduction

```bash
# 1. Dependencies
pip install -r requirements.txt

# 2. Broker
amqtt -c scripts/broker.yaml         # TCP 127.0.0.1:1883, anonymous

# 3. Run (--mc-path is the directory holding the Mission Controller's main.py)
python3 scripts/run_kpi15.py --robots 80  --operators 20 --duration 120 \
        --service-time 1.5 --mc-path /path/to/mission-controller
python3 scripts/run_kpi15.py --robots 150 --operators 50 --duration 120 \
        --service-time 1.5 --mc-path /path/to/mission-controller

# 4. Derive the metrics from the message log alone
python3 scripts/analyze_events.py logs/run_<timestamp>
```

To re-derive the published numbers from the recordings in this repository, without re-running anything:

```bash
gunzip -k evidence/run_B_200_entities/events.csv.gz
python3 scripts/analyze_events.py evidence/run_B_200_entities
```

The run is deterministic in structure; exact message counts vary by a few per cent between runs because task cycles are not synchronised.

**On the two copies of the scripts.** `evidence/scripts/` holds the scripts exactly as executed on 2026-12-04, unchanged, so the evidence stands on its own. `scripts/` holds the same files with the broker address, the Mission Controller directory and the output directory made configurable instead of hard-coded, so that they run elsewhere. The diff between the two is four lines and touches no measurement logic.
