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
| 1 | Telemetry simulator and first incident scenarios | done |
| 2 | Investigation tools (`search_logs`, `get_metrics`, `get_traces`, `get_deployments`, `get_service_dependencies`, `get_incident_history`) and PostgreSQL incident store | **in progress** (this PR) |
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

## Investigation tools

Six tools in [`backend/app/tools/`](backend/app/tools/) give the agent (Phase 3) the views an SRE uses. Each has a
typed Pydantic input and output, and every record it returns keeps its id (log id, trace id, metric series id,
deployment id, `source->target` dependency id) so a report can cite exact evidence.

| Tool | Reads from | Returns |
| --- | --- | --- |
| `search_logs` | telemetry | matching lines plus counts by service and level and the most frequent message patterns |
| `get_metrics` | telemetry | per-series min/max/mean, an optional before/after split, and the largest level shift |
| `get_traces` | telemetry | per-trace slowest span and error origin, plus per-operation latency and error-origin counts |
| `get_deployments` | PostgreSQL | deploys newest first, optionally with minutes before a reference time |
| `get_service_dependencies` | PostgreSQL | upstream and downstream services up to N hops, with edge ids |
| `get_incident_history` | PostgreSQL | resolved past incidents that started before the current incident window |

Two ways to call a tool:

```python
from backend.app.tools import ToolContext, build_tools, tool_specs

tools = build_tools(ToolContext(telemetry, repository))
tools["search_logs"](service="payment-service", min_level="ERROR")      # typed, for Python code
tools["get_metrics"].invoke({"service": "payment-service"})            # JSON in, {ok, data | error} out, for an LLM
tool_specs()                                                           # name, description, JSON schema for each tool
```

`invoke` never raises on a bad call: an unknown service, a bad time range or an unexpected argument comes back as
an `error` message the agent can correct. Ground truth is never loaded by the tools, and tests check that no
evidence label appears in any tool output.

**Storage.** Logs, metrics and traces stay in an in-memory telemetry store, the way they would live in a log or
metrics system. Deployments, the service catalog (components and dependencies) and incident history live in
PostgreSQL behind a repository layer ([`backend/app/database/`](backend/app/database/)); SQLite works too and is
what the tests use by default. CI runs the tool and repository tests on both.

## Quick start

```bash
python -m venv .venv && source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -r requirements-dev.txt

python -m simulator list
python -m simulator generate --all                 # -> evaluation/datasets/<scenario_id>/
python -m simulator generate --scenario deployment_regression_001 --seed 7

# Load deployments, topology and incident history into $DATABASE_URL (default: SQLite file incidentiq.db)
python -m backend.app.database load --all

python -m pytest                                   # PostgreSQL tests also run if TEST_DATABASE_URL is set
```

## Repository layout

```
backend/app/
  tools/              the six investigation tools, Phase 2
  database/           SQLAlchemy tables, repository and loader CLI, Phase 2
  services/           telemetry store, Phase 2
  agents/, api/       LangGraph engine and FastAPI, Phase 3+
frontend/             React dashboard, Phase 5
simulator/
  models.py           Pydantic models for telemetry and ground truth
  generator.py        deterministic baseline generation + scenario injection
  traces.py           span-tree plans that scenarios mutate
  services/           platform topology, metric baselines, background logs
  incidents/          one module per incident scenario
  data/               shared incident history (past postmortems)
evaluation/
  scenarios/          expected diagnoses (answer keys)
  datasets/           generated telemetry (git-ignored)
  results/            evaluation outputs, Phase 6
infrastructure/       Docker Compose, Prometheus, OpenTelemetry, Phase 4
tests/                pytest suite
```

## License

MIT
