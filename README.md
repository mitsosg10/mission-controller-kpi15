# KPI-15 verification — Mission Controller, UGV segment

Test harness, procedure and raw evidence behind the KPI-15 claim: **200 entities — 150 robots and 50 human operators — collaborating simultaneously on one Mission Controller, over a real MQTT broker.**

> **KPI-15.** Develop a module enabling synergistic collaboration of human and robot systems in hazardous environments. Number of entities (robots and humans) simultaneously collaborating ≥ 100.

Everything needed to re-run the test and re-derive every published number is in this repository. The metrics are not read from counters inside the Mission Controller — they are derived from a recording of the MQTT traffic that crossed the broker, made by an independent client.

## Result

Two runs, same host, 120-second measurement window each.

| Measure | Run A — threshold | Run B — headroom |
|---|---:|---:|
| Robots / human operators | 80 / 20 | 150 / 50 |
| **Entities observed on the bus** | **100** | **200** |
| Robots that executed at least one task | 80 / 80 | 150 / 150 |
| **Peak vehicles with a task in flight at one instant** | **80** | **149** |
| Overlapping tasks on any one vehicle | 0 | 0 |
| Task requests dispatched | 4,700 | 9,676 |
| Sustained task rate | 33.9 /s | 58.2 /s |
| MQTT messages recorded | 39,256 | 81,102 |
| Human approvals issued concurrently | 26 in 0.075 s | 50 in 0.155 s |
| Gated assessments released by those approvals | 26 / 26 | 50 / 50 |
| Missions failed for internal reasons | 0 | 0 |
| Controller threads | 112 | 204 |
| Controller resident memory | 45.8 MB | 51.5 MB |
| **Controller CPU over the window** | **8.6 CPU-s / 7.1% of one core** | **16.3 CPU-s / 13.6% of one core** |

![Vehicles holding an open task, per second](docs/concurrency.png)

Each run shows two peaks. The first, at t ≈ 10 s, is the whole fleet being admitted at once. The second, at t ≈ 22 s, is the operators' approvals releasing the gated assessments, which puts every vehicle back to work within the same second. Between and after them the runs settle to the patrol load, because the assessments complete and their vehicles go idle while the patrols continue indefinitely.

Throughput here is **vehicle-bound, not controller-bound**: with a 1.5 s vehicle service time, *n* busy vehicles cannot generate more than *n* / 1.5 task requests per second. Headroom therefore shows in CPU rather than in throughput — doubling the entity count doubled CPU consumption from 7.1% to 13.6% of a single core, which is linear.

## What was real, what was simulated

![Test architecture](docs/architecture.png)

**Real — not stubbed or mocked**

- **The Mission Controller.** Started as a separate OS process (`python3 main.py`) from the delivered source. No source file was modified for the test and no test code was imported into it. Its own MQTT client, mission validator, worker threads, per-vehicle task queues, barrier engine, instruction dispatcher and status publishing all ran normally.
- **The broker.** [amqtt](https://github.com/Yakifo/amqtt) 0.12.2, a real MQTT 3.1.1 broker on TCP `127.0.0.1:1883`.
- **The transport.** Real MQTT over TCP, QoS 1 for mission, task and operator traffic. Nothing was passed between components in memory.
- **The message formats.** Production mission request, task request, task status, instruction status, mission status, PTZ control and operator command payloads.

**Simulated**

- **The robots.** One MQTT client per vehicle with its own topic namespace. Subscribes to its task topic, replies `Executing`, waits a fixed 1.5 s service time, replies `Completed`. Honours task cancellation and treats a repeated task identifier as a re-send. Publishes position telemetry at 1 Hz.
- **The human operators.** One MQTT client per operator, publishing real operator commands (`approve`, `pause`, `resume`).
- **The C2.** One client publishing the mission requests, all in one burst.

The robot model contains no motion, kinematics, navigation, perception, battery or localisation error, and no failures — the simulated vehicles never report `Failed`, never fall silent and never disconnect. The operator model has no reaction time or user interface; it is a message source. See [`WHAT_WAS_SIMULATED.md`](WHAT_WAS_SIMULATED.md) for the component-by-component breakdown and [`PROTOCOL.md`](PROTOCOL.md) for definitions, acceptance criteria and threats to validity.

## Reproducing

```bash
pip install -r requirements.txt

# terminal 1 — broker on 127.0.0.1:1883, anonymous
amqtt -c scripts/broker.yaml

# terminal 2 — the two runs (the Mission Controller is started by the harness)
python3 scripts/run_kpi15.py --robots 80  --operators 20 --duration 120 --service-time 1.5
python3 scripts/run_kpi15.py --robots 150 --operators 50 --duration 120 --service-time 1.5

# re-derive every published number from the recorded traffic alone
python3 scripts/analyze_events.py logs/run_<timestamp>
```

`run_kpi15.py` expects the Mission Controller source on the same host and starts it as a child process; point it at the source with `--mc-path` if it is not in the default location. The run is deterministic in structure — exact message counts vary by a few per cent between runs because task cycles are not synchronised.

To re-derive the published numbers from the recordings in this repository without re-running anything:

```bash
gunzip -k evidence/run_B_200_entities/events.csv.gz
python3 scripts/analyze_events.py evidence/run_B_200_entities
```

## Repository layout

| Path | Content |
|---|---|
| `scripts/run_kpi15.py` | The whole test: broker recorder, simulated fleet, simulated operators, C2, procedure and measurement. |
| `scripts/analyze_events.py` | Derives every metric from `events.csv` alone. |
| `scripts/broker.yaml` | amqtt broker configuration. |
| `evidence/run_A_100_entities/` | Complete evidence for the 100-entity run. |
| `evidence/run_B_200_entities/` | Complete evidence for the 200-entity run. |
| `evidence/broker.log` | Broker-side connection log. |
| `PROTOCOL.md` | Definitions, acceptance criteria, procedure, results and threats to validity. |
| `WHAT_WAS_SIMULATED.md` | Component-by-component account of what was real and what was modelled. |

Each run directory contains:

| File | Content |
|---|---|
| `events.csv.gz` | **Primary evidence.** Every MQTT message that crossed the broker, recorded by an independent client subscribed to `#`. Columns: wall-clock epoch, seconds since start, topic, classified kind, entity, detail, payload bytes. |
| `results_broker_side.json` | All KPI metrics, derived from `events.csv` alone. |
| `results_simulator_side.json` | The same quantities counted independently inside the vehicle simulator, as a cross-check. |
| `concurrency_from_events.csv` | Vehicles with a task in flight, per second, re-derived from the message log. The series plotted above. |
| `concurrency.csv` | The same curve sampled live during the run. |
| `mission_controller.log.gz` | Full standard output of the Mission Controller process. |
| `run.log` | Timestamped trace of the procedure. |
| `environment.json` | Host, OS, CPU count, memory, library versions and all run parameters. |

## Notes for reviewers

- **A harness defect was found and fixed before the reported runs.** In an early attempt the missions were published before some vehicles' subscriptions had been acknowledged, so those vehicles never saw their first task and appeared stalled. That was a defect of the test harness, not of the Mission Controller; the procedure now waits for every SUBACK before publishing.
- **Fifty task identifiers appear twice in Run B's `task_request` rows.** These are not duplicate tasks. On operator pause the controller cancels the in-flight task with an empty payload, and on resume it re-sends the same `task_id`. An earlier version of the vehicle model counted the re-send as a second concurrent task and reported three false isolation breaches; the model and the analyser were corrected to honour cancellation and re-sends. Both reported runs show zero overlaps.
- **An earlier internal figure of 274 task requests per second is superseded.** That run replaced the MQTT layer with an in-process stub and used a 0.2 s service time, so it measured orchestration cycle speed only. The two sets of numbers are not comparable.
- **The ScanArea reinforcement-learning planner was not loaded**, because its model files are absent from the test host. No mission in this test uses ScanArea and the KPI claim does not depend on it.
- **The host is small** — 2 CPU cores, 7.8 GiB RAM — which bounds achievable throughput. It does not affect the entity count, which is what the KPI asks for.
- **The broker is on loopback**, so the latency, packet loss and bandwidth limits of a field radio network are not represented.

## Environment

Linux 6.18.44, Python 3.13.18, paho-mqtt 2.1.0, amqtt 0.12.2, 2 CPU cores, 7.8 GiB RAM. Runs executed 2026-12-04.
