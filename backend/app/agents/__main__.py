"""Run an investigation from the command line.

    python -m backend.app.agents investigate --scenario db_connection_exhaustion_001
    python -m backend.app.agents investigate --scenario deployment_regression_001 --max-iterations 2 --effort medium
    python -m backend.app.agents list

Needs Claude API credentials: ANTHROPIC_API_KEY in .env (or the environment), or an
`ant auth login` profile. Prints the report and saves it as JSON under
evaluation/results/runs/ (or --out).
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
from datetime import datetime, timezone
from pathlib import Path

from dotenv import load_dotenv

from backend.app.agents.config import AgentSettings
from backend.app.agents.graph import run_investigation
from backend.app.agents.llm import AnthropicLLM, LLMAPIError, LLMBudgetExceeded, LLMClient, LLMError
from backend.app.agents.report import render_markdown
from backend.app.database import IncidentRepository, init_schema, make_engine, session_factory
from backend.app.services.backends import (
    METRICS_BACKENDS,
    TRACES_BACKENDS,
    BackendError,
    metrics_backend,
    traces_backend,
)
from backend.app.services.telemetry import TelemetryStore
from simulator import SCENARIOS, generate, get_scenario
from simulator.io import load_incident_history

REPO_ROOT = Path(__file__).resolve().parents[3]
RUNS_DIR = REPO_ROOT / "evaluation" / "results" / "runs"

KEY_HELP = """\
No working Claude API credentials were found.

Either:
  1. Put your key in the .env file in the project folder:
       ANTHROPIC_API_KEY=sk-ant-...
     (copy .env.example to .env first if you have no .env yet), or
  2. Sign in with the Anthropic CLI:  ant auth login
"""


def make_llm(settings: AgentSettings) -> LLMClient:
    return AnthropicLLM(settings)


def _repository(dataset, use_database: bool) -> IncidentRepository:
    if use_database:
        engine = make_engine()  # DATABASE_URL, loaded with `python -m backend.app.database load --all`
        repo = IncidentRepository(session_factory(engine))
        repo.require_dataset(dataset.scenario_id)
        return repo
    engine = make_engine("sqlite://")
    init_schema(engine)
    repo = IncidentRepository(session_factory(engine))
    repo.load_dataset(dataset)
    repo.load_incident_history(load_incident_history())
    return repo


def main(argv: list[str] | None = None) -> int:
    load_dotenv(REPO_ROOT / ".env")
    parser = argparse.ArgumentParser(prog="backend.app.agents", description="IncidentIQ investigation engine")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("list", help="List scenarios")
    inv = sub.add_parser("investigate", help="Investigate one scenario with Claude")
    inv.add_argument("--scenario", required=True, choices=sorted(SCENARIOS))
    inv.add_argument("--seed", type=int, default=None)
    inv.add_argument("--max-cost-usd", type=float, default=None,
                     help="stop once the estimated cost passes this (default: $MAX_COST_USD, else no cap)")
    inv.add_argument("--model", default=None, help="Claude model id (default: $ANTHROPIC_MODEL or claude-opus-5-5)")
    inv.add_argument("--effort", default=None, choices=["low", "medium", "high", "xhigh", "max"])
    inv.add_argument("--max-iterations", type=int, default=None)
    inv.add_argument("--max-tool-calls", type=int, default=None)
    inv.add_argument("--out", type=Path, default=None, help="Where to save the JSON report")
    inv.add_argument("--use-database", action="store_true",
                     help="Read deployments/topology/history from $DATABASE_URL instead of a fresh in-memory copy")
    inv.add_argument("--metrics-backend", choices=METRICS_BACKENDS, default=None,
                     help="Where metrics come from (default: $METRICS_BACKEND or file)")
    inv.add_argument("--prometheus-url", default=None, help="Prometheus URL (default: $PROMETHEUS_URL)")
    inv.add_argument("--traces-backend", choices=TRACES_BACKENDS, default=None,
                     help="Where traces come from (default: $TRACES_BACKEND or file)")
    inv.add_argument("--otlp-traces-file", default=None,
                     help="OTLP/JSON file written by the OpenTelemetry Collector (default: $OTLP_TRACES_FILE)")
    inv.add_argument("-q", "--quiet", action="store_true", help="Do not print progress")
    args = parser.parse_args(argv)

    if args.command == "list":
        for sid in sorted(SCENARIOS):
            print(f"{sid:32s} {get_scenario(sid).incident_report().title}")
        return 0

    logging.basicConfig(level=logging.WARNING if args.quiet else logging.INFO, format="%(message)s",
                        stream=sys.stderr)
    for noisy in ("httpx", "httpx2", "anthropic"):
        logging.getLogger(noisy).setLevel(logging.WARNING)

    settings = AgentSettings.from_env()
    overrides = {k: v for k, v in {"model": args.model, "effort": args.effort, "max_iterations": args.max_iterations,
                                   "max_tool_calls": args.max_tool_calls,
                                   "max_cost_usd": args.max_cost_usd}.items() if v is not None}
    settings = settings.model_copy(update=overrides)

    dataset, _ground_truth = generate(get_scenario(args.scenario), seed=args.seed)
    try:
        telemetry = TelemetryStore(dataset,
                                   metrics_backend=metrics_backend(args.metrics_backend, args.prometheus_url),
                                   traces_backend=traces_backend(args.traces_backend, args.otlp_traces_file))
    except BackendError as err:
        print(f"Telemetry backend unavailable: {err}", file=sys.stderr)
        return 5
    repo = _repository(dataset, args.use_database)

    import anthropic

    try:
        llm = make_llm(settings)
        print(f"Investigating {dataset.incident.id} with {settings.model} "
              f"(up to {settings.max_iterations} rounds, {settings.max_tool_calls} tool calls)...", file=sys.stderr)
        try:
            result = run_investigation(telemetry, repo, llm, settings)
        except LLMAPIError as err:
            raise (err.__cause__ or err) from None  # report the underlying API error below
    except LLMBudgetExceeded as err:
        print(f"Stopped to stay within your spending cap: {err}", file=sys.stderr)
        return 4
    except anthropic.AuthenticationError:
        print(KEY_HELP, file=sys.stderr)
        return 2
    except anthropic.PermissionDeniedError as err:
        print(f"The API key is not allowed to use {settings.model}: {err.message}", file=sys.stderr)
        return 2
    except anthropic.NotFoundError as err:
        print(f"Model {settings.model!r} was not found: {err.message}", file=sys.stderr)
        return 2
    except anthropic.RateLimitError:
        print("Rate limited by the Claude API even after retries. Try again in a minute.", file=sys.stderr)
        return 3
    except anthropic.APIStatusError as err:
        print(f"Claude API error {err.status_code}: {err.message}", file=sys.stderr)
        return 3
    except anthropic.APIConnectionError:
        print("Could not reach the Claude API. Check your internet connection.", file=sys.stderr)
        return 3
    except anthropic.AnthropicError as err:  # e.g. no credentials configured at all
        print(f"{err}\n\n{KEY_HELP}", file=sys.stderr)
        return 2
    except TypeError as err:
        # The SDK raises TypeError("Could not resolve authentication method...") when no credentials exist.
        if "authentication" not in str(err):
            raise
        print(KEY_HELP, file=sys.stderr)
        return 2
    except LLMError as err:
        print(f"The investigation stopped: {err}", file=sys.stderr)
        return 4

    out = args.out or RUNS_DIR / f"{args.scenario}-{datetime.now(timezone.utc):%Y%m%dT%H%M%SZ}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    payload = {"scenario_id": args.scenario, "seed": dataset.seed,
               "report": result.report.model_dump(mode="json"),
               "evidence": [e.model_dump(mode="json") for e in result.state.evidence],
               "hypotheses": [h.model_dump(mode="json") for h in result.state.hypotheses],
               "tool_calls": [c.model_dump(mode="json") for c in result.tool_calls]}
    out.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    print(render_markdown(result.report))
    print(f"\nSaved to {out}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
