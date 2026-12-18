"""Engine settings, read from the environment (``.env`` is loaded by the CLI)."""

from __future__ import annotations

import os

from pydantic import BaseModel, Field

DEFAULT_MODEL = "claude-opus-5-5"


def _int(name: str, default: int) -> int:
    value = os.environ.get(name)
    return int(value) if value and value.strip() else default


class AgentSettings(BaseModel):
    model: str = DEFAULT_MODEL
    effort: str = Field("high", description="low | medium | high | xhigh | max")
    max_iterations: int = Field(3, ge=1, le=10, description="Hypothesis-investigation rounds.")
    max_tool_calls: int = Field(40, ge=1, le=200, description="Tool calls across the whole investigation.")
    collector_tool_calls: int = Field(12, ge=1, description="Tool calls the evidence collector may use.")
    investigator_tool_calls: int = Field(10, ge=1, description="Tool calls per investigation round.")
    confidence_threshold: float = Field(0.8, ge=0, le=1, description="Stop investigating once a hypothesis "
                                                                     "is supported at least this strongly.")
    max_tokens: int = 16000
    max_cost_usd: float | None = Field(None, gt=0, description="Stop the run once its estimated cost passes "
                                                               "this many US dollars.")

    @classmethod
    def from_env(cls) -> AgentSettings:
        return cls(
            model=os.environ.get("ANTHROPIC_MODEL") or DEFAULT_MODEL,
            effort=os.environ.get("ANTHROPIC_EFFORT") or "high",
            max_iterations=_int("MAX_INVESTIGATION_ITERATIONS", 3),
            max_tool_calls=_int("MAX_TOOL_CALLS", 40),
            max_cost_usd=float(os.environ["MAX_COST_USD"]) if os.environ.get("MAX_COST_USD", "").strip() else None,
        )
