"""Tests for incident_triage.flapping (REQ-08) and its integration with grouping
(REQ-03). Inline hand-written fixtures only; never data/alerts.jsonl."""

import ast
from datetime import datetime, timedelta, timezone
from pathlib import Path

from incident_triage import flapping
from incident_triage.flapping import FLAP_MIN_CYCLES, FLAP_WINDOW, split_flapping
from incident_triage.grouping import build_groups, dedupe
from incident_triage.ingest import Alert, UniqueAlert
from incident_triage.severity import score

UTC = timezone.utc
BASE = datetime(2026, 11, 30, 10, 0, 0, tzinfo=UTC)


def alert(
    minute=0,
    service="db",
    host="db-1",
    check="replication_lag",
    severity="warning",
    message="m",
    sec=0,
):
    """An alert `minute` minutes (plus `sec` seconds) after 10:00 UTC."""
    return Alert(
        timestamp=BASE + timedelta(minutes=minute, seconds=sec),
        service=service,
        host=host,
        check=check,
        severity=severity,
        message=message,
    )


def unique(*alerts, counts=None):
    counts = counts or {}
    return [UniqueAlert(a, counts.get(i, 1)) for i, a in enumerate(alerts)]


def cycle_alerts(starts, severity="warning", **key):
    """For each start minute: an open event, then its `ok` 5 minutes later."""
    out = []
    for start in starts:
        out.append(alert(start, severity=severity, **key))
        out.append(alert(start + 5, severity="ok", **key))
    return out


def events_of(group):
    return [u.alert for u in group.alerts]


# --- constants and boundaries of the module ----------------------------------


def test_flap_window_is_a_named_constant_of_sixty_minutes():
    assert FLAP_WINDOW == timedelta(minutes=60)


def test_flap_min_cycles_is_a_named_constant_of_three():
    assert FLAP_MIN_CYCLES == 3


def test_flapping_imports_only_ingest_among_package_modules():
    source = Path(flapping.__file__).read_text(encoding="utf-8")
    imported = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            imported.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            # relative imports would escape the check, so reject them outright
            assert node.level == 0, "relative import in flapping.py"
            imported.append(node.module or "")
    package_imports = [
        name for name in imported if name.split(".")[0] == "incident_triage"
    ]
    assert package_imports  # it does use the ingest models
    assert set(package_imports) == {"incident_triage.ingest"}
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.ImportFrom) and node.module == "incident_triage":
            raise AssertionError("`from incident_triage import ...` is not allowed")


def test_flapping_module_has_no_wall_clock_or_env_access():
    source = Path(flapping.__file__).read_text(encoding="utf-8")
    for forbidden in ("datetime.now", "utcnow", "time.time", "os.environ", "getenv"):
        assert forbidden not in source


# --- split_flapping: cycle counting ------------------------------------------


def test_three_cycles_are_one_flapping_session_with_every_event():
    events = unique(*cycle_alerts([0, 10, 20]))
    sessions, remaining = split_flapping(events)
    assert sessions == [events]
    assert remaining == []


def test_two_cycles_are_not_flapping():
    events = unique(*cycle_alerts([0, 10]))
    sessions, remaining = split_flapping(events)
    assert sessions == []
    assert remaining == events


def test_four_cycles_are_flapping():
    events = unique(*cycle_alerts([0, 10, 20, 30]))
    sessions, remaining = split_flapping(events)
    assert len(sessions) == 1 and len(sessions[0]) == 8
    assert remaining == []


def test_a_trailing_open_event_is_not_a_cycle():
    # ok,w,ok,w,ok,w: only (w,ok) twice, the last open has no ok after it.
    events = unique(
        alert(0, severity="ok"),
        alert(5),
        alert(10, severity="ok"),
        alert(15),
        alert(20, severity="ok"),
        alert(25),
    )
    sessions, remaining = split_flapping(events)
    assert sessions == []
    assert remaining == events


def test_three_cycles_plus_trailing_open_keep_the_open_event_in_the_session():
    events = unique(*cycle_alerts([0, 10, 20]), alert(30))
    sessions, remaining = split_flapping(events)
    assert sessions == [events]
    assert remaining == []


def test_ok_followed_by_ok_is_not_a_cycle():
    # w,ok,ok,w,ok = 2 cycles (the second ok follows an ok, not an open).
    events = unique(
        alert(0),
        alert(5, severity="ok"),
        alert(10, severity="ok"),
        alert(15),
        alert(20, severity="ok"),
    )
    sessions, remaining = split_flapping(events)
    assert sessions == []
    assert remaining == events


def test_open_followed_by_open_is_not_a_cycle_but_the_second_open_pairs_with_the_ok():
    # w,w2,ok,w,ok,w,ok: (w2,ok),(w,ok),(w,ok) = 3 cycles; the first w is no cycle.
    events = unique(
        alert(0),
        alert(2, severity="critical"),
        alert(5, severity="ok"),
        alert(10),
        alert(15, severity="ok"),
        alert(20),
        alert(25, severity="ok"),
    )
    sessions, remaining = split_flapping(events)
    assert sessions == [events]
    assert remaining == []


def test_open_open_ok_pattern_counts_one_cycle_per_ok():
    # w,w,ok,w,w,ok: 2 cycles only (each ok closes once).
    events = unique(
        alert(0),
        alert(1, severity="critical"),
        alert(5, severity="ok"),
        alert(10),
        alert(11, severity="critical"),
        alert(15, severity="ok"),
    )
    sessions, remaining = split_flapping(events)
    assert sessions == []
    assert remaining == events


def test_a_session_with_only_ok_events_is_not_flapping():
    events = unique(*(alert(m, severity="ok") for m in range(0, 30, 5)))
    sessions, remaining = split_flapping(events)
    assert sessions == []
    assert remaining == events


def test_a_session_with_only_open_events_is_not_flapping():
    events = unique(*(alert(m) for m in range(0, 30, 5)))
    sessions, remaining = split_flapping(events)
    assert sessions == []
    assert remaining == events


def test_empty_input_gives_nothing():
    assert split_flapping([]) == ([], [])


def test_exact_duplicate_opens_do_not_create_cycles():
    # Raw: w x3, ok, w x3, ok = two cycles after dedup (6 lines would hide this
    # from a raw count of opens). Not flapping.
    raw = (
        [alert(0)] * 3
        + [alert(5, severity="ok")]
        + [alert(10)] * 3
        + [alert(15, severity="ok")]
    )
    sessions, remaining = split_flapping(dedupe(raw))
    assert sessions == []
    assert len(remaining) == 4


def test_exact_duplicates_do_not_turn_two_cycles_into_three():
    raw = cycle_alerts([0, 10]) + [alert(10), alert(15, severity="ok")]
    sessions, _ = split_flapping(dedupe(raw))
    assert sessions == []


def test_duplicate_counts_survive_in_the_returned_unique_alerts():
    raw = [alert(0), alert(0)] + cycle_alerts([0, 10, 20])[1:]
    sessions, remaining = split_flapping(dedupe(raw))
    assert remaining == []
    assert [u.count for u in sessions[0]] == [2, 1, 1, 1, 1, 1]


# --- split_flapping: window ---------------------------------------------------


def test_events_exactly_sixty_minutes_apart_stay_in_one_session():
    # cycles at 0 and 10, then 60 minutes after the ok at 15 -> 75: still one session.
    events = unique(*cycle_alerts([0, 10]), *cycle_alerts([75]))
    sessions, remaining = split_flapping(events)
    assert len(sessions) == 1 and len(sessions[0]) == 6
    assert remaining == []


def test_events_sixty_one_minutes_apart_start_a_new_session():
    events = unique(*cycle_alerts([0, 10]), *cycle_alerts([76]))
    sessions, remaining = split_flapping(events)
    assert sessions == []
    assert remaining == events


def test_one_second_over_the_window_splits_the_session():
    first = cycle_alerts([0, 10])  # last event at 15:00
    late = [alert(75, sec=1), alert(80, severity="ok")]  # 60 min 1 s later
    sessions, remaining = split_flapping(unique(*first, *late))
    assert sessions == []
    assert len(remaining) == 6


def test_the_window_slides_from_event_to_event():
    # Each step is 55 minutes, so the whole 5.5 h chain is one session.
    alerts = []
    for index in range(3):
        alerts.append(alert(index * 110))
        alerts.append(alert(index * 110 + 55, severity="ok"))
    sessions, remaining = split_flapping(unique(*alerts))
    assert len(sessions) == 1 and len(sessions[0]) == 6
    assert remaining == []


def test_two_flapping_sessions_of_one_key_are_reported_separately():
    first = cycle_alerts([0, 10, 20])  # ends 25
    second = cycle_alerts([86, 96, 106])  # starts 61 min after 25
    sessions, remaining = split_flapping(unique(*first, *second))
    assert len(sessions) == 2
    assert [u.alert for u in sessions[0]] == first
    assert [u.alert for u in sessions[1]] == second
    assert remaining == []


def test_cycles_are_counted_per_session_not_across_sessions():
    # 2 cycles + 61 min gap + 2 cycles: 4 cycles in total, but none flapping.
    events = unique(*cycle_alerts([0, 10]), *cycle_alerts([76, 86]))
    sessions, remaining = split_flapping(events)
    assert sessions == []
    assert remaining == events


def test_a_flapping_session_does_not_take_events_of_a_later_session():
    flap = cycle_alerts([0, 10, 20])
    later = cycle_alerts([86])  # a single cycle, 61 minutes after the session
    sessions, remaining = split_flapping(unique(*flap, *later))
    assert [u.alert for u in sessions[0]] == flap
    assert [u.alert for u in remaining] == later


# --- split_flapping: per-key isolation, order, purity ------------------------


def test_cycles_of_different_keys_are_never_added_together():
    # 3 cycles in total across 3 hosts of one service: no single key has 3.
    events = unique(
        *cycle_alerts([0], host="db-1"),
        *cycle_alerts([10], host="db-2"),
        *cycle_alerts([20], host="db-3"),
    )
    sessions, remaining = split_flapping(events)
    assert sessions == []
    assert remaining == events


def test_a_key_is_service_host_and_check():
    # Same host, three different checks, one cycle each: not flapping.
    events = unique(
        *cycle_alerts([0], check="cpu"),
        *cycle_alerts([10], check="mem"),
        *cycle_alerts([20], check="lag"),
    )
    assert split_flapping(events) == ([], events)
    # Same host and check, three services: not flapping either.
    events = unique(
        *cycle_alerts([0], service="a"),
        *cycle_alerts([10], service="b"),
        *cycle_alerts([20], service="c"),
    )
    assert split_flapping(events) == ([], events)


def test_other_keys_events_between_the_cycles_do_not_break_a_cycle():
    # db-1 warning / ok pairs have db-2 events in between in the stream.
    flap = cycle_alerts([0, 10, 20], host="db-1")
    other = [alert(2, host="db-2"), alert(12, host="db-2"), alert(22, host="db-2")]
    stream = sorted(flap + other, key=lambda a: a.timestamp)
    sessions, remaining = split_flapping(unique(*stream))
    assert [u.alert for u in sessions[0]] == flap
    assert [u.alert for u in remaining] == other


def test_a_flapping_key_does_not_pull_in_a_quiet_key_of_the_same_service():
    flap = cycle_alerts([0, 10, 20])
    quiet = [alert(3, host="db-2", check="cpu", severity="error")]
    stream = sorted(flap + quiet, key=lambda a: a.timestamp)
    sessions, remaining = split_flapping(unique(*stream))
    assert len(sessions) == 1
    assert {u.alert.key for u in sessions[0]} == {("db", "db-1", "replication_lag")}
    assert [u.alert for u in remaining] == quiet


def test_remaining_keeps_the_original_order_of_non_flapping_events():
    flap = cycle_alerts([0, 10, 20], host="db-1")
    a = alert(1, service="web", host="web-1", check="cpu", severity="error")
    b = alert(4, service="api", host="api-1", check="http", severity="info")
    c = alert(12, host="db-2", check="cpu", severity="ok")
    stream = sorted(flap + [a, b, c], key=lambda x: x.timestamp)
    _, remaining = split_flapping(unique(*stream))
    assert [u.alert for u in remaining] == [a, b, c]


def test_remaining_order_is_the_input_order_even_if_input_is_not_time_sorted():
    flap = cycle_alerts([0, 10, 20])
    late = alert(50, host="db-2", check="cpu", severity="error")
    early = alert(1, host="db-3", check="cpu", severity="error")
    stream = [late] + flap + [early]  # deliberately not in timestamp order
    _, remaining = split_flapping(unique(*stream))
    assert [u.alert for u in remaining] == [late, early]


def test_flapping_session_events_are_in_time_order_even_if_input_is_not():
    flap = cycle_alerts([0, 10, 20])
    shuffled = [flap[3], flap[0], flap[5], flap[1], flap[4], flap[2]]
    sessions, remaining = split_flapping(unique(*shuffled))
    assert [u.alert for u in sessions[0]] == flap
    assert remaining == []


def test_events_with_equal_timestamps_keep_input_order_when_pairing_cycles():
    # open and ok share a timestamp; input order decides, so it is a cycle.
    stream = []
    for start in (0, 10, 20):
        stream.append(alert(start))
        stream.append(alert(start, severity="ok", message="back"))
    sessions, remaining = split_flapping(unique(*stream))
    assert [u.alert for u in sessions[0]] == stream
    assert remaining == []


def test_two_flapping_keys_give_two_sessions_ordered_by_first_event():
    first = cycle_alerts([1, 11, 21], host="db-2")
    second = cycle_alerts([0, 10, 20], host="db-1")
    stream = sorted(first + second, key=lambda a: a.timestamp)
    sessions, remaining = split_flapping(unique(*stream))
    assert remaining == []
    assert [s[0].alert.host for s in sessions] == ["db-1", "db-2"]


def test_split_flapping_is_deterministic_and_does_not_mutate_its_input():
    events = unique(*cycle_alerts([0, 10, 20]), alert(3, host="db-2", severity="error"))
    snapshot = list(events)
    first = split_flapping(events)
    second = split_flapping(events)
    assert first == second
    assert events == snapshot


def test_flapping_and_remaining_partition_the_input():
    flap = cycle_alerts([0, 10, 20])
    others = [alert(3, host="db-2", severity="error"), alert(40, host="db-3")]
    stream = sorted(flap + others, key=lambda a: a.timestamp)
    events = unique(*stream)
    sessions, remaining = split_flapping(events)
    session_events = [u for session in sessions for u in session]
    assert len(session_events) + len(remaining) == len(events)
    assert sorted(map(id, session_events + remaining)) == sorted(map(id, events))


# --- REQ-08 acceptance, at build_groups level and through severity.score ------


def test_req08_three_cycles_every_five_minutes_give_one_flapping_incident():
    stream = [
        alert(0),
        alert(5, severity="ok"),
        alert(10),
        alert(15, severity="ok"),
        alert(20),
        alert(25, severity="ok"),
    ]
    groups = build_groups(stream)
    assert len(groups) == 1
    group = groups[0]
    assert group.flapping is True
    assert group.alert_count == 6
    assert group.unique_alert_count == 6
    assert group.status == "resolved"
    assert group.hosts == ("db-1",)
    assert group.checks == ("replication_lag",)
    assert group.first_seen == BASE and group.last_seen == BASE + timedelta(minutes=25)
    assert group.id == "INC-0001"
    incident = score(group)
    assert incident.flapping is True
    assert incident.status == "resolved"
    assert incident.severity == "SEV4"
    assert incident.severity_reason == (
        "low: warning alerts on 1 host of db (db-1) (flapping)"
    )


def test_req08_severity_follows_req04_for_a_flapping_incident():
    groups = build_groups(cycle_alerts([0, 10, 20], severity="critical"))
    assert len(groups) == 1 and groups[0].flapping
    incident = score(groups[0])
    assert incident.severity == "SEV2"
    assert incident.severity_reason == (
        "critical: critical alerts on 1 host of db (db-1) (flapping)"
    )


def test_req08_two_cycles_are_not_flapping_and_are_grouped_by_req03():
    stream = [
        alert(0),
        alert(5, severity="ok"),
        alert(10),
        alert(15, severity="ok"),
    ]
    groups = build_groups(stream)
    assert len(groups) == 1  # every step is within G = 10 min
    assert groups[0].flapping is False
    assert groups[0].alert_count == 4
    assert groups[0].status == "resolved"
    assert score(groups[0]).severity_reason == "low: warning alerts on 1 host of db (db-1)"


def test_req08_two_cycles_far_apart_follow_the_gap_rule_not_flapping():
    # 2 cycles 30 min apart: 25 min between the ok at 5 and the open at 30 > G.
    stream = cycle_alerts([0, 30])
    groups = build_groups(stream)
    assert [g.flapping for g in groups] == [False, False]
    assert [g.alert_count for g in groups] == [2, 2]


def test_req08_sixty_one_minute_gap_between_second_and_third_cycle_is_not_flapping():
    # cycles at 0 and 10 (ends 15); the third opens 61 minutes later (at 76).
    stream = cycle_alerts([0, 10]) + cycle_alerts([76])
    groups = build_groups(stream)
    assert all(g.flapping is False for g in groups)
    # REQ-03 on all six events: first four are one group, the last pair another.
    assert [g.alert_count for g in groups] == [4, 2]
    assert [score(g).severity_reason.endswith("(flapping)") for g in groups] == [
        False,
        False,
    ]


def test_req08_sixty_minute_gap_between_second_and_third_cycle_is_still_flapping():
    stream = cycle_alerts([0, 10]) + cycle_alerts([75])
    groups = build_groups(stream)
    assert len(groups) == 1
    assert groups[0].flapping is True
    assert groups[0].alert_count == 6
    assert groups[0].status == "resolved"


def test_req08_flapping_key_and_same_service_alert_on_another_host_are_two_incidents():
    flap = cycle_alerts([0, 10, 20], host="db-1")
    other = alert(7, host="db-2", check="cpu", severity="error")
    stream = sorted(flap + [other], key=lambda a: a.timestamp)
    groups = build_groups(stream)
    assert len(groups) == 2
    flapping_groups = [g for g in groups if g.flapping]
    normal_groups = [g for g in groups if not g.flapping]
    assert len(flapping_groups) == 1 and len(normal_groups) == 1
    assert flapping_groups[0].hosts == ("db-1",)
    assert flapping_groups[0].alert_count == 6
    assert normal_groups[0].hosts == ("db-2",)
    assert normal_groups[0].alert_count == 1
    assert normal_groups[0].status == "open"
    assert [g.id for g in groups] == ["INC-0001", "INC-0002"]
    incidents = {g.hosts: score(g) for g in groups}
    assert incidents[("db-1",)].severity_reason.endswith("(flapping)")
    assert incidents[("db-2",)].flapping is False
    assert incidents[("db-2",)].severity_reason == "error: error alerts on 1 host of db (db-2)"


def test_req08_four_cycles_ending_in_an_open_event_give_one_open_flapping_incident():
    stream = cycle_alerts([0, 10, 20, 30]) + [alert(40)]
    groups = build_groups(stream)
    assert len(groups) == 1
    group = groups[0]
    assert group.flapping is True
    assert group.status == "open"
    assert group.alert_count == 9
    incident = score(group)
    assert incident.status == "open"
    assert incident.flapping is True
    assert incident.severity_reason == "low: warning alerts on 1 host of db (db-1) (flapping)"


# --- integration with grouping: REQ-03 interaction ---------------------------


def test_no_event_appears_in_both_a_flapping_and_a_normal_group():
    flap = cycle_alerts([0, 10, 20], host="db-1")
    others = [
        alert(2, host="db-2", check="cpu", severity="error"),
        alert(11, host="db-2", check="cpu", severity="ok"),
        alert(3, service="web", host="web-1", check="cpu", severity="critical"),
        alert(40, host="db-3", check="mem", severity="info"),
    ]
    stream = sorted(flap + others, key=lambda a: a.timestamp)
    groups = build_groups(stream)
    flapping_events = [e for g in groups if g.flapping for e in g.alerts]
    normal_events = [e for g in groups if not g.flapping for e in g.alerts]
    assert flapping_events and normal_events
    assert not set(flapping_events) & set(normal_events)
    assert len(set(normal_events)) == len(normal_events)
    all_events = flapping_events + normal_events
    assert len(all_events) == len(set(all_events))
    assert {e.alert for e in flapping_events} == set(flap)
    # every input event is in exactly one group here (the ok at 11 attaches to
    # the db-2/cpu open event at 2, 9 minutes earlier)
    assert {e.alert for e in all_events} == set(stream)


def test_flapping_events_do_not_bridge_the_gap_of_a_normal_group():
    # db-2 opens at 0 and 12 (12 min > G apart). Flapping db-1 events at 5 and
    # 10 would bridge them if they stayed in normal grouping; they must not.
    flap = cycle_alerts([5, 15, 25], host="db-1")
    stream = sorted(
        flap
        + [
            alert(0, host="db-2", check="cpu", severity="error"),
            alert(12, host="db-2", check="cpu", severity="error", message="again"),
        ],
        key=lambda a: a.timestamp,
    )
    groups = build_groups(stream)
    normal = [g for g in groups if not g.flapping]
    assert len(normal) == 2
    assert [g.alert_count for g in normal] == [1, 1]
    assert len([g for g in groups if g.flapping]) == 1


def test_flapping_group_contains_ok_events_but_a_leading_ok_inside_the_window_too():
    # ok at 0 is an orphan on its own, but it is within 60 min of the cycles,
    # so it belongs to the session.
    stream = [alert(0, severity="ok")] + cycle_alerts([5, 15, 25])
    groups = build_groups(stream)
    assert len(groups) == 1 and groups[0].flapping
    assert groups[0].alert_count == 7
    assert groups[0].first_seen == BASE


def test_orphan_ok_outside_the_window_is_not_pulled_into_the_flapping_group():
    # ok at 0, then the cycles start 61 minutes later: the ok is a plain orphan.
    stream = [alert(0, severity="ok")] + cycle_alerts([61, 71, 81])
    groups = build_groups(stream)
    assert len(groups) == 1 and groups[0].flapping
    assert groups[0].alert_count == 6
    assert groups[0].first_seen == BASE + timedelta(minutes=61)


def test_two_flapping_keys_of_one_service_are_two_flapping_incidents():
    stream = sorted(
        cycle_alerts([0, 10, 20], host="db-1") + cycle_alerts([1, 11, 21], host="db-2"),
        key=lambda a: a.timestamp,
    )
    groups = build_groups(stream)
    assert [g.flapping for g in groups] == [True, True]
    assert [g.hosts for g in groups] == [("db-1",), ("db-2",)]
    assert [g.id for g in groups] == ["INC-0001", "INC-0002"]


def test_the_same_key_flapping_in_two_sessions_gives_two_incidents():
    stream = cycle_alerts([0, 10, 20]) + cycle_alerts([86, 96, 106])
    groups = build_groups(stream)
    assert [g.flapping for g in groups] == [True, True]
    assert [g.alert_count for g in groups] == [6, 6]
    assert [g.first_seen for g in groups] == [
        BASE,
        BASE + timedelta(minutes=86),
    ]


def test_exact_duplicates_in_a_flapping_session_count_in_alert_count_only():
    raw = [alert(0), alert(0)] + cycle_alerts([0, 10, 20])[1:]
    groups = build_groups(raw)
    assert len(groups) == 1 and groups[0].flapping
    assert groups[0].alert_count == 7
    assert groups[0].unique_alert_count == 6
    assert groups[0].duplicate_count == 1


def test_duplicated_opens_never_turn_two_cycles_into_a_flapping_incident():
    raw = [alert(0)] * 3 + [alert(5, severity="ok")] + [alert(10)] * 3
    raw += [alert(15, severity="ok")]
    groups = build_groups(raw)
    assert all(g.flapping is False for g in groups)
    assert sum(g.alert_count for g in groups) == 8


def test_flapping_incident_sorts_among_normal_incidents_by_first_seen():
    stream = sorted(
        cycle_alerts([10, 20, 30], service="db")
        + [alert(0, service="web", host="web-1", check="cpu", severity="critical")],
        key=lambda a: a.timestamp,
    )
    groups = build_groups(stream)
    assert [(g.id, g.service, g.flapping) for g in groups] == [
        ("INC-0001", "web", False),
        ("INC-0002", "db", True),
    ]


def test_building_groups_with_flapping_twice_gives_identical_results():
    def stream():
        return sorted(
            cycle_alerts([0, 10, 20])
            + [alert(7, host="db-2", check="cpu", severity="error")],
            key=lambda a: a.timestamp,
        )

    assert build_groups(stream()) == build_groups(stream())
