"""get_service_dependencies: who a service calls, and who calls it."""

from __future__ import annotations

from typing import Literal

from pydantic import Field

from backend.app.tools.base import BaseTool, ToolInput, ToolOutput
from simulator.models import Component


class GetServiceDependenciesInput(ToolInput):
    service: str
    direction: Literal["upstream", "downstream", "both"] = Field(
        "both", description="downstream = what this service depends on; upstream = what depends on it.")
    depth: int = Field(1, ge=1, le=5, description="How many hops to follow.")


class DependencyEdge(ToolOutput):
    id: str = Field(description="'source->target', usable as an evidence reference.")
    source: str
    target: str
    protocol: str
    critical: bool
    depth: int
    direction: Literal["upstream", "downstream"]


class GetServiceDependenciesOutput(ToolOutput):
    service: Component
    downstream: list[str] = Field(description="Services/resources reachable by following calls (within depth).")
    upstream: list[str] = Field(description="Services that reach this one (within depth).")
    edges: list[DependencyEdge]
    components: list[Component] = Field(description="Every component named above.")


class GetServiceDependenciesTool(BaseTool[GetServiceDependenciesInput, GetServiceDependenciesOutput]):
    name = "get_service_dependencies"
    description = (
        "Look up a service in the service catalog: its team and description, the services and resources it "
        "depends on (downstream), and the services that depend on it (upstream), up to a number of hops. "
        "Use it to reason about how a failure can propagate."
    )
    input_model = GetServiceDependenciesInput
    output_model = GetServiceDependenciesOutput

    def run(self, params: GetServiceDependenciesInput) -> GetServiceDependenciesOutput:
        service = self.ctx.require_service(params.service)
        topo = self.ctx.topology
        edges: list[DependencyEdge] = []
        reached: dict[str, list[str]] = {"downstream": [], "upstream": []}

        for direction in ("downstream", "upstream"):
            if params.direction not in (direction, "both"):
                continue
            seen = {service}
            frontier = [service]
            for depth in range(1, params.depth + 1):
                nxt: list[str] = []
                for node in frontier:
                    for d in topo.dependencies:
                        near, far = (d.source, d.target) if direction == "downstream" else (d.target, d.source)
                        if near != node:
                            continue
                        edges.append(DependencyEdge(id=f"{d.source}->{d.target}", source=d.source, target=d.target,
                                                    protocol=d.protocol, critical=d.critical, depth=depth,
                                                    direction=direction))
                        if far not in seen:
                            seen.add(far)
                            nxt.append(far)
                            reached[direction].append(far)
                frontier = nxt

        names = {service, *reached["downstream"], *reached["upstream"]}
        return GetServiceDependenciesOutput(
            service=topo.component(service),
            downstream=reached["downstream"],
            upstream=reached["upstream"],
            edges=edges,
            components=[c for c in topo.components if c.name in names],
        )
