"""Flapping detection (REQ-08).

Per alert key, events (open and `ok`) are split into sessions whose
consecutive events are at most `FLAP_WINDOW` apart. A cycle is an open event
immediately followed, for that key, by an `ok` event. A session with at least
`FLAP_MIN_CYCLES` cycles is flapping.

Pure and deterministic: no wall clock, no environment reads, no network.
Imports only `incident_triage.ingest` (never `grouping`).
"""

from __future__ import annotations

from datetime import timedelta

from incident_triage.ingest import UniqueAlert

FLAP_WINDOW = timedelta(minutes=60)
FLAP_MIN_CYCLES = 3

_Key = tuple[str, str, str]


def _count_cycles(session: list[tuple[int, UniqueAlert]]) -> int:
    """Number of open events immediately followed by an `ok` in the session."""
    return sum(
        1
        for (_, current), (_, following) in zip(session, session[1:])
        if current.alert.is_open and not following.alert.is_open
    )


def _sessions_of_key(
    events: list[tuple[int, UniqueAlert]],
) -> list[list[tuple[int, UniqueAlert]]]:
    """Split one key's time-ordered events where the gap exceeds `FLAP_WINDOW`."""
    sessions: list[list[tuple[int, UniqueAlert]]] = []
    for item in events:
        if (
            sessions
            and item[1].alert.timestamp - sessions[-1][-1][1].alert.timestamp
            <= FLAP_WINDOW
        ):
            sessions[-1].append(item)
        else:
            sessions.append([item])
    return sessions


def split_flapping(
    unique_alerts: list[UniqueAlert],
) -> tuple[list[list[UniqueAlert]], list[UniqueAlert]]:
    """Return `(flapping_sessions, remaining)`.

    Each flapping session is the time-ordered list of all events (`ok`
    included) of one alert key in one session; sessions are ordered by the
    position of their first event in `unique_alerts`. `remaining` holds every
    other event in its original order. Events are deduplicated by the caller,
    so exact duplicate opens never add cycles.
    """
    by_key: dict[_Key, list[tuple[int, UniqueAlert]]] = {}
    for position, unique in enumerate(unique_alerts):
        by_key.setdefault(unique.alert.key, []).append((position, unique))

    flapping_sessions: list[list[tuple[int, UniqueAlert]]] = []
    for events in by_key.values():
        events.sort(key=lambda item: item[1].alert.timestamp)  # stable
        for session in _sessions_of_key(events):
            if _count_cycles(session) >= FLAP_MIN_CYCLES:
                flapping_sessions.append(session)

    flapping_sessions.sort(key=lambda session: min(position for position, _ in session))
    taken = {position for session in flapping_sessions for position, _ in session}
    remaining = [
        unique for position, unique in enumerate(unique_alerts) if position not in taken
    ]
    return [[unique for _, unique in session] for session in flapping_sessions], remaining
