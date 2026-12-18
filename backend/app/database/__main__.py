"""Load simulated data into the database.

    python -m backend.app.database load --all
    python -m backend.app.database load --scenario db_connection_exhaustion_001 [--seed 7]
    python -m backend.app.database load --from-dir evaluation/datasets/deployment_regression_001
    python -m backend.app.database list

Uses ``DATABASE_URL`` (or ``--url``). Tables are created if missing and each
dataset load replaces the previous load of the same scenario.
"""

from __future__ import annotations

import argparse
from pathlib import Path

from backend.app.database import IncidentRepository, init_schema, make_engine, session_factory
from backend.app.database.engine import database_url, normalise_url
from simulator import SCENARIOS, generate, get_scenario
from simulator.io import load_incident_history, read_dataset


def _redact(url: str) -> str:
    if "@" in url and "://" in url:
        scheme, rest = url.split("://", 1)
        return f"{scheme}://***@{rest.split('@', 1)[1]}"
    return url


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="backend.app.database")
    parser.add_argument("--url", default=None, help="Database URL (default: $DATABASE_URL)")
    sub = parser.add_subparsers(dest="command", required=True)

    load = sub.add_parser("load", help="Load datasets and incident history")
    which = load.add_mutually_exclusive_group(required=True)
    which.add_argument("--scenario", choices=sorted(SCENARIOS))
    which.add_argument("--all", action="store_true")
    which.add_argument("--from-dir", type=Path, help="A dataset directory written by `python -m simulator generate`")
    load.add_argument("--seed", type=int, default=None)

    sub.add_parser("list", help="List loaded datasets")
    args = parser.parse_args(argv)

    url = normalise_url(args.url or database_url())
    engine = make_engine(url)
    init_schema(engine)
    repo = IncidentRepository(session_factory(engine))
    print(f"database: {_redact(url)}")

    if args.command == "load":
        if args.from_dir:
            datasets = [read_dataset(args.from_dir)]
        else:
            ids = sorted(SCENARIOS) if args.all else [args.scenario]
            datasets = [generate(get_scenario(sid), seed=args.seed)[0] for sid in ids]
        for ds in datasets:
            repo.load_dataset(ds)
            print(f"loaded {ds.scenario_id}: {len(ds.deployments)} deployments, "
                  f"{len(ds.topology.components)} components, {len(ds.topology.dependencies)} dependencies")
        history = load_incident_history()
        repo.load_incident_history(history)
        print(f"loaded incident history: {len(history)} incidents")
        return 0

    for ds_id in repo.dataset_ids():
        print(ds_id)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
