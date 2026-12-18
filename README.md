# IncidentIQ

AI agent that investigates simulated production incidents by correlating logs, metrics, traces and deployments
to find evidence-backed root causes.

IncidentIQ is meant to behave like an SRE working an outage, not a chatbot guessing at one: it plans an
investigation, gathers evidence with tools, forms and tests hypotheses, and writes a report that keeps
**confirmed evidence**, **probable cause** and **unverified hypotheses** apart. It never remediates on its own;
any recommended action needs human approval.

![Incident overview: the finding, the affected service's graphs, what changed first and the live investigation feed](docs/images/incident-overview.png)

| Report | Hypotheses | Tool calls |
| --- | --- | --- |
| ![Report tab](docs/images/incident-report.png) | ![Hypotheses tab](docs/images/incident-hypotheses.png) | ![Tool calls tab](docs/images/incident-tools.png) |

*Screenshots from a real investigation by Claude of a simulated outage. New to the dashboard? See the
[dashboard guide](docs/dashboard-guide.md).*

## Try it in five minutes

```powershell
python -m venv .venv; .venv\Scripts\activate          # macOS/Linux: source .venv/bin/activate
pip install -r requirements-dev.txt
cd frontend; npm install; npm run build; cd ..
python -m backend.app.api                              # open http://localhost:8000
```

That runs in **demo mode**: free, no API key, the tools run for real but the reasoning is scripted. To have
Claude investigate, copy `.env.example` to `.env` and set:

```
ANTHROPIC_API_KEY=<your key>
ANTHROPIC_MODEL=claude-haiku-5-5   # the cheap model; the default claude-opus-5-5 is more careful
MAX_COST_USD=0.50                  # stop any single investigation that would cost more
```

Restart the server and click **Report incident**. With Haiku an investigation took 2-6 minutes and cost
$0.03-0.07 (estimated from token counts) in our runs. Set a monthly limit in the Claude Console as well.

## How it works

```mermaid
flowchart LR
    subgraph Data["Simulated platform (simulator/)"]
        L[Logs] ~~~ M[Metrics] ~~~ T[Traces] ~~~ D[Deploys] ~~~ H[Past incidents]
    end
    subgraph Tools["Investigation tools (backend/app/tools)"]
        SL[search_logs] ~~~ GM[get_metrics] ~~~ GT[get_traces] ~~~ GD[get_deployments] ~~~ CS[correlate_signals]
    end
    subgraph Agent["LangGraph agent (backend/app/agents)"]
        direction TB
        P[Plan] --> C[Collect evidence] --> G[Hypotheses] --> I[Investigate]
        I -- "next round" --> G
        I --> R[Root cause] --> W[Report]
    end
    Data --> Tools
    Agent -- "tool calls" --> Tools
    Agent <-- "structured answers" --> Claude[(Claude API)]
    W --> Guard{{"Guardrails: every cited id must exist; confidence capped by evidence"}}
    Guard --> API[FastAPI + live events] --> UI[React dashboard]
    W --> Eval[Evaluation vs answer keys]
```

The model decides what to look at and what it means; the code checks that every record it cites was really
returned by a tool, downgrades conclusions the evidence doesn't support, and never runs a fix.

## Status

| Phase | Scope | Status |
| --- | --- | --- |
| 1 | Telemetry simulator and first incident scenarios | done |
| 2 | Investigation tools (`search_logs`, `get_metrics`, `get_traces`, `get_deployments`, `get_service_dependencies`, `get_incident_history`) and PostgreSQL incident store | done |
| 3 | LangGraph investigation engine (Planner → Evidence Collector → Hypothesis Generator → Investigator → Root Cause Analyzer → Report Generator) | done |
| 4 | Observability: Prometheus, OpenTelemetry Collector, Docker Compose; `correlate_signals`; four more incident types | done |
| 5 | FastAPI service with live progress (Server-Sent Events), React dashboard, demo mode without an API key | done |
| 6 | Evaluation: 30-40 scenarios, root-cause accuracy, evidence precision/recall, false conclusion rate, tool efficiency, latency, vs. a rule-based baseline | **in progress** (this PR) |

### Evaluation results

The benchmark has 36 scenarios, 6 per incident type, including misleading, missing-data and inconclusive
cases. Details and limitations are in [`evaluation/README.md`](evaluation/README.md).

**Claude Haiku vs. the rule-based baseline, on the same 15-scenario sample.** Haiku was run on 15 of the 36
(2-3 per incident type, every case type) to keep the whole run under $1. Both systems are scored on exactly
those 15.

| | Rule-based baseline | Agent, `claude-haiku-5-5` |
| --- | --- | --- |
| Root-cause accuracy (all 15) | 80% | 73% |
| Accuracy when there is a cause to find (12) | 75% | **83%** |
| Misleading cases (3) | 0% | **100%** |
| Says "not enough evidence" when it should (3) | **100%** | 33% |
| False conclusions | **20%** | 27% |
| Evidence recall (required signals cited) | 46% | **100%** |
| Evidence precision | **81%** | 77% |
| Tool calls per investigation | 4 | 32 |
| Median time per investigation | 0.02 s | 259 s |
| Estimated cost | free | $0.74 for 15 |

Reports: [agent](evaluation/results/agent-haiku-sample/report.md),
[baseline on the same sample](evaluation/results/baseline-sample/report.md),
[baseline on all 36](evaluation/results/baseline/report.md) (78% accuracy, 22% false conclusions).

What this shows, honestly:

- **Haiku sees through red herrings; the rules don't.** In the misleading cases an unrelated job logs more
  errors than the real fault. The baseline blames it every time. Haiku found the real cause in all three and
  cited all the required evidence in every case it answered.
- **Haiku overclaims when the data is thin.** In two of the three cases where the evidence was deliberately
  removed, it still named a cause (marked "probable", at 35% and 45% confidence) instead of saying it couldn't
  tell. That is the main weakness to fix next, and the stronger `claude-opus-5-5` model has not been measured.
- **Two of Haiku's four wrong answers describe the right mechanism with the wrong label.** For example, it
  explained the exhausted connection pool correctly but filed it under "configuration error". The scoring is
  strict on the category, so these count as wrong.
- **15 cases is a small sample:** one case moves the accuracy by about 7 points, and each case was run once.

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
| `downstream_latency_001` | The external payment provider `stripe-sim` slows to 1.2-6s; payment-service times out at 5s, so checkout p99 hits 5s and ~20% fail. | auth-service deployed 7 minutes before; a long analytics query spikes Postgres CPU, but only after errors began; a rate-limited partner feed. |
| `resource_exhaustion_001` | inventory-service's unbounded stock cache fills after a big catalog sync: memory climbs for 30 minutes, GC thrashes, then pods are OOMKilled in a loop. | order-service deployed 7 minutes before the first OOMKill; standby replication lag warnings; constant payment provider 429 retries. |
| `queue_backlog_001` | A poison message (gift-card order with no items) crash-loops every queue consumer; with no dead-letter queue the queue fills, then publishes are rejected and checkout fails with 503. | payment-service deployed 4 minutes before consumers fail; an auth latency blip; a Postgres checkpoint spike. |
| `network_failure_001` | Packet loss in zone us-east-1b: order-service pods there time out connecting to payment-service (~27% of checkouts fail). payment-service never sees those requests. | payment-service deployed 12 minutes before (the obvious suspect) with a deprecation warning; gateway TLS certificate reload; steady 404s for a delisted SKU. |

Each scenario has an answer key in [`evaluation/scenarios/`](evaluation/scenarios/) with the root cause,
required evidence, distractors, conclusions that would be wrong, and recommended actions. Every dataset also
gets a hidden `ground_truth.json` mapping named evidence signals to the exact log, trace, metric and deployment
ids, which the evaluation uses for evidence precision/recall. Phase 6 adds five variants of each scenario
(36 in all), described in [`evaluation/README.md`](evaluation/README.md).

## Investigation tools

Seven tools in [`backend/app/tools/`](backend/app/tools/) give the agent (Phase 3) the views an SRE uses. Each has a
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
| `correlate_signals` | telemetry + PostgreSQL | one cross-service timeline: in-window deploys, metrics leaving their baseline (and when they recovered), the first appearance of frequent WARN/ERROR log patterns, and the first failing trace per error origin |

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
metrics system. Metrics can instead be queried from **Prometheus** and traces read from what the **OpenTelemetry
Collector** exported (`METRICS_BACKEND=prometheus`, `TRACES_BACKEND=otlp`, or `--metrics-backend` /
`--traces-backend`); see [Observability stack](#observability-stack). Deployments, the service catalog (components and dependencies) and incident history live in
PostgreSQL behind a repository layer ([`backend/app/database/`](backend/app/database/)); SQLite works too and is
what the tests use by default. CI runs the tool and repository tests on both.

## Investigation engine

[`backend/app/agents/`](backend/app/agents/) is a LangGraph workflow that uses Claude (default `claude-opus-5-5`)
and the seven tools:

```
planner -> evidence_collector -> hypothesis_generator -> investigator -> root_cause_analyzer -> report_generator
                                        ^                    |   ^   |
                                        +--- all refuted ----+   +---+  still open and budget left
```

- **Planner** writes the questions and first checks. **Evidence collector** runs tools and records factual
  observations with exact record ids. **Hypothesis generator** proposes up to four testable causes, including
  the tempting wrong ones. **Investigator** tests the open hypotheses with more tool calls and gives each a
  verdict (supported, refuted, inconclusive). The loop ends when one is supported with confidence >= 0.8, after
  `MAX_INVESTIGATION_ITERATIONS` rounds, or when the `MAX_TOOL_CALLS` budget is spent.
- **Root cause analyzer** decides between `root_cause_identified`, `probable_cause` and `insufficient_evidence`.
  **Report generator** writes an `InvestigationReport` that keeps confirmed evidence, the probable cause,
  unverified hypotheses and ruled-out hypotheses apart, and cites evidence by id.
- The code, not the model, assigns evidence ids and checks every cited record id against what the tools
  actually returned. Invented ids are flagged, "supported" without verified evidence is downgraded, and a cause
  with no verified evidence becomes `insufficient_evidence`. Corrections are listed under `warnings`.
- Recommended actions are suggestions only; every one is marked as needing human approval.

Run it (needs Claude API credentials, see below):

```bash
python -m backend.app.agents investigate --scenario db_connection_exhaustion_001
python -m backend.app.agents investigate --scenario deployment_regression_001 --effort medium --max-iterations 2
```

It prints the report and saves it with the evidence, hypotheses and every tool call to
`evaluation/results/runs/`. Each run calls the Claude API and is billed to your account.

**Credentials and cost.** Copy `.env.example` to `.env` and set `ANTHROPIC_API_KEY` (or sign in with
`ant auth login`). `ANTHROPIC_MODEL` picks the model: `claude-haiku-5-5` is by far the cheapest and fine for
trying things out; the default `claude-opus-5-5` investigates more carefully. `MAX_COST_USD` stops an
investigation once its estimated cost passes the cap (`--max-cost-usd` on the command line does the same), and
each run prints its token use and estimated cost. Estimates use list prices in
[`backend/app/agents/pricing.py`](backend/app/agents/pricing.py); your invoice is the authority.
`.env` is git-ignored. The tests never call the API: they drive the graph with a scripted LLM
([`backend/app/agents/testing.py`](backend/app/agents/testing.py)) that makes real tool calls on the simulated data.

## Observability stack

[`infrastructure/`](infrastructure/) runs PostgreSQL, Prometheus and the OpenTelemetry Collector with Docker Compose:

```bash
python -m simulator export-observability                     # OpenMetrics + OTLP/JSON files for every scenario
docker compose -f infrastructure/docker-compose.yml up -d --wait
python -m backend.app.agents investigate --scenario network_failure_001 --metrics-backend prometheus --traces-backend otlp
```

- **Prometheus**: the simulator writes every metric as `incidentiq_<metric>{scenario, service, unit}` in
  OpenMetrics format; a one-shot `promtool tsdb create-blocks-from openmetrics` job backfills it (the incidents
  are in the past, so they can't be scraped). `get_metrics` then reads them with `query_range`.
- **OpenTelemetry**: traces are written as OTLP/JSON; the collector's `otlpjsonfile` receiver replays them (it also
  accepts live OTLP on 4317/4318) and its file exporter writes `infrastructure/data/otel-export/traces.jsonl`, which
  `get_traces` reads back.
- Both round-trips are lossless, and tests check the tools give identical answers on every backend. Without
  Docker nothing changes: the default `file` backends read the generated dataset, and the unit tests use them.
  CI's `integration` job starts the real stack and compares it with the file backends.

## Dashboard

A FastAPI service ([`backend/app/api/`](backend/app/api/)) runs investigations in the background and streams
their progress; a React dashboard ([`frontend/`](frontend/)) shows it. New to it? Read the [dashboard guide](docs/dashboard-guide.md).

```bash
cd frontend && npm install && npm run build && cd ..   # once, and after frontend changes (Node 22.22+)
python -m backend.app.api                              # then open http://localhost:8000
```

- **Incidents**: active and investigated incidents, plus the past postmortems on record.
- **Report incident**: pick a simulated outage and start an investigation.
- **Incident page**: the six engine steps, a live feed of every step, tool call, piece of evidence and
  hypothesis verdict, metric charts, a "what changed first" timeline, then tabs for evidence, hypotheses
  (supported / refuted / inconclusive with confidence), the final report and every tool call.
  Recommended actions are marked as needing human approval; nothing is executed.

**Demo mode.** Without `ANTHROPIC_API_KEY` the server runs in demo mode: a scripted investigator walks the
same LangGraph workflow and makes real tool calls, so the evidence cites real record ids, but its hypotheses
and conclusion come from the scenario's answer key. Every demo run is labelled as such, and demo runs must
never be used to measure the agent. With a key set (or `--mode live`) investigations call Claude.

| Endpoint | |
| --- | --- |
| `GET /api/health` | mode, model, telemetry backends |
| `GET /api/scenarios` | incidents that can be opened |
| `GET/POST /api/incidents` | list incidents / open one (and start investigating) |
| `GET /api/incidents/{id}` | one incident |
| `GET /api/incidents/{id}/metrics`, `/signals` | chart series, cross-service timeline |
| `POST /api/incidents/{id}/investigations` | re-run an investigation |
| `GET /api/investigations/{id}` | progress, plan, evidence, hypotheses, report, tool calls |
| `GET /api/investigations/{id}/events` | live progress as Server-Sent Events (`?after=<seq>` to resume) |
| `GET /api/incident-history` | past postmortems |

Interactive API docs are at `/docs`. Options: `--port`, `--mode auto|demo|live`, `--demo-delay` (seconds per
demo step), `--no-preload`. For frontend work, `npm run dev` in `frontend/` serves on :5173 and forwards
`/api` to :8000; `npm test` runs the dashboard tests.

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

## Taking it to production

This project runs on simulated data on purpose. Connecting it to a real system would mostly mean swapping the
data behind the tools; the agent, guardrails and dashboard would stay the same.

- **Incidents open themselves.** A Prometheus Alertmanager webhook (for example `error_rate > 5% for 5m`)
  would call `POST /api/incidents` with the alert's service, time and labels, so an investigation starts
  before anyone is paged, and its report is waiting for the on-call engineer.
- **Tools read real telemetry.** The tools already sit behind backends: `get_metrics` can query Prometheus
  (Phase 4), `get_traces` can read OpenTelemetry Collector exports, and `search_logs` would point at Loki or
  Elasticsearch. Deploy history would come from the CI/CD system and past incidents from the postmortem archive.
- **Humans stay in charge.** Recommended actions remain suggestions that need approval; the agent has read-only
  access.
- **What would still be needed:** authentication, access control and audit logs, redaction of secrets in logs
  before they reach the model, rate and cost limits per team, and an evaluation set built from the
  organisation's own past incidents, since synthetic scenarios are easier than real outages.

## Repository layout

```
backend/app/
  tools/              the seven investigation tools, Phase 2 and 4
  database/           SQLAlchemy tables, repository and loader CLI, Phase 2
  services/           telemetry store and Prometheus / OTLP backends, Phase 2 and 4
  agents/             LangGraph investigation engine and CLI, Phase 3
  api/                FastAPI service for the dashboard, Phase 5
frontend/             React dashboard (Vite + TypeScript), Phase 5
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
  results/            published evaluation results (baseline/, agent/)
  evaluator.py        scoring; baseline.py rule-based diagnoser; runner.py; python -m evaluation
infrastructure/       Docker Compose, Prometheus, OpenTelemetry Collector, Phase 4
tests/                pytest suite
```

## License

MIT
