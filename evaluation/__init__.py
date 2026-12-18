"""Phase 6: evaluate an investigator against the scenario answer keys.

    python -m evaluation run --system baseline         # rule-based baseline, free and deterministic
    python -m evaluation run --system agent --limit 3  # the Claude agent (needs ANTHROPIC_API_KEY, billed)
    python -m evaluation compare                       # latest results side by side

See evaluation/README.md for the metrics and their exact definitions.
"""
