"""Serialise datasets to disk.

Layout of ``<out>/<scenario_id>/``::

    incident.json       incident report handed to the agent
    topology.json       components and dependencies
    deployments.json    deployment history (7 days + window)
    logs.jsonl          one structured log entry per line
    metrics.json        1-minute metric series
    traces.json         sampled distributed traces
    manifest.json       scenario id, seed, window, record counts
    ground_truth.json   HIDDEN labels for evaluation: never expose to the agent
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from pydantic import BaseModel

from simulator.models import ExpectedDiagnosis, GroundTruth, IncidentDataset, PastIncident

AGENT_VISIBLE_FILES = ("incident.json", "topology.json", "deployments.json", "logs.jsonl", "metrics.json",
                       "traces.json", "manifest.json")
GROUND_TRUTH_FILE = "ground_truth.json"


def _dump(obj: Any) -> str:
    if isinstance(obj, BaseModel):
        obj = obj.model_dump(mode="json")
    elif isinstance(obj, list):
        obj = [o.model_dump(mode="json") if isinstance(o, BaseModel) else o for o in obj]
    return json.dumps(obj, indent=2, ensure_ascii=False) + "\n"


def write_dataset(dataset: IncidentDataset, ground_truth: GroundTruth, out_dir: Path) -> Path:
    target = Path(out_dir) / dataset.scenario_id
    target.mkdir(parents=True, exist_ok=True)
    (target / "incident.json").write_text(_dump(dataset.incident))
    (target / "topology.json").write_text(_dump(dataset.topology))
    (target / "deployments.json").write_text(_dump(dataset.deployments))
    (target / "metrics.json").write_text(_dump(dataset.metrics))
    (target / "traces.json").write_text(_dump(dataset.traces))
    with (target / "logs.jsonl").open("w") as fh:
        for entry in dataset.logs:
            fh.write(entry.model_dump_json() + "\n")
    manifest = {
        "scenario_id": dataset.scenario_id,
        "seed": dataset.seed,
        "window": dataset.window.model_dump(mode="json"),
        "counts": {
            "logs": len(dataset.logs),
            "metric_series": len(dataset.metrics),
            "traces": len(dataset.traces),
            "deployments": len(dataset.deployments),
        },
    }
    (target / "manifest.json").write_text(_dump(manifest))
    (target / GROUND_TRUTH_FILE).write_text(_dump(ground_truth))
    return target


def read_dataset(path: Path) -> IncidentDataset:
    """Load a dataset written by :func:`write_dataset`.

    Reads only the agent-visible files: ``ground_truth.json`` is never opened.
    """
    path = Path(path)
    manifest = json.loads((path / "manifest.json").read_text(encoding="utf-8"))
    with (path / "logs.jsonl").open(encoding="utf-8") as fh:
        logs = [json.loads(line) for line in fh if line.strip()]
    return IncidentDataset.model_validate({
        "scenario_id": manifest["scenario_id"],
        "seed": manifest["seed"],
        "window": manifest["window"],
        "incident": json.loads((path / "incident.json").read_text(encoding="utf-8")),
        "topology": json.loads((path / "topology.json").read_text(encoding="utf-8")),
        "deployments": json.loads((path / "deployments.json").read_text(encoding="utf-8")),
        "logs": logs,
        "metrics": json.loads((path / "metrics.json").read_text(encoding="utf-8")),
        "traces": json.loads((path / "traces.json").read_text(encoding="utf-8")),
    })


INCIDENT_HISTORY_FILE = Path(__file__).resolve().parent / "data" / "incident_history.json"


def load_incident_history(path: Path = INCIDENT_HISTORY_FILE) -> list[PastIncident]:
    """Resolved past incidents shared by every scenario (agent-visible)."""
    return [PastIncident.model_validate(item) for item in json.loads(Path(path).read_text(encoding="utf-8"))]


def expected_diagnosis_json(diagnosis: ExpectedDiagnosis) -> str:
    return _dump(diagnosis)


def write_expected_diagnosis(diagnosis: ExpectedDiagnosis, scenarios_dir: Path) -> Path:
    path = Path(scenarios_dir) / f"{diagnosis.scenario_id}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(expected_diagnosis_json(diagnosis))
    return path


def load_expected_diagnosis(path: Path) -> ExpectedDiagnosis:
    return ExpectedDiagnosis.model_validate_json(Path(path).read_text())
