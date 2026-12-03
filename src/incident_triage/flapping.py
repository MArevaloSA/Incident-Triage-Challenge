"""Flapping detection (REQ-08).

STUB until T-05: `split_flapping` finds no flapping sessions, so every event
goes through normal grouping. Imports only `incident_triage.ingest`.
"""

from __future__ import annotations

from incident_triage.ingest import UniqueAlert


def split_flapping(
    unique_alerts: list[UniqueAlert],
) -> tuple[list[list[UniqueAlert]], list[UniqueAlert]]:
    """Return `(flapping_sessions, remaining)`.

    Stub: no sessions, all alerts remaining (in their original order).
    """
    return [], list(unique_alerts)
