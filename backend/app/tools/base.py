"""Common tool machinery.

Every investigation tool has a typed Pydantic input model, a typed output model
and a ``run`` method. ``invoke`` is the entry point for an LLM agent: it takes
raw JSON arguments, validates them and always returns a :class:`ToolResult`
envelope instead of raising, so a bad call becomes feedback the agent can act on.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any, ClassVar, Generic, TypeVar

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

if TYPE_CHECKING:
    from backend.app.tools.context import ToolContext


class ToolError(Exception):
    """A well-formed call that cannot be answered (unknown service, metric, ...)."""


class ToolInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    @field_validator("*", mode="after")
    @classmethod
    def _utc(cls, value: Any) -> Any:
        # Naive datetimes are read as UTC, aware ones converted to UTC.
        if isinstance(value, datetime):
            return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)
        return value


class ToolOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")


class TimeRangeInput(ToolInput):
    start: datetime | None = Field(None, description="Inclusive start (ISO 8601, UTC). Defaults to window start.")
    end: datetime | None = Field(None, description="Inclusive end (ISO 8601, UTC). Defaults to window end.")

    @model_validator(mode="after")
    def _ordered(self) -> TimeRangeInput:
        if self.start and self.end and self.start > self.end:
            raise ValueError("start must not be after end")
        return self


class ToolResult(BaseModel):
    tool: str
    ok: bool
    data: dict[str, Any] | None = None
    error: str | None = None


InputT = TypeVar("InputT", bound=ToolInput)
OutputT = TypeVar("OutputT", bound=ToolOutput)


def _format_validation_error(err: ValidationError) -> str:
    parts = []
    for e in err.errors():
        loc = ".".join(str(p) for p in e["loc"]) or "arguments"
        parts.append(f"{loc}: {e['msg']}")
    return "; ".join(parts)


class BaseTool(ABC, Generic[InputT, OutputT]):
    name: ClassVar[str]
    description: ClassVar[str]
    input_model: ClassVar[type[ToolInput]]
    output_model: ClassVar[type[ToolOutput]]

    def __init__(self, ctx: ToolContext):
        self.ctx = ctx

    @abstractmethod
    def run(self, params: InputT) -> OutputT: ...

    def __call__(self, params: InputT | None = None, **kwargs: Any) -> OutputT:
        """Typed call for Python code: ``tool(service="x")`` or ``tool(InputModel(...))``."""
        if params is None:
            params = self.input_model.model_validate(kwargs)  # type: ignore[assignment]
        return self.run(params)  # type: ignore[arg-type]

    def invoke(self, arguments: dict[str, Any] | None = None) -> ToolResult:
        """Untyped call for an agent: never raises for bad input."""
        try:
            params = self.input_model.model_validate(arguments or {})
        except ValidationError as err:
            return ToolResult(tool=self.name, ok=False, error=f"invalid arguments: {_format_validation_error(err)}")
        try:
            output = self.run(params)  # type: ignore[arg-type]
        except ToolError as err:
            return ToolResult(tool=self.name, ok=False, error=str(err))
        return ToolResult(tool=self.name, ok=True, data=output.model_dump(mode="json"))

    @classmethod
    def spec(cls) -> dict[str, Any]:
        """Tool definition in the shape LLM tool-use APIs expect."""
        return {"name": cls.name, "description": cls.description, "input_schema": cls.input_model.model_json_schema()}
