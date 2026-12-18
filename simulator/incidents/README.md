# Incident scenarios

| Scenario | Type | Root cause | Distractors |
| --- | --- | --- | --- |
| `db_connection_exhaustion_001` | database_connection_exhaustion | settlement batch job exhausts payment-service `payments-pool` | order-service deploy 9 min before, auth cache warnings, gateway connection resets |
| `deployment_regression_001` | deployment_regression | inventory-service v2.4.0 crashes reserving bundle SKUs | postgres autovacuum just before, payment-service deploy, queue rebalance |

## Adding a scenario

1. Subclass `Scenario` in a new module here and set `scenario_id`, `incident_type`, `default_seed`, `start`,
   `onset_minute`.
2. Declare labelled evidence in `signals()`. Use `metric_id()` / `deployment_id()` for static record ids; log and
   trace ids are attached automatically when a `PlannedLog` or `adjust_trace` returns a `signal_key`.
3. Inject the failure via `metric_value`, `adjust_trace`, `extra_logs` and `deployments`. Always add at least two
   distractors.
4. Write `incident_report()` and `expected_diagnosis()`.
5. Register it in `simulator/incidents/__init__.py`, run `python -m simulator export-expected`, and add
   scenario-specific checks to `tests/simulator/test_scenarios.py`.
