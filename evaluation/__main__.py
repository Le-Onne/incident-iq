"""Evaluation command line.

    python -m evaluation list
    python -m evaluation run --system baseline
    python -m evaluation run --system agent --limit 3            # try a few first: each run is billed
    python -m evaluation run --system agent --budget-usd 40      # all 36, stop once the estimate passes $40
    python -m evaluation run --system agent --case-type inconclusive misleading
    python -m evaluation compare

Full runs (no --scenarios/--case-type/--limit) update evaluation/results/<system>/.
Partial runs go to evaluation/results/runs/ (git-ignored).
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from dotenv import load_dotenv

from evaluation.runner import (
    RESULTS_DIR,
    REPO_ROOT,
    AgentSystem,
    BaselineSystem,
    EvaluationError,
    combine,
    default_out_dir,
    run,
    select,
)
from simulator import ALL_SCENARIOS, get_scenario


def _compare(results_dir: Path) -> str:
    rows = []
    for system in ("baseline", "agent"):
        path = results_dir / system / "summary.json"
        rows.append((system, json.loads(path.read_text()) if path.exists() else None))

    def cell(summary, key, pct=True):
        if summary is None:
            return "pending"
        v = summary.get(key)
        if v is None:
            return "n/a"
        return f"{v * 100:.0f}%" if pct else str(v)

    metrics = [("Root-cause accuracy", "root_cause_accuracy", True),
               ("Accuracy, answerable cases", "accuracy_answerable", True),
               ("Correct abstention, inconclusive cases", "correct_abstention_rate", True),
               ("False conclusion rate", "false_conclusion_rate", True),
               ("Evidence precision", "mean_evidence_precision", True),
               ("Evidence recall", "mean_evidence_recall", True),
               ("Tool calls per investigation", "mean_tool_calls", False),
               ("Tool calls per correct answer", "tool_calls_per_correct", False),
               ("Median latency (s)", "latency_median_s", False),
               ("Estimated cost (USD)", "total_cost_usd", False)]
    head = "| Metric | " + " | ".join(f"{s} ({r['model']})" if r else s for s, r in rows) + " |"
    out = [head, "|" + " --- |" * (len(rows) + 1)]
    for label, key, pct in metrics:
        out.append(f"| {label} | " + " | ".join(cell(r, key, pct) for _, r in rows) + " |")
    return "\n".join(out)


def main(argv: list[str] | None = None) -> int:
    load_dotenv(REPO_ROOT / ".env")
    parser = argparse.ArgumentParser(prog="evaluation", description="IncidentIQ evaluation")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("list", help="List the evaluation scenarios")

    r = sub.add_parser("run", help="Run a system over the scenarios and score it")
    r.add_argument("--system", choices=["baseline", "agent"], required=True)
    r.add_argument("--scenarios", nargs="+", choices=sorted(ALL_SCENARIOS), metavar="ID")
    r.add_argument("--case-type", nargs="+", choices=["standard", "straightforward", "multi_factor", "misleading",
                                                      "missing_data", "inconclusive"])
    r.add_argument("--limit", type=int, help="Only the first N selected scenarios")
    r.add_argument("--budget-usd", type=float, default=None,
                   help="Agent only: stop starting new scenarios once the estimated spend reaches this")
    r.add_argument("--out", type=Path, help="Output folder (default: see above)")

    m = sub.add_parser("combine", help="Merge partial runs of one system into a single scored result")
    m.add_argument("runs", nargs="+", type=Path, help="run folders (each has cases.jsonl)")
    m.add_argument("--out", type=Path, required=True)
    m.add_argument("--note", default=None, help="shown at the top of the report, e.g. why it is a subset")
    c = sub.add_parser("compare", help="Print the latest baseline and agent results side by side")
    c.add_argument("--results", type=Path, default=RESULTS_DIR)
    args = parser.parse_args(argv)

    if args.command == "list":
        for sid in sorted(ALL_SCENARIOS):
            e = get_scenario(sid).expected_diagnosis()
            print(f"{sid:32s} {e.case_type:16s} {e.difficulty:7s} expected: "
                  f"{'insufficient evidence' if e.expected_conclusion != 'root_cause_identified' else e.root_cause.category + ' @ ' + e.root_cause.service}")
        return 0
    if args.command == "combine":
        try:
            result = combine(args.runs, args.out, args.note)
        except EvaluationError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 2
        print(f"{len(result.scores)} scenarios -> {result.out_dir}")
        return 0
    if args.command == "compare":
        print(_compare(args.results))
        return 0

    try:
        ids = select(args.scenarios, args.case_type, args.limit)
        partial = bool(args.scenarios or args.case_type or args.limit)
        out = args.out or default_out_dir(args.system, partial)
        if args.system == "agent":
            if not (os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_AUTH_TOKEN")):
                print("The agent needs a Claude API key: add ANTHROPIC_API_KEY=... to .env (never commit it).",
                      file=sys.stderr)
                return 2
            system = AgentSystem()
            print(f"Agent model {system.model}: {len(ids)} scenarios. Each investigation is billed to your API key.")
        else:
            system = BaselineSystem()
        result = run(system, ids, out, budget_usd=args.budget_usd if args.system == "agent" else None)
    except EvaluationError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    s = result.summary
    print(f"\naccuracy {s.root_cause_accuracy:.0%}, false conclusions {s.false_conclusion_rate:.0%}, "
          f"recall {(s.mean_evidence_recall or 0):.0%}"
          + (f", estimated cost ${s.total_cost_usd:.2f}" if s.total_cost_usd is not None else "")
          + f"\nresults -> {result.out_dir}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
