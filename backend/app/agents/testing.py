"""A scripted stand-in for the LLM, for tests and offline demos.

Each step is an output object plus the tool calls to make first. Tool calls go
through the real executor, so the real tools run against the real simulated
data and the budget, call log and id checks behave exactly as with Claude.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from pydantic import BaseModel

from backend.app.agents.executor import ScopedExecutor
from backend.app.agents.llm import LLMError, Usage

Output = BaseModel | Callable[[list[tuple[str, str, bool]]], BaseModel]


@dataclass
class Step:
    output: Output
    tool_calls: list[tuple[str, dict[str, Any]]] = field(default_factory=list)


class ScriptedLLM:
    def __init__(self, script: dict[str, list[Step]], model: str = "scripted"):
        self.script = {k: list(v) for k, v in script.items()}
        self.model = model
        self.usage = Usage()
        self.prompts: list[tuple[str, str]] = []

    def run(self, *, node: str, system: str, prompt: str, output: type[BaseModel],
            executor: ScopedExecutor | None = None) -> BaseModel:
        queue = self.script.get(node)
        if not queue:
            raise LLMError(f"script has no step left for {node!r}")
        step = queue.pop(0)
        self.prompts.append((node, prompt))
        self.usage.calls += 1
        results: list[tuple[str, str, bool]] = []
        for name, args in step.tool_calls:
            if executor is None:
                raise LLMError(f"{node} has no tools")
            content, is_error = executor.execute(name, args)
            results.append((name, content, is_error))
        out = step.output(results) if callable(step.output) else step.output
        if not isinstance(out, output):
            raise LLMError(f"{node}: scripted output is {type(out).__name__}, expected {output.__name__}")
        return out
