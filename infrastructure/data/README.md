Generated files for the Docker Compose stack (git-ignored). Recreate with:

    python -m simulator export-observability

- `prometheus-import/metrics.om`: OpenMetrics backfill for Prometheus
- `otel-import/<scenario>.jsonl`: OTLP/JSON traces replayed by the OpenTelemetry Collector
- `otel-export/traces.jsonl`: what the collector wrote (read by `TRACES_BACKEND=otlp`)
