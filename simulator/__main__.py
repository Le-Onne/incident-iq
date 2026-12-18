"""Command line entry point.

    python -m simulator list
    python -m simulator generate --scenario db_connection_exhaustion_001 [--seed 7] [--out evaluation/datasets]
    python -m simulator generate --all
    python -m simulator export-expected [--out evaluation/scenarios]
    python -m simulator export-observability [--out infrastructure/data]
"""

from __future__ import annotations

import argparse
from pathlib import Path

from simulator.generator import generate
from simulator.incidents import ALL_SCENARIOS, SCENARIOS, get_scenario
from simulator.export import write_observability_files
from simulator.io import write_dataset, write_expected_diagnosis

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_DATASETS = REPO_ROOT / "evaluation" / "datasets"
DEFAULT_SCENARIOS = REPO_ROOT / "evaluation" / "scenarios"
DEFAULT_OBSERVABILITY = REPO_ROOT / "infrastructure" / "data"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="simulator", description="IncidentIQ telemetry simulator")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("list", help="List available scenarios")

    gen = sub.add_parser("generate", help="Generate telemetry for one or all scenarios")
    which = gen.add_mutually_exclusive_group(required=True)
    which.add_argument("--scenario", choices=sorted(ALL_SCENARIOS))
    which.add_argument("--all", action="store_true", help="All 36 scenarios (6 core + 30 evaluation variants)")
    gen.add_argument("--seed", type=int, default=None, help="Override the scenario's default seed")
    gen.add_argument("--out", type=Path, default=DEFAULT_DATASETS)

    exp = sub.add_parser("export-expected", help="Write expected-diagnosis files")
    exp.add_argument("--out", type=Path, default=DEFAULT_SCENARIOS)

    obs = sub.add_parser("export-observability",
                         help="Write OpenMetrics (Prometheus backfill) and OTLP/JSON trace files for the core scenarios")
    obs.add_argument("--out", type=Path, default=DEFAULT_OBSERVABILITY)

    args = parser.parse_args(argv)

    if args.command == "list":
        for sid, cls in sorted(ALL_SCENARIOS.items()):
            case = getattr(cls, "kind", "standard")
            print(f"{sid:32s} {cls.incident_type:32s} {case:16s} seed={cls.default_seed}")
        return 0

    if args.command == "generate":
        ids = sorted(ALL_SCENARIOS) if args.all else [args.scenario]
        for sid in ids:
            dataset, truth = generate(get_scenario(sid), seed=args.seed)
            path = write_dataset(dataset, truth, args.out)
            print(f"{sid}: {len(dataset.logs)} logs, {len(dataset.metrics)} metric series, "
                  f"{len(dataset.traces)} traces, {len(dataset.deployments)} deployments -> {path}")
        return 0

    if args.command == "export-expected":
        for sid in sorted(ALL_SCENARIOS):
            path = write_expected_diagnosis(get_scenario(sid).expected_diagnosis(), args.out)
            print(f"{sid} -> {path}")
        return 0
    if args.command == "export-observability":
        datasets = [generate(get_scenario(sid))[0] for sid in sorted(SCENARIOS)]
        for name, path in write_observability_files(datasets, args.out).items():
            print(f"{name} -> {path}")
        return 0
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
