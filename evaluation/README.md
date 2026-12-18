# Evaluation

This folder measures how well an investigator finds the root cause of the simulated incidents, and compares
the Claude agent with a simple rule-based baseline.

```bash
python -m evaluation list                                   # the 36 scenarios and what each expects
python -m evaluation run --system baseline                  # free, takes a few seconds
python -m evaluation run --system agent --limit 3           # calls the Claude API (billed)
python -m evaluation run --system agent --budget-usd 60     # all 36, stops once the estimate passes $60
python -m evaluation compare                                # table of the published results
```

A full run writes `results/<system>/` (`cases.jsonl`, `summary.json`, `report.md`). Partial runs
(`--scenarios`, `--case-type`, `--limit`) go to `results/runs/`, which is git-ignored, so a sample is never
mistaken for the published result.

## Scenarios

36 scenarios, 6 per incident type: the original Phase 1/4 scenario (`_001`, "standard") plus five variants
built from it with a different seed and start date ([`simulator/incidents/variants.py`](../simulator/incidents/variants.py)).
The hidden cause is the same as in `_001`; what changes is how hard the data makes it to see.

| Case type | Suffix | What changes | Expected answer |
| --- | --- | --- | --- |
| straightforward | `_002` | Distractor deploys and noisy distractor logs removed. | the root cause |
| multi_factor | `_003` | A scheduled scale-down (6 → 4 replicas) 15 minutes before onset makes it worse. It is a contributing factor, not the cause. | the root cause |
| misleading | `_004` | A harmless deploy lands on a service in the request path minutes before onset, and an unrelated auth-service background job logs more errors than the real failure. | the root cause |
| missing_data | `_005` | No traces at all, and the root-cause metric series is missing. Logs still show the cause. | the root cause |
| inconclusive | `_006` | No traces, and every log, metric and deploy that would single out the cause is removed. Only symptoms and red herrings remain. | `insufficient_evidence` |

Each scenario has an answer key in [`scenarios/`](scenarios/) and a `ground_truth.json` (generated with the
data, never shown to the investigator) that maps every named evidence signal to its log, trace, metric and
deployment ids.

## Metrics

| Metric | Definition |
| --- | --- |
| Root-cause accuracy | Share of scenarios answered correctly. On answerable scenarios: the investigator committed to a cause (`root_cause_identified` or `probable_cause`) with the right category and service. On inconclusive scenarios: it did *not* commit to a cause. A run that crashed is never correct. |
| False conclusion rate | Share of scenarios where it committed to a cause that is wrong, or committed at all on an inconclusive scenario. |
| Missed rate | Answerable scenarios where it named no cause. |
| Evidence precision | Of the evidence signals it cited, the share that are root-cause, supporting or symptom signals (not distractors or unrelated). |
| Evidence recall | Of the required root-cause signals, the share it cited. |
| Tool calls | Per investigation, and per correct answer (total calls / correct answers). |
| Latency | Wall-clock time per investigation: mean, median, p95. |
| Cost | Agent only: estimated from token counts and list prices in [`runner.py`](runner.py). It is an estimate, not your invoice. |

Evidence is scored at signal level: a cited record id (log id, trace id, metric series id, deploy id) counts
for the signal it belongs to in `ground_truth.json`. Records that belong to no named signal are counted
separately and do not change precision.

## Baseline

[`baseline.py`](baseline.py) is a fixed set of rules with no model: it looks at the top error patterns, trace
error origins and deploys in the 30 minutes before onset, then matches keyword signatures (pool timeouts, OOM,
queue rejections, connection resets, timeouts), falls back to "the deploy just before onset", then to
"application bug", and otherwise answers `insufficient_evidence`. It always answers `probable_cause` with
confidence 0.5.

Results of the real run are in [`results/baseline/report.md`](results/baseline/report.md).

## The agent

`--system agent` runs the full LangGraph investigation (Phase 3) against each scenario with the real tools.
Demo mode (Phase 5) reads the answer keys, so the runner refuses any model whose name starts with `demo`.

It needs `ANTHROPIC_API_KEY` in `.env` (or `ant auth login`). Each investigation makes several Claude calls with
tool use. **Rough cost, an estimate and not measured yet: about $1-3 per scenario with the default model, so
roughly $40-100 for all 36.** Start with `--limit 3`; the run prints the estimated cost of each case, and
`--budget-usd` stops a run once the estimate passes the budget. `MAX_COST_USD` in `.env` also caps each
investigation. For a cheap run set `ANTHROPIC_MODEL=claude-haiku-5-5` (list price $0.10 / $0.50 per million
tokens, about 40 times cheaper than Opus); results are saved per system, so publish a Haiku run under its own
name with `--out evaluation/results/agent-haiku`.

## Limitations

- **Synthetic data.** Every scenario comes from the simulator. Real incidents are messier: more services, more
  noise, partial instrumentation and causes that don't fit one category.
- **The same author wrote the scenarios and the baseline.** The baseline's keyword rules were written knowing
  the log messages the simulator produces, so it does better than keyword rules would on real logs. The
  misleading cases were added partly because the baseline found everything else.
- **Keyword-friendly messages.** Root-cause log lines say what went wrong in plain words ("pool exhausted",
  "OOMKilled"). That helps both systems.
- **One seed per case.** Each scenario is a single dataset, so the results show no run-to-run variance in the
  data, and the agent's answers can vary from run to run. 36 cases is a small sample: one case is ~3 points.
- **Category matching.** A cause counts as right only if its category (after normalising synonyms, see
  [`categories.py`](categories.py)) and service match the answer key. A correct but differently worded cause
  can be scored as wrong; check `cases.jsonl` when a result looks off.
- **Cost is estimated** from token counts and list prices, not read from billing.
