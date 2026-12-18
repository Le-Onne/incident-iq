"""HTTP API for the dashboard (Phase 5). Run with ``python -m backend.app.api``."""

from backend.app.api.app import create_app
from backend.app.api.service import ApiSettings, IncidentService

__all__ = ["ApiSettings", "IncidentService", "create_app"]
