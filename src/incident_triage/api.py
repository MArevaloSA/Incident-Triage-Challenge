"""API: FastAPI routes over the service facade (REQ-05).

This module holds no business logic. It only maps HTTP to `TriageService`
(list, filter, find and serialize all happen in `service`) and declares the
pydantic response models at this boundary. The list model has no `alerts`
field, so alerts cannot leak into `GET /incidents`.

The server binds to 127.0.0.1 by default (see `cli serve`); there is no auth.
"""

from typing import Literal

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel

from incident_triage.service import TriageService

Severity = Literal["SEV1", "SEV2", "SEV3", "SEV4"]


class IncidentOut(BaseModel):
    """An incident as returned by the list route (no `alerts`)."""

    id: str
    service: str
    hosts: list[str]
    checks: list[str]
    first_seen: str
    last_seen: str
    alert_count: int
    unique_alert_count: int
    duplicate_count: int
    severity: Severity
    severity_reason: str
    status: Literal["open", "resolved"]
    flapping: bool
    summary: str


class AlertOut(BaseModel):
    """A unique alert of an incident with the number of exact duplicates."""

    timestamp: str
    service: str
    host: str
    check: str
    severity: Literal["critical", "error", "warning", "info", "ok"]
    message: str
    count: int


class IncidentDetailOut(IncidentOut):
    """An incident as returned by the show route (with `alerts`)."""

    alerts: list[AlertOut]


def create_app(svc: TriageService) -> FastAPI:
    """Build the FastAPI app over an already loaded `TriageService`."""
    app = FastAPI(title="Incident Triage Copilot")

    @app.get("/incidents", response_model=list[IncidentOut])
    def list_incidents(
        severity: Severity | None = None, service: str | None = None
    ) -> list[dict]:
        return svc.list_incidents(severity=severity, service=service)

    @app.get("/incidents/{incident_id}", response_model=IncidentDetailOut)
    def get_incident(incident_id: str) -> dict:
        incident = svc.get_incident(incident_id)
        if incident is None:
            raise HTTPException(
                status_code=404, detail=f"incident not found: {incident_id}"
            )
        return incident

    return app
