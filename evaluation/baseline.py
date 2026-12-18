"""Rule-based baseline: a fixed on-call runbook, no LLM.

It uses the same tools as the agent (so tool counts are comparable) and generic
SRE heuristics, not anything specific to the simulated scenarios:

1. ``correlate_signals``: when did the affected service first look abnormal (onset)?
2. ``search_logs`` (ERROR): the most frequent error patterns.
3. ``get_traces`` (ERROR): which service failing requests originate in.
4. ``get_deployments``: what was deployed in the 30 minutes before onset.

Then, in order:

* An error pattern matching a well-known failure signature (connection pool,
  out of memory, queue full, connect timeout, slow upstream) names the category;
  the service is where failing traces originate, else where the pattern is logged.
* Otherwise a deployment to the affected or originating service within 30
  minutes before onset is blamed ("roll back the last deploy").
* Otherwise a generic exception pattern is called an application bug.
* Otherwise: insufficient evidence.

It never verifies anything and always reports ``probable_cause`` when it names a cause.
"""

from __future__ import annotations

import re
import time
from datetime import datetime, timedelta
from typing import Any

from backend.app.database import IncidentRepository
from backend.app.services import TelemetryStore
from backend.app.tools import ToolContext, build_tools
from evaluation.models import Diagnosis

BASELINE_MODEL = "rules-v1"
DEPLOY_WINDOW = timedelta(minutes=30)

SIGNATURES: list[tuple[str, re.Pattern[str]]] = [
    ("database_connection_exhaustion",
     re.compile(r"connection pool|acquir\w* (a )?connection|too many (client )?connections|pool exhausted", re.I)),
    ("resource_exhaustion", re.compile(r"out ?of ?memory|oomkill|\boom\b|heap space|gc overhead|memory limit", re.I)),
    ("queue_backlog", re.compile(r"queue (is )?full|queuefull|consumer lag|backlog|redeliver|dead.?letter", re.I)),
    ("network_failure", re.compile(r"connect(ion)? ?timeout|connecttimeout|connection refused|no route to host|"
                                   r"network (is )?unreachable|host unreachable", re.I)),
    ("downstream_dependency_latency", re.compile(r"upstream timeout|provider ?timeout|deadline exceeded|"
                                                 r"read timeout|timed out after|took \d+ ?ms", re.I)),
]
EXCEPTION = re.compile(r"exception|error:|traceback|panic|nullpointer|typeerror|keyerror|stack trace", re.I)


def _ts(value: str | datetime) -> datetime:
    return value if isinstance(value, datetime) else datetime.fromisoformat(value.replace("Z", "+00:00"))


class RuleBasedBaseline:
    name = "baseline"
    model = BASELINE_MODEL

    def diagnose(self, scenario_id: str, telemetry: TelemetryStore, repository: IncidentRepository) -> Diagnosis:
        started = time.monotonic()
        tools = build_tools(ToolContext(telemetry, repository))
        calls = errors = 0

        def call(name: str, args: dict[str, Any]) -> dict[str, Any] | None:
            nonlocal calls, errors
            calls += 1
            result = tools[name].invoke(args)
            if not result.ok:
                errors += 1
                return None
            return result.data

        incident = telemetry.incident
        affected = incident.affected_service
        corr = call("correlate_signals", {"log_patterns_per_service": 0}) or {}
        first = corr.get("first_anomaly_by_service", {})
        onset = _ts(first[affected]) if affected in first else (
            min((_ts(t) for t in first.values()), default=incident.detected_at))
        shift_ids = {e["service"]: e["id"] for e in corr.get("events", []) if e["kind"] == "metric_shift"}

        logs = call("search_logs", {"min_level": "ERROR", "limit": 5}) or {"patterns": []}
        traces = call("get_traces", {"status": "ERROR", "limit": 5, "include_spans": False}) or {}
        origins = traces.get("error_origins") or {}
        origin_service = next(iter(origins), "").split(" ")[0] or None
        trace_ids = [t["trace_id"] for t in traces.get("traces", [])][:3]
        deploys = call("get_deployments", {"start": (onset - DEPLOY_WINDOW).isoformat(),
                                           "end": onset.isoformat(), "limit": 20}) or {"deployments": []}

        category = service = None
        items: list[list[str]] = []
        rule = ""
        for pattern in logs["patterns"][:5]:
            for name, regex in SIGNATURES:
                if regex.search(pattern["pattern"]):
                    category, rule = name, f"error signature {name!r}: {pattern['pattern'][:80]}"
                    service = origin_service or pattern["services"][0]
                    items.append([pattern["example_id"]])
                    break
            if category:
                break

        if category is None:
            suspects = [s for s in (origin_service, affected) if s]
            recent = [d for d in deploys["deployments"] if d["service"] in suspects]
            if recent:
                d = recent[0]  # newest first
                category, service = "deployment_regression", d["service"]
                rule = f"deployment {d['id']} {(onset - _ts(d['timestamp'])).total_seconds() / 60:.0f} min before onset"
                items.append([d["id"]])
            elif logs["patterns"] and EXCEPTION.search(logs["patterns"][0]["pattern"]):
                p = logs["patterns"][0]
                category, service = "application_bug", origin_service or p["services"][0]
                rule = f"exception pattern: {p['pattern'][:80]}"
                items.append([p["example_id"]])

        if category is None:
            return Diagnosis(scenario_id=scenario_id, system=self.name, model=self.model,
                             conclusion="insufficient_evidence", summary="No rule matched.",
                             tool_calls=calls, tool_errors=errors, duration_seconds=round(time.monotonic() - started, 3))

        if trace_ids:
            items.append(trace_ids)
        if service in shift_ids:
            items.append([shift_ids[service]])
        return Diagnosis(
            scenario_id=scenario_id, system=self.name, model=self.model, conclusion="probable_cause",
            category=category, service=service, confidence=0.5, summary=f"Rule: {rule}", evidence_items=items,
            tool_calls=calls, tool_errors=errors, duration_seconds=round(time.monotonic() - started, 3))
