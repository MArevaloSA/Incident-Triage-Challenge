"""Service: the facade shared by the API and the CLI (REQ-02, REQ-05, REQ-06).

It composes the pipeline (`ingest -> flapping -> grouping -> severity`), sorts,
filters and finds incidents, serializes them to plain dicts and fills `summary`
through one cached `Summarizer`. The API and the CLI `--json` output both come
from `TriageService`, so they cannot drift apart.

This module never reads `os.environ`: the caller passes `env` to `load_service`.
"""

from __future__ import annotations

import threading
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

from incident_triage import grouping, ingest, severity
from incident_triage.ingest import Alert, UniqueAlert, format_ts, resolve_alerts_path
from incident_triage.severity import Incident
from incident_triage.summary import Summarizer

__all__ = [
    "TriageService",
    "build_incidents",
    "filter_incidents",
    "find_incident",
    "incident_to_dict",
    "load_service",
    "resolve_alerts_path",
    "sort_incidents",
]


def build_incidents(alerts: list[Alert]) -> list[Incident]:
    """Dedup, flapping split and grouping, then severity. Ids are `INC-0001`..."""
    return [severity.score(group) for group in grouping.build_groups(alerts)]


def sort_incidents(incidents: Iterable[Incident]) -> list[Incident]:
    """Severity ascending (SEV1 first), then `first_seen`, then `id`."""
    return sorted(incidents, key=lambda i: (i.severity, i.first_seen, i.id))


def filter_incidents(
    incidents: Iterable[Incident],
    severity: str | None = None,
    service: str | None = None,
) -> list[Incident]:
    """Keep incidents matching every given filter (AND). Both are exact matches."""
    return [
        i
        for i in incidents
        if (severity is None or i.severity == severity)
        and (service is None or i.service == service)
    ]


def find_incident(incidents: Iterable[Incident], id: str) -> Incident | None:
    """The incident with this id, or None."""
    for incident in incidents:
        if incident.id == id:
            return incident
    return None


def _alert_to_dict(unique: UniqueAlert) -> dict[str, Any]:
    alert = unique.alert
    return {
        "timestamp": format_ts(alert.timestamp),
        "service": alert.service,
        "host": alert.host,
        "check": alert.check,
        "severity": alert.severity,
        "message": alert.message,
        "count": unique.count,
    }


def incident_to_dict(
    incident: Incident, summary: str, include_alerts: bool
) -> dict[str, Any]:
    """Serialize an incident with every spec field.

    The list form (`include_alerts=False`) has no `alerts`. The show form has
    `alerts` sorted by timestamp (stable), each with its six fields and `count`.
    """
    data: dict[str, Any] = {
        "id": incident.id,
        "service": incident.service,
        "hosts": list(incident.hosts),
        "checks": list(incident.checks),
        "first_seen": format_ts(incident.first_seen),
        "last_seen": format_ts(incident.last_seen),
        "alert_count": incident.alert_count,
        "unique_alert_count": incident.unique_alert_count,
        "duplicate_count": incident.duplicate_count,
        "severity": incident.severity,
        "severity_reason": incident.severity_reason,
        "status": incident.status,
        "flapping": incident.flapping,
        "summary": summary,
    }
    if include_alerts:
        ordered = sorted(incident.alerts, key=lambda u: u.alert.timestamp)
        data["alerts"] = [_alert_to_dict(u) for u in ordered]
    return data


class TriageService:
    """Built incidents plus the cached summarizer; what the API and CLI call."""

    def __init__(
        self, incidents: list[Incident], summarizer: Summarizer, rejected: int
    ) -> None:
        self._incidents = sort_incidents(incidents)
        self._summarizer = summarizer
        self.rejected = rejected
        # One lock serializes summarizer calls, so a cache miss under concurrent
        # API requests asks the LLM once per incident id, not once per request.
        self._lock = threading.Lock()

    def _summary(self, incident: Incident) -> str:
        with self._lock:
            return self._summarizer.summarize(incident)

    def list_incidents(
        self, severity: str | None = None, service: str | None = None
    ) -> list[dict[str, Any]]:
        """Filtered incidents in list order, without `alerts`, summaries filled."""
        return [
            incident_to_dict(i, self._summary(i), include_alerts=False)
            for i in filter_incidents(self._incidents, severity, service)
        ]

    def get_incident(self, id: str) -> dict[str, Any] | None:
        """One incident with `alerts`, or None when the id is unknown."""
        incident = find_incident(self._incidents, id)
        if incident is None:
            return None
        return incident_to_dict(incident, self._summary(incident), include_alerts=True)


def load_service(path: str | Path, env: Mapping[str, str]) -> TriageService:
    """Load the alerts file and build a `TriageService`.

    `OSError` (missing file, a directory, no permission) is not caught here: the
    CLI turns it into a one-line error. `env` goes to the one `Summarizer`.
    """
    result = ingest.load_alerts(path)
    return TriageService(
        build_incidents(result.alerts), Summarizer(env=env), result.rejected
    )
