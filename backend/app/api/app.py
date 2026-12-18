"""FastAPI application: incidents, investigations, live progress and the dashboard.

    GET  /api/health                              mode, model, telemetry backends
    GET  /api/scenarios                           simulated incidents that can be opened
    GET  /api/incidents                           submitted incidents, newest first
    POST /api/incidents                           open an incident (and start investigating it)
    GET  /api/incidents/{id}                      one incident
    GET  /api/incidents/{id}/metrics              metric series for the incident window (charts)
    GET  /api/incidents/{id}/signals              cross-service timeline (correlate_signals)
    POST /api/incidents/{id}/investigations       start (another) investigation
    GET  /api/investigations/{id}                 progress, evidence, hypotheses and the report
    GET  /api/investigations/{id}/events          live progress as Server-Sent Events
    GET  /api/incident-history                    resolved past incidents (postmortems)

The built React dashboard (``frontend/dist``) is served from ``/`` when present.
"""

from __future__ import annotations

import asyncio
import json
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles

from backend.app.api.models import (
    HealthResponse,
    IncidentDetail,
    IncidentSummary,
    InvestigationView,
    ScenarioInfo,
    StartInvestigationRequest,
    SubmitIncidentRequest,
)
from backend.app.api.service import ApiSettings, IncidentService, Run, live_available
from backend.app.services import metrics_backend, traces_backend
from simulator.models import PastIncident

REPO_ROOT = Path(__file__).resolve().parents[3]
FRONTEND_DIST = REPO_ROOT / "frontend" / "dist"
CHART_METRICS = ["request_rate", "error_rate", "latency_p99_ms"]


def create_app(settings: ApiSettings | None = None, service: IncidentService | None = None,
               frontend_dist: Path | None = FRONTEND_DIST) -> FastAPI:
    settings = settings or ApiSettings.from_env()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        svc = service or IncidentService(settings)
        app.state.service = svc
        if settings.preload and settings.default_mode() == "demo" and not svc.incidents():
            await asyncio.to_thread(svc.preload)
        yield
        if service is None:
            svc.close()

    app = FastAPI(title="IncidentIQ", version="0.5.0", lifespan=lifespan,
                  description="AI incident investigation: incidents, investigations and live progress.")

    def svc(request: Request) -> IncidentService:
        return request.app.state.service

    def incident_or_404(request: Request, incident_id: str):
        try:
            return svc(request).incident(incident_id)
        except KeyError:
            raise HTTPException(404, f"incident {incident_id!r} not found") from None

    def run_or_404(request: Request, run_id: str) -> Run:
        try:
            return svc(request).run(run_id)
        except KeyError:
            raise HTTPException(404, f"investigation {run_id!r} not found") from None

    # ------------------------------------------------------------------ #
    @app.get("/api/health", response_model=HealthResponse)
    def health(request: Request):
        s = svc(request)
        return HealthResponse(default_mode=s.settings.default_mode(), live_available=live_available(),
                              model=s.agent_settings.model, metrics_backend=metrics_backend().name,
                              traces_backend=traces_backend().name)

    @app.get("/api/scenarios", response_model=list[ScenarioInfo])
    def scenarios(request: Request):
        return svc(request).scenarios()

    @app.get("/api/incidents", response_model=list[IncidentSummary])
    def list_incidents(request: Request):
        return [i.summary() for i in svc(request).incidents()]

    @app.post("/api/incidents", response_model=IncidentDetail, status_code=201)
    def submit_incident(request: Request, body: SubmitIncidentRequest):
        s = svc(request)
        try:
            incident = s.submit(body.scenario_id, notes=body.notes)
        except KeyError:
            raise HTTPException(422, f"unknown scenario {body.scenario_id!r}") from None
        if body.investigate:
            try:
                s.start(incident, body.mode)
            except ValueError as exc:
                raise HTTPException(409, str(exc)) from None
        return s.detail(incident)

    @app.get("/api/incidents/{incident_id}", response_model=IncidentDetail)
    def get_incident(request: Request, incident_id: str):
        return svc(request).detail(incident_or_404(request, incident_id))

    @app.get("/api/incidents/{incident_id}/metrics")
    def incident_metrics(request: Request, incident_id: str, service: str | None = None,
                         metrics: list[str] | None = Query(None)):
        incident = incident_or_404(request, incident_id)
        tool = svc(request).tools(incident)["get_metrics"]
        args = {"service": service or incident.dataset.incident.affected_service, "include_points": True}
        args["metrics"] = metrics or [m for m in CHART_METRICS]
        result = tool.invoke(args)
        if not result.ok:
            raise HTTPException(422, result.error)
        return result.data

    @app.get("/api/incidents/{incident_id}/signals")
    def incident_signals(request: Request, incident_id: str):
        incident = incident_or_404(request, incident_id)
        result = svc(request).tools(incident)["correlate_signals"].invoke({"log_patterns_per_service": 2})
        if not result.ok:
            raise HTTPException(422, result.error)
        return result.data

    @app.post("/api/incidents/{incident_id}/investigations", response_model=InvestigationView, status_code=202)
    def start_investigation(request: Request, incident_id: str, body: StartInvestigationRequest | None = None):
        incident = incident_or_404(request, incident_id)
        try:
            run = svc(request).start(incident, body.mode if body else None)
        except RuntimeError as exc:
            raise HTTPException(409, str(exc)) from None
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from None
        return run.view()

    @app.get("/api/investigations/{run_id}", response_model=InvestigationView)
    def get_investigation(request: Request, run_id: str):
        return run_or_404(request, run_id).view()

    @app.get("/api/investigations/{run_id}/events")
    async def investigation_events(request: Request, run_id: str, after: int = 0):
        run = run_or_404(request, run_id)
        last = request.headers.get("last-event-id")
        start = int(last) if last and last.isdigit() else after

        async def stream():
            seq = start
            yield "retry: 2000\n\n"
            while True:
                events, done = run.events_after(seq)
                for ev in events:
                    seq = ev.seq
                    yield f"id: {ev.seq}\nevent: {ev.type}\ndata: {json.dumps(ev.model_dump(mode='json'))}\n\n"
                if done and not events:
                    yield f"event: end\ndata: {json.dumps({'status': run.status})}\n\n"
                    return
                if await request.is_disconnected():
                    return
                await asyncio.sleep(0.2)

        return StreamingResponse(stream(), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

    @app.get("/api/incident-history", response_model=list[PastIncident])
    def incident_history(request: Request):
        return svc(request).repository.list_incident_history()

    # ------------------------------------------------------------------ #
    if frontend_dist is not None and (frontend_dist / "index.html").exists():
        app.mount("/assets", StaticFiles(directory=frontend_dist / "assets"), name="assets")

        @app.get("/{path:path}", include_in_schema=False)
        def dashboard(path: str):
            if path.startswith("api/"):
                raise HTTPException(404)
            candidate = (frontend_dist / path).resolve()
            if path and candidate.is_file() and frontend_dist.resolve() in candidate.parents:
                return FileResponse(candidate)
            return FileResponse(frontend_dist / "index.html")

    return app
