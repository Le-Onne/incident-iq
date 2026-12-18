"""The LLM boundary.

Nodes talk to an :class:`LLMClient`: "here is a system prompt, a task, an output
schema and (optionally) tools; run until you can answer in that schema". The
Anthropic implementation runs the tool-use loop itself, so provider details
(content blocks, thinking blocks, tool_result messages) never leak into the graph.
Tests substitute a scripted client.
"""

from __future__ import annotations

import json
import logging
from typing import Any, Protocol, TypeVar

from pydantic import BaseModel, ValidationError

from backend.app.agents.config import AgentSettings
from backend.app.agents.executor import ScopedExecutor
from backend.app.agents.pricing import request_cost

log = logging.getLogger("incidentiq.llm")

T = TypeVar("T", bound=BaseModel)

FALLBACK_BETA = "server-side-fallback-2026-07-01"
# Models that accept server-side refusal fallbacks with `fallbacks="default"`.
FALLBACK_MODELS = {"claude-opus-5-5", "claude-opus-5", "claude-fable-5-2", "claude-fable-5-1", "claude-sonnet-5-5"}
MAX_SCHEMA_RETRIES = 2


class LLMError(RuntimeError):
    pass


class LLMRefusal(LLMError):
    pass


class LLMAPIError(LLMError):
    """The API call failed after the SDK's own retries (auth, rate limit, overload, network)."""


class LLMBudgetExceeded(LLMError):
    """The run's estimated cost passed MAX_COST_USD; it stops rather than spend more."""


class Usage(BaseModel):
    calls: int = 0
    input_tokens: int = 0  # all input, including cache reads and writes
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0
    cost_usd: float | None = 0.0  # estimated from list prices; None when the model has no known price


class LLMClient(Protocol):
    model: str
    usage: Usage

    def run(self, *, node: str, system: str, prompt: str, output: type[T],
            executor: ScopedExecutor | None = None) -> T:
        """Answer ``prompt`` with an instance of ``output``, calling tools through ``executor`` if given."""
        ...


class AnthropicLLM:
    """Claude via the Anthropic Messages API: a manual tool loop that ends in a structured answer.

    The loop is manual (not the SDK tool runner) so the engine can enforce its tool
    budget per step and record every call for the report.
    """

    def __init__(self, settings: AgentSettings, client: Any | None = None):
        if client is None:
            import anthropic

            client = anthropic.Anthropic()
        self.client = client
        self.settings = settings
        self.model = settings.model
        self.usage = Usage()

    def _schema(self, output: type[BaseModel]) -> dict[str, Any]:
        import anthropic

        return anthropic.transform_schema(output)

    def _request(self, *, system: str, messages: list, tools: list[dict] | None, output: type[BaseModel]):
        kwargs: dict[str, Any] = dict(
            model=self.model,
            max_tokens=self.settings.max_tokens,
            system=system,
            messages=messages,
            cache_control={"type": "ephemeral"},
            output_config={"effort": self.settings.effort,
                           "format": {"type": "json_schema", "schema": self._schema(output)}},
        )
        if tools:
            kwargs["tools"] = tools
        if self.model in FALLBACK_MODELS:
            kwargs["betas"] = [FALLBACK_BETA]
            kwargs["fallbacks"] = "default"
        try:
            response = self.client.beta.messages.create(**kwargs)
        except Exception as exc:  # the SDK has already retried transient errors (429, 5xx, connection)
            if type(exc).__module__.split(".")[0] == "anthropic":
                raise LLMAPIError(f"{type(exc).__name__}: {exc}") from exc
            raise
        self.usage.calls += 1
        usage = getattr(response, "usage", None)
        if usage is not None:
            read = getattr(usage, "cache_read_input_tokens", 0) or 0
            write = getattr(usage, "cache_creation_input_tokens", 0) or 0
            self.usage.input_tokens += (getattr(usage, "input_tokens", 0) or 0) + read + write
            self.usage.cache_read_tokens += read
            self.usage.cache_write_tokens += write
            out = getattr(usage, "output_tokens", 0) or 0
            self.usage.output_tokens += out
            cost = request_cost(getattr(response, "model", None) or self.model,
                                getattr(usage, "input_tokens", 0) or 0, out, read, write)
            self.usage.cost_usd = None if cost is None or self.usage.cost_usd is None else self.usage.cost_usd + cost
        cap = self.settings.max_cost_usd
        if cap is not None and self.usage.cost_usd is not None and self.usage.cost_usd > cap:
            raise LLMBudgetExceeded(f"estimated cost ${self.usage.cost_usd:.4f} passed MAX_COST_USD=${cap:g}")
        return response

    def run(self, *, node: str, system: str, prompt: str, output: type[T],
            executor: ScopedExecutor | None = None) -> T:
        tools = executor.specs() if executor else None
        messages: list[dict[str, Any]] = [{"role": "user", "content": prompt}]
        schema_retries = 0
        max_turns = (executor.limit if executor else 0) + MAX_SCHEMA_RETRIES + 4

        for _ in range(max_turns):
            response = self._request(system=system, messages=messages, tools=tools, output=output)
            stop = response.stop_reason

            if stop == "refusal":
                details = getattr(response, "stop_details", None)
                raise LLMRefusal(f"{node}: the model declined ({getattr(details, 'category', None)})")
            if stop == "max_tokens":
                raise LLMError(f"{node}: response hit max_tokens ({self.settings.max_tokens})")
            if stop == "pause_turn":
                messages.append({"role": "assistant", "content": response.content})
                continue
            if stop == "tool_use":
                messages.append({"role": "assistant", "content": response.content})
                results = []
                for block in response.content:
                    if block.type != "tool_use":
                        continue
                    if executor is None:
                        content, is_error = "Error: no tools are available in this step.", True
                    else:
                        content, is_error = executor.execute(block.name, dict(block.input or {}))
                    log.info("[%s] %s(%s) -> %s", node, block.name, json.dumps(block.input, default=str),
                             "error" if is_error else "ok")
                    results.append({"type": "tool_result", "tool_use_id": block.id, "content": content,
                                    "is_error": is_error})
                messages.append({"role": "user", "content": results})
                continue

            text = "".join(b.text for b in response.content if b.type == "text")
            try:
                return output.model_validate_json(text)
            except ValidationError as err:
                if schema_retries >= MAX_SCHEMA_RETRIES:
                    raise LLMError(f"{node}: answer did not match {output.__name__}: {err}") from err
                schema_retries += 1
                messages.append({"role": "assistant", "content": response.content})
                messages.append({"role": "user", "content": f"That answer did not match the required schema: {err}. "
                                                            "Reply again with a corrected answer."})
        raise LLMError(f"{node}: no final answer after {max_turns} turns")
