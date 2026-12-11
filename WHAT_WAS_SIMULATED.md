# KPI-15 — What exactly was simulated

One page, for the reviewers. The full protocol is `TEST_PROTOCOL_KPI15.md`; the raw logs are in `evidence/`.

## The claim

One Mission Controller instance handled **200 entities — 150 robots and 50 human operators — collaborating at the same time**, over a real MQTT broker. KPI-15 requires 100. A separate run at exactly 100 entities (80 robots, 20 operators) is also provided.

## Real, in the run that produced the numbers

- **The Mission Controller.** Started as a separate operating-system process from the delivered source (`python3 main.py`). No source file modified for the test; no test code imported into it. Its real MQTT client, validator, mission worker threads, per-vehicle task queues, barrier engine and status publishing all ran normally.
- **The message broker.** `amqtt 0.12.2`, a real MQTT 3.1.1 broker on TCP `127.0.0.1:1883`.
- **The transport.** Real MQTT over TCP, QoS 1. Real connections, real serialisation, real broker fan-out. Nothing passed in memory between components.
- **The message formats.** Production mission request, task request, task status, instruction status, mission status, PTZ control and operator command payloads.

## Simulated

**The robots.** Each vehicle is its own MQTT client with its own topic namespace. It subscribes to its task topic, replies `Executing`, waits a fixed **1.5 s** service time, then replies `Completed`. It honours task cancellation and treats a repeated task identifier as a re-send rather than a new task. It publishes position telemetry at 1 Hz.

What the robot model does **not** include: any motion, kinematics or physics; navigation; perception or camera; battery; localisation error; variable timing; and **no failures** — the simulated vehicles never report `Failed`, never fall silent and never disconnect. Position telemetry is a constant value.

**The human operators.** Each operator is its own MQTT client publishing real operator commands (`approve`, `pause`, `resume`). It does not model human reaction time, decision latency or a user interface; it is a message source.

**The C2.** One client publishing the mission requests, all in one burst.

## Not exercised

The ScanArea reinforcement-learning planner was not loaded, because its model files are absent from the test host; the controller continues without it, and no mission in this test uses ScanArea. The broker is on loopback, so field radio latency, packet loss and bandwidth limits are not represented.

## Why the evidence is independent

A separate MQTT client subscribed to `#` recorded **every message that crossed the broker** to `events.csv`, with timestamps. All headline metrics are derived from that file by `analyze_events.py` — not from counters inside the Mission Controller, and not from the vehicle simulator. The simulator's own counts are supplied separately as a cross-check, and they agree.

## What the result establishes, and what it does not

**Establishes.** One Mission Controller, over a real broker, admits, validates, dispatches and tracks missions for 200 independently addressed entities at once; maintains per-vehicle task isolation throughout (zero overlapping tasks on any vehicle, verified from the message log); and correctly couples human decisions to robot execution — 50 assessments held at operator-approval barriers, none advancing until its own named operator approved, all 50 advancing afterwards.

**Does not establish.** Behaviour under vehicle failures, disconnections or late replies (covered separately by the 19-check functional suite, not by this test); behaviour over a field radio network; or human-factors performance.

## Note on an earlier figure

An earlier internal measurement quoted *274 task requests per second at 100 entities*. That run replaced the MQTT layer with an in-process stub and used a 0.2 s vehicle service time, so it measured orchestration cycle speed only. **It is superseded by this protocol and the two sets of numbers are not comparable.** With a real broker and a realistic 1.5 s service time the task rate is bounded by the simulated vehicles — *n* busy vehicles cannot exceed *n*/1.5 requests per second regardless of controller speed — and the observed rates sit just under that bound.

Controller headroom is therefore reported as resource consumption rather than throughput: at 200 entities the Mission Controller used **13.6 % of one CPU core** and 51 MB of memory, scaling linearly from 7.1 % at 100 entities.
