"""Repository: the only code that talks SQL.

Tools ask the repository for domain objects (the simulator's Pydantic models)
and never see ORM rows, sessions or dialect differences.
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import delete, select
from sqlalchemy.orm import Session, sessionmaker

from backend.app.database.tables import (
    ComponentRow,
    DatasetRow,
    DependencyRow,
    DeploymentRow,
    PastIncidentRow,
)
from simulator.models import (
    Component,
    Dependency,
    Deployment,
    IncidentDataset,
    PastIncident,
    Topology,
)


class DatasetNotLoaded(LookupError):
    pass


class IncidentRepository:
    def __init__(self, sessions: sessionmaker[Session]):
        self._sessions = sessions

    # ------------------------------------------------------------------ #
    # Writes
    # ------------------------------------------------------------------ #
    def load_dataset(self, dataset: IncidentDataset) -> None:
        """Store a dataset's structured records, replacing any earlier load of it."""
        ds_id = dataset.scenario_id
        with self._sessions.begin() as s:
            for table in (DeploymentRow, DependencyRow, ComponentRow):
                s.execute(delete(table).where(table.dataset_id == ds_id))
            s.execute(delete(DatasetRow).where(DatasetRow.id == ds_id))
            s.add(DatasetRow(id=ds_id, seed=dataset.seed, window_start=dataset.window.start,
                             window_end=dataset.window.end))
            s.add_all(ComponentRow(dataset_id=ds_id, name=c.name, kind=c.kind.value, team=c.team,
                                   description=c.description) for c in dataset.topology.components)
            s.add_all(DependencyRow(dataset_id=ds_id, source=d.source, target=d.target, protocol=d.protocol,
                                    critical=d.critical) for d in dataset.topology.dependencies)
            s.add_all(DeploymentRow(dataset_id=ds_id, id=d.id, service=d.service, version=d.version,
                                    previous_version=d.previous_version, timestamp=d.timestamp, author=d.author,
                                    commit_sha=d.commit_sha, change_summary=d.change_summary, status=d.status.value)
                      for d in dataset.deployments)

    def load_incident_history(self, incidents: list[PastIncident]) -> None:
        """Replace the incident history with ``incidents``."""
        with self._sessions.begin() as s:
            s.execute(delete(PastIncidentRow))
            s.add_all(PastIncidentRow(**i.model_dump(mode="python", exclude={"severity"}), severity=i.severity.value)
                      for i in incidents)

    # ------------------------------------------------------------------ #
    # Reads
    # ------------------------------------------------------------------ #
    def dataset_ids(self) -> list[str]:
        with self._sessions() as s:
            return list(s.scalars(select(DatasetRow.id).order_by(DatasetRow.id)))

    def require_dataset(self, dataset_id: str) -> None:
        with self._sessions() as s:
            if s.get(DatasetRow, dataset_id) is None:
                raise DatasetNotLoaded(f"dataset {dataset_id!r} is not loaded; known: {self.dataset_ids()}")

    def get_topology(self, dataset_id: str) -> Topology:
        with self._sessions() as s:
            comps = s.scalars(select(ComponentRow).where(ComponentRow.dataset_id == dataset_id)
                              .order_by(ComponentRow.name)).all()
            deps = s.scalars(select(DependencyRow).where(DependencyRow.dataset_id == dataset_id)
                             .order_by(DependencyRow.source, DependencyRow.target)).all()
        return Topology(
            components=[Component(name=c.name, kind=c.kind, team=c.team, description=c.description) for c in comps],
            dependencies=[Dependency(source=d.source, target=d.target, protocol=d.protocol, critical=d.critical)
                          for d in deps],
        )

    def list_deployments(
        self,
        dataset_id: str,
        service: str | None = None,
        start: datetime | None = None,
        end: datetime | None = None,
    ) -> list[Deployment]:
        """Deployments, newest first."""
        q = select(DeploymentRow).where(DeploymentRow.dataset_id == dataset_id)
        if service:
            q = q.where(DeploymentRow.service == service)
        if start:
            q = q.where(DeploymentRow.timestamp >= start)
        if end:
            q = q.where(DeploymentRow.timestamp <= end)
        q = q.order_by(DeploymentRow.timestamp.desc(), DeploymentRow.id)
        with self._sessions() as s:
            rows = s.scalars(q).all()
        return [Deployment(id=r.id, service=r.service, version=r.version, previous_version=r.previous_version,
                           timestamp=r.timestamp, author=r.author, commit_sha=r.commit_sha,
                           change_summary=r.change_summary, status=r.status) for r in rows]

    def list_incident_history(
        self,
        before: datetime | None = None,
        category: str | None = None,
    ) -> list[PastIncident]:
        """Past incidents that started strictly before ``before``, newest first."""
        q = select(PastIncidentRow)
        if before:
            q = q.where(PastIncidentRow.started_at < before)
        if category:
            q = q.where(PastIncidentRow.root_cause_category == category)
        q = q.order_by(PastIncidentRow.started_at.desc(), PastIncidentRow.id)
        with self._sessions() as s:
            rows = s.scalars(q).all()
        return [PastIncident(id=r.id, title=r.title, severity=r.severity, service=r.service,
                             related_services=list(r.related_services or []), started_at=r.started_at,
                             resolved_at=r.resolved_at, root_cause_category=r.root_cause_category,
                             root_cause_summary=r.root_cause_summary, resolution=r.resolution,
                             tags=list(r.tags or [])) for r in rows]
