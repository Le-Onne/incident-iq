# Evaluation

- `scenarios/`: one expected-diagnosis (answer key) per scenario. Generated from the scenario definitions in
  `simulator/incidents/` with `python -m simulator export-expected`; a test fails if they drift.
- `datasets/`: generated telemetry (git-ignored).
- `results/`: evaluation run outputs (Phase 6).

Evidence is labelled as named *signals* (e.g. `pool_timeout_logs`) in each dataset's `ground_truth.json`, each
mapped to the concrete log / trace / metric / deployment ids that carry it. Evidence precision and recall in
Phase 6 are computed at signal level: an investigation "cites" a signal when it references any of its records.
