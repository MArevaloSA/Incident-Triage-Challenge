"""Grouping: exact dedup (REQ-02) and per-service time-gap grouping (REQ-03).

Pure and deterministic: no wall clock, no environment reads, no network.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime, timedelta

from incident_triage import flapping
from incident_triage.ingest import Alert, UniqueAlert

GROUP_GAP = timedelta(minutes=10)

STATUS_OPEN = "open"
STATUS_RESOLVED = "resolved"


@dataclass(frozen=True)
class Group:
    """A group of related alerts (becomes an incident after severity scoring).

    `alerts` are the unique alerts (with counts) sorted by timestamp, `ok`
    events included. `id` is assigned by `build_groups`.
    """

    service: str
    alerts: tuple[UniqueAlert, ...]
    hosts: tuple[str, ...]
    checks: tuple[str, ...]
    first_seen: datetime
    last_seen: datetime
    alert_count: int
    unique_alert_count: int
    duplicate_count: int
    status: str
    id: str = ""
    flapping: bool = False


def dedupe(alerts: list[Alert]) -> list[UniqueAlert]:
    """Collapse exact duplicates (all six fields equal) into `UniqueAlert`s.

    The order of first occurrence is kept; `count` is the number of lines.
    """
    counts: dict[Alert, int] = {}
    for alert in alerts:
        counts[alert] = counts.get(alert, 0) + 1
    return [UniqueAlert(alert=alert, count=count) for alert, count in counts.items()]


def _status(events: list[UniqueAlert]) -> str:
    """`resolved` if the last event of every alert key is `ok`, else `open`."""
    last_is_open: dict[tuple[str, str, str], bool] = {}
    for event in events:
        last_is_open[event.alert.key] = event.alert.is_open
    return STATUS_OPEN if any(last_is_open.values()) else STATUS_RESOLVED


def _make_group(events: list[UniqueAlert], *, is_flapping: bool) -> Group:
    ordered = sorted(events, key=lambda e: e.alert.timestamp)  # stable
    alert_count = sum(e.count for e in ordered)
    return Group(
        service=ordered[0].alert.service,
        alerts=tuple(ordered),
        hosts=tuple(sorted({e.alert.host for e in ordered})),
        checks=tuple(sorted({e.alert.check for e in ordered})),
        first_seen=ordered[0].alert.timestamp,
        last_seen=ordered[-1].alert.timestamp,
        alert_count=alert_count,
        unique_alert_count=len(ordered),
        duplicate_count=alert_count - len(ordered),
        status=_status(ordered),
        flapping=is_flapping,
    )


@dataclass
class _OpenGroup:
    """Mutable state of a service's current group while gap grouping."""

    events: list[UniqueAlert]
    open_keys: set[tuple[str, str, str]]
    last_seen: datetime


def _gap_groups(events: list[UniqueAlert]) -> list[list[UniqueAlert]]:
    """REQ-03 rules 1-3 over time-ordered events: split per service, then by gap.

    An open event joins the service's current group when
    `timestamp - last_seen <= GROUP_GAP`, else it starts a new group. An `ok`
    attaches only to the current group when that group has an open event for
    the same alert key and the gap holds (it then extends `last_seen`);
    otherwise it is an orphan: discarded, changing nothing, never creating a
    group.
    """
    finished: list[list[UniqueAlert]] = []
    current: dict[str, _OpenGroup] = {}  # service -> its current group
    for event in events:
        alert = event.alert
        state = current.get(alert.service)
        within_gap = state is not None and alert.timestamp - state.last_seen <= GROUP_GAP
        if alert.is_open:
            if state is not None and within_gap:
                state.events.append(event)
                state.open_keys.add(alert.key)
                state.last_seen = alert.timestamp
            else:
                if state is not None:
                    finished.append(state.events)
                current[alert.service] = _OpenGroup([event], {alert.key}, alert.timestamp)
        elif state is not None and within_gap and alert.key in state.open_keys:
            state.events.append(event)
            state.last_seen = alert.timestamp
        # else: orphan `ok`, discarded
    finished.extend(state.events for state in current.values())
    return finished


def build_groups(alerts: list[Alert]) -> list[Group]:
    """Run dedup, flapping split, gap grouping, status and id assignment.

    1. Exact dedup over all alerts.
    2. `flapping.split_flapping`: each flapping session becomes one group with
       `flapping=True`; its events leave normal processing.
    3. REQ-03 rules 1-3 on the remaining events.
    4. Status for every group.
    5. Ids `INC-0001`... over all groups sorted by
       `(first_seen, service, smallest alert key)`.
    """
    ordered = sorted(alerts, key=lambda a: a.timestamp)  # stable: ties keep order
    unique = dedupe(ordered)
    sessions, remaining = flapping.split_flapping(unique)

    groups = [_make_group(list(session), is_flapping=True) for session in sessions if session]
    groups.extend(
        _make_group(events, is_flapping=False) for events in _gap_groups(remaining)
    )

    groups.sort(
        key=lambda g: (g.first_seen, g.service, min(e.alert.key for e in g.alerts))
    )
    return [replace(g, id=f"INC-{index:04d}") for index, g in enumerate(groups, start=1)]
