# IncidentIQ

AI agent that investigates simulated production incidents by correlating logs, metrics, traces and deployments
to find evidence-backed root causes.

IncidentIQ is meant to behave like an SRE working an outage, not a chatbot guessing at one: it plans an
investigation, gathers evidence with tools, forms and tests hypotheses, and writes a report that keeps
**confirmed evidence**, **probable cause** and **unverified hypotheses** apart. It never remediates on its own;
any recommended action needs human approval.

## Status

| Phase | Scope | Status |
| --- | --- | --- |
| 1 | Telemetry simulator and first incident scenarios | **in progress** (this PR) |
| 2 | Investigation tools (`search_logs`, `get_metrics`, `get_traces`, `get_deployments`, `get_service_dependencies`, `get_incident_history`) | planned |
| 3 | LangGraph investigation engine (Planner → Evidence Collector → Hypothesis Generator → Investigator → Root Cause Analyzer → Report Generator) | planned |
| 4 | Observability: Prometheus, OpenTelemetry, Docker Compose | planned |
| 5 | React dashboard | planned |
| 6 | Evaluation: 30-40 scenarios, root-cause accuracy, evidence precision/recall, false conclusion rate, tool efficiency, latency, vs. a rule-based baseline | planned |

No evaluation results are reported yet. Numbers will only appear here once they come from real runs.

## Simulated platform

A small e-commerce system with seven components:

```
api-gateway ──► auth-service
     │
     ├──► order-service ──► inventory-service ──► postgres-primary
     │         ├──────────► payment-service ────► postgres-primary
     │         ├──────────► postgres-primary
     │         └──────────► order-queue
     └──► inventory-service
```

For each scenario the simulator produces a 90-minute window of:

- **Logs**: structured JSON lines with service, level, version and (where sampled) trace id
- **Metrics**: 1-minute series (request rate, error rate, p50/p99 latency, CPU, memory, DB pool usage and wait,
  Postgres connections/CPU/query latency, queue depth and lag)
- **Traces**: sampled checkout and product-browse requests as span trees
- **Deployments**: a week of routine history plus any in-window deploys
- **Topology**: components and dependencies
- **Incident report**: what the on-call engineer is paged with

Generation is fully deterministic: the same scenario and seed always produce identical output.

## Scenarios

| Scenario | What actually happened | What's there to mislead you |
| --- | --- | --- |
| `db_connection_exhaustion_001` | A settlement batch job holds 16 of 20 connections in payment-service's pool, so checkout requests time out waiting for a connection (~38% HTTP 500). | order-service deployed 9 minutes earlier; constant auth cache warnings; a few gateway connection resets 15 minutes before. |
| `deployment_regression_001` | inventory-service v2.4.0 throws `TypeError` reserving bundle SKUs; order-service surfaces ~33% checkout failures. | Postgres autovacuum spikes DB CPU just before the deploy; payment-service deployed 20 minutes earlier; queue rebalance spike. |

Each scenario has an answer key in [`evaluation/scenarios/`](evaluation/scenarios/) with the root cause,
required evidence, distractors, conclusions that would be wrong, and recommended actions. Every dataset also
gets a hidden `ground_truth.json` mapping named evidence signals to the exact log, trace, metric and deployment
ids, which Phase 6 will use for evidence precision/recall.

## Quick start

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements-dev.txt

python -m simulator list
python -m simulator generate --all                 # -> evaluation/datasets/<scenario_id>/
python -m simulator generate --scenario deployment_regression_001 --seed 7
python -m pytest
```

## Repository layout

```
backend/app/          FastAPI + LangGraph backend (api, agents, tools, services, database), Phase 2+
frontend/             React dashboard, Phase 5
simulator/
  models.py           Pydantic models for telemetry and ground truth
  generator.py        deterministic baseline generation + scenario injection
  traces.py           span-tree plans that scenarios mutate
  services/           platform topology, metric baselines, background logs
  incidents/          one module per incident scenario
evaluation/
  scenarios/          expected diagnoses (answer keys)
  datasets/           generated telemetry (git-ignored)
  results/            evaluation outputs, Phase 6
infrastructure/       Docker Compose, Prometheus, OpenTelemetry, Phase 4
tests/                pytest suite
```

## License

MIT
