# Evidence

Raw artefacts from the two reported runs, 2026-12-04.

`events.csv` is the primary evidence: every MQTT message that crossed the broker during the run,
recorded by an independent client subscribed to `#`. Every published metric is derived from this
file alone, by `scripts/analyze_events.py`. The counts in `results_simulator_side.json` are an
independent cross-check produced inside the vehicle simulator; the two agree.

`events.csv` and `mission_controller.log` are stored gzipped. Decompress in place with:

    gunzip -k run_B_200_entities/events.csv.gz

`scripts/` holds the three scripts exactly as executed, unchanged. The copies at the repository
root under `scripts/` are the same files with paths made configurable so they run elsewhere.

| Run | Robots | Operators | Entities | Window |
|---|---:|---:|---:|---:|
| `run_A_100_entities` | 80 | 20 | 100 | 120 s |
| `run_B_200_entities` | 150 | 50 | 200 | 120 s |
