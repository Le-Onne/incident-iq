# Infrastructure (Phase 4)

A local observability stack for IncidentIQ, run with Docker Compose:

| Service | Port | What it does |
| --- | --- | --- |
| `postgres` | 5432 | Incident store (`DATABASE_URL`), plus an `incidentiq_test` database for the test suite |
| `prometheus-backfill` | | One-shot job: `promtool tsdb create-blocks-from openmetrics` loads the simulated metrics |
| `prometheus` | 9090 | Serves the backfilled `incidentiq_*` series; `get_metrics` queries it with `METRICS_BACKEND=prometheus` |
| `otel-collector` | 4317, 4318, 13133 | OpenTelemetry Collector: replays the simulated OTLP traces (and accepts live OTLP) into `data/otel-export/traces.jsonl`, which `get_traces` reads with `TRACES_BACKEND=otlp` |

```powershell
python -m simulator export-observability
docker compose -f infrastructure/docker-compose.yml up -d --wait
```

Then, for example:

```powershell
python -m backend.app.agents investigate --scenario network_failure_001 --metrics-backend prometheus --traces-backend otlp
```

Why backfill instead of scraping: the simulated incidents happened in the past, and Prometheus only scrapes
"now". `promtool` writes the historical samples straight into TSDB blocks, and a 100-year retention keeps them.
In Prometheus, try `incidentiq_error_rate{scenario="db_connection_exhaustion_001"}` over 2026-03-10 13:00-14:30 UTC.

After regenerating data (`export-observability`), reset the stack so it is loaded again:

```powershell
docker compose -f infrastructure/docker-compose.yml down -v
```

Without Docker everything still works: the default `file` backends read metrics and traces from the generated
dataset, and that is what the unit tests use. `pytest -m integration` compares the Prometheus and OTLP backends
with the file backends when the stack is running (CI does this in the `integration` job).
