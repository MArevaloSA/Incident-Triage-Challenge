"""Tests for incident_triage.grouping (REQ-02, REQ-03). Inline fixtures only."""

import dataclasses
from datetime import datetime, timedelta, timezone

import pytest

from incident_triage import flapping, grouping
from incident_triage.grouping import GROUP_GAP, Group, build_groups, dedupe
from incident_triage.ingest import Alert, UniqueAlert

UTC = timezone.utc


def ts(hhmm, sec=0):
    hour, minute = (int(p) for p in hhmm.split(":"))
    return datetime(2026, 11, 30, hour, minute, sec, tzinfo=UTC)


def alert(
    hhmm="10:00",
    service="web",
    host="web-1",
    check="cpu",
    severity="critical",
    message="m",
    sec=0,
):
    return Alert(
        timestamp=ts(hhmm, sec),
        service=service,
        host=host,
        check=check,
        severity=severity,
        message=message,
    )


# --- constants / model -------------------------------------------------------


def test_group_gap_is_named_constant_of_ten_minutes():
    assert GROUP_GAP == timedelta(minutes=10)


def test_group_flapping_defaults_to_false():
    group = build_groups([alert()])[0]
    assert group.flapping is False
    fields = {f.name: f for f in dataclasses.fields(Group)}
    assert fields["flapping"].default is False


def test_group_is_frozen():
    group = build_groups([alert()])[0]
    with pytest.raises(dataclasses.FrozenInstanceError):
        group.status = "resolved"  # type: ignore[misc]


def test_every_group_built_in_this_task_is_not_flapping():
    alerts = [
        alert("10:00", "web", "web-1", "cpu", "warning"),
        alert("10:05", "web", "web-1", "cpu", "ok"),
        alert("10:10", "web", "web-1", "cpu", "warning"),
        alert("10:15", "web", "web-1", "cpu", "ok"),
        alert("10:20", "web", "web-1", "cpu", "warning"),
        alert("10:25", "web", "web-1", "cpu", "ok"),
        alert("10:00", "db", "db-1", "lag", "error"),
    ]
    groups = build_groups(alerts)
    assert groups
    assert all(g.flapping is False for g in groups)


# --- REQ-02 dedup ------------------------------------------------------------


def test_req02_same_line_four_times_is_one_unique_alert_with_count_four():
    groups = build_groups([alert()] * 4)
    assert len(groups) == 1
    group = groups[0]
    assert group.alert_count == 4
    assert group.unique_alert_count == 1
    assert group.duplicate_count == 3
    assert len(group.alerts) == 1
    assert group.alerts[0].count == 4


def test_req02_dedupe_returns_unique_alerts_with_counts():
    a, b = alert(), alert(host="web-2")
    result = dedupe([a, b, a, a])
    assert result == [UniqueAlert(a, 3), UniqueAlert(b, 1)]


def test_req02_alerts_differing_only_in_message_stay_two_unique():
    result = dedupe([alert(message="one"), alert(message="two")])
    assert [u.count for u in result] == [1, 1]
    assert len(result) == 2


def test_req02_alerts_differing_by_one_second_stay_two_unique():
    result = dedupe([alert(sec=0), alert(sec=1)])
    assert [u.count for u in result] == [1, 1]
    assert len(result) == 2


def test_req02_near_duplicates_land_in_the_same_group():
    groups = build_groups([alert(message="one"), alert(message="two", sec=1)])
    assert len(groups) == 1
    assert groups[0].alert_count == 2
    assert groups[0].unique_alert_count == 2
    assert groups[0].duplicate_count == 0


def test_req02_dedup_distinguishes_every_field():
    base = alert()
    variants = [
        dataclasses.replace(base, service="db"),
        dataclasses.replace(base, host="web-2"),
        dataclasses.replace(base, check="mem"),
        dataclasses.replace(base, severity="error"),
    ]
    assert len(dedupe([base, *variants])) == 5


def test_req02_counts_are_sums_over_unique_alerts():
    alerts = [alert()] * 3 + [alert(host="web-2")] * 2 + [alert(host="web-3")]
    group = build_groups(alerts)[0]
    assert group.alert_count == 6
    assert group.unique_alert_count == 3
    assert group.duplicate_count == 3


# --- REQ-03 grouping ---------------------------------------------------------


def test_req03_three_hosts_in_window_form_one_group_with_sorted_hosts():
    alerts = [
        alert("10:04", host="web-3"),
        alert("10:00", host="web-1"),
        alert("10:02", host="web-2"),
    ]
    groups = build_groups(alerts)
    assert len(groups) == 1
    assert groups[0].hosts == ("web-1", "web-2", "web-3")
    assert groups[0].first_seen == ts("10:00")
    assert groups[0].last_seen == ts("10:04")


def test_req03_exactly_ten_minutes_apart_share_a_group():
    groups = build_groups([alert("10:00"), alert("10:10", host="web-2")])
    assert len(groups) == 1


def test_req03_ten_minutes_one_second_apart_make_two_groups():
    groups = build_groups([alert("10:00"), alert("10:10", host="web-2", sec=1)])
    assert len(groups) == 2


def test_req03_window_slides_with_each_event():
    # 9 min steps: every gap <= G even though the total span is 27 min.
    alerts = [alert(f"10:{m:02d}", host=f"web-{m}") for m in (0, 9, 18, 27)]
    groups = build_groups(alerts)
    assert len(groups) == 1
    assert groups[0].last_seen == ts("10:27")


def test_req03_two_checks_three_minutes_apart_give_one_group_with_sorted_checks():
    alerts = [
        alert("10:03", service="api", host="api-1", check="latency_p99"),
        alert("10:00", service="api", host="api-1", check="http_5xx_rate"),
    ]
    groups = build_groups(alerts)
    assert len(groups) == 1
    assert groups[0].checks == ("http_5xx_rate", "latency_p99")


def test_req03_different_services_at_same_time_give_two_groups():
    groups = build_groups(
        [alert("10:00", service="web", host="web-1"), alert("10:00", service="db", host="db-1")]
    )
    assert len(groups) == 2
    assert {g.service for g in groups} == {"web", "db"}


def test_req03_interleaved_services_are_grouped_independently():
    alerts = [
        alert("10:00", service="web", host="web-1"),
        alert("10:05", service="db", host="db-1"),
        alert("10:09", service="web", host="web-2"),
        alert("10:14", service="db", host="db-2"),
    ]
    groups = build_groups(alerts)
    assert len(groups) == 2
    by_service = {g.service: g for g in groups}
    assert by_service["web"].hosts == ("web-1", "web-2")
    assert by_service["db"].hosts == ("db-1", "db-2")


def test_req03_group_alerts_are_sorted_by_timestamp_and_input_order_is_irrelevant():
    alerts = [alert("10:04", host="web-3"), alert("10:00", host="web-1"), alert("10:02", host="web-2")]
    group = build_groups(alerts)[0]
    stamps = [u.alert.timestamp for u in group.alerts]
    assert stamps == sorted(stamps)


def test_req03_empty_input_gives_no_groups():
    assert build_groups([]) == []


# --- REQ-03 rule 3: ok handling ----------------------------------------------


def test_req03_orphan_ok_creates_no_group_and_is_in_none():
    orphan = alert("10:00", severity="ok")
    assert build_groups([orphan]) == []


def test_req03_orphan_ok_is_in_no_group_and_does_not_change_last_seen():
    alerts = [
        alert("10:00", host="web-1", severity="warning"),
        alert("10:05", host="web-9", severity="ok"),  # key never opened here
    ]
    groups = build_groups(alerts)
    assert len(groups) == 1
    group = groups[0]
    assert group.last_seen == ts("10:00")
    assert all(u.alert.severity != "ok" for u in group.alerts)
    assert group.alert_count == 1
    assert group.status == "open"


def test_req03_orphan_ok_does_not_extend_the_group_window():
    # The ok for web-2 (never opened) at 10:08 is discarded and must not move
    # the window: the 10:17 open is 17 min after 10:00 and starts a new group.
    alerts = [
        alert("10:00", host="web-1", severity="warning"),
        alert("10:08", host="web-2", severity="ok"),
        alert("10:17", host="web-1", severity="warning"),
    ]
    groups = build_groups(alerts)
    assert len(groups) == 2
    assert [g.first_seen for g in groups] == [ts("10:00"), ts("10:17")]


def test_req03_ok_before_any_open_of_the_key_is_orphan_even_if_key_opens_later():
    alerts = [
        alert("10:00", severity="ok"),
        alert("10:02", severity="warning"),
    ]
    groups = build_groups(alerts)
    assert len(groups) == 1
    assert groups[0].first_seen == ts("10:02")
    assert groups[0].alert_count == 1


def test_req03_ok_arriving_after_group_gap_is_discarded():
    # Key is open in the group, but the ok comes 11 min after last_seen.
    alerts = [
        alert("10:00", severity="warning"),
        alert("10:11", severity="ok"),
    ]
    groups = build_groups(alerts)
    assert len(groups) == 1
    group = groups[0]
    assert group.last_seen == ts("10:00")
    assert group.alert_count == 1
    assert group.status == "open"


def test_req03_ok_exactly_at_gap_is_attached():
    groups = build_groups([alert("10:00", severity="warning"), alert("10:10", severity="ok")])
    assert len(groups) == 1
    assert groups[0].last_seen == ts("10:10")
    assert groups[0].status == "resolved"


def test_req03_ok_for_key_not_open_in_group_while_another_key_is_open_is_discarded():
    alerts = [
        alert("10:00", host="web-1", severity="warning"),
        alert("10:03", host="web-2", severity="ok"),
    ]
    groups = build_groups(alerts)
    assert len(groups) == 1
    group = groups[0]
    assert group.hosts == ("web-1",)
    assert group.last_seen == ts("10:00")
    assert group.alert_count == 1
    assert group.status == "open"


def test_req03_ok_does_not_attach_to_an_older_group_of_the_service():
    # First group (10:00) is no longer current when the ok arrives at 10:30.
    alerts = [
        alert("10:00", host="web-1", severity="warning"),
        alert("10:20", host="web-2", severity="warning"),
        alert("10:25", host="web-1", severity="ok"),  # web-1 only open in old group
    ]
    groups = build_groups(alerts)
    assert len(groups) == 2
    first, second = groups
    assert first.alert_count == 1 and first.status == "open"
    assert second.alert_count == 1 and second.hosts == ("web-2",)


def test_req03_attached_ok_extends_window_so_later_open_joins():
    alerts = [
        alert("10:00", severity="warning"),
        alert("10:08", severity="ok"),
        alert("10:17", severity="warning"),
    ]
    groups = build_groups(alerts)
    assert len(groups) == 1
    group = groups[0]
    assert group.first_seen == ts("10:00")
    assert group.last_seen == ts("10:17")
    assert group.status == "open"
    assert group.alert_count == 3


def test_req03_without_the_ok_the_seventeen_minute_open_starts_a_new_group():
    groups = build_groups([alert("10:00", severity="warning"), alert("10:17", severity="warning")])
    assert len(groups) == 2


def test_req03_ok_events_count_in_hosts_checks_and_counts():
    alerts = [
        alert("10:00", host="web-1", check="cpu", severity="warning"),
        alert("10:02", host="web-1", check="cpu", severity="ok"),
    ]
    group = build_groups(alerts)[0]
    assert group.alert_count == 2
    assert group.unique_alert_count == 2
    assert group.last_seen == ts("10:02")


# --- REQ-03 rule 4: status ---------------------------------------------------


def test_req03_status_resolved_when_every_key_ends_with_ok():
    alerts = [
        alert("10:00", host="web-1", severity="critical"),
        alert("10:01", host="web-2", severity="critical"),
        alert("10:03", host="web-1", severity="ok"),
        alert("10:04", host="web-2", severity="ok"),
    ]
    assert build_groups(alerts)[0].status == "resolved"


def test_req03_status_open_when_any_key_last_event_is_open():
    alerts = [
        alert("10:00", host="web-1", severity="critical"),
        alert("10:01", host="web-2", severity="critical"),
        alert("10:03", host="web-1", severity="ok"),
    ]
    assert build_groups(alerts)[0].status == "open"


def test_req03_status_open_when_key_reopens_after_ok():
    alerts = [
        alert("10:00", severity="warning"),
        alert("10:02", severity="ok"),
        alert("10:04", severity="warning"),
    ]
    assert build_groups(alerts)[0].status == "open"


def test_req03_status_open_when_only_opens():
    assert build_groups([alert(severity="info")])[0].status == "open"


# --- determinism and ids -----------------------------------------------------


def _mixed_alerts():
    # The "web" events are out of time order and cross the 10-minute gap.
    return [
        alert("10:40", "web", "web-1", "cpu", "warning"),
        alert("10:00", "web", "web-1", "cpu", "critical"),
        alert("10:00", "web", "web-1", "cpu", "critical"),
        alert("10:02", "web", "web-2", "cpu", "critical"),
        alert("10:01", "db", "db-1", "lag", "warning"),
        alert("10:05", "db", "db-1", "lag", "ok"),
        alert("11:30", "api", "api-1", "http", "error"),
    ]


def test_req03_same_input_twice_gives_identical_ids_and_contents():
    assert build_groups(_mixed_alerts()) == build_groups(_mixed_alerts())


def test_req03_unsorted_input_gives_same_result_as_timestamp_sorted_input():
    unsorted = _mixed_alerts()
    presorted = sorted(unsorted, key=lambda a: a.timestamp)
    assert build_groups(unsorted) == build_groups(presorted)


def test_req03_out_of_order_events_crossing_the_gap_group_as_if_sorted():
    # Input order 10:30, 10:00, 10:05: without a timestamp presort the 10:00
    # event would be seen 30 min after 10:30 and start its own group.
    unsorted = [
        alert("10:30", host="web-1"),
        alert("10:00", host="web-2"),
        alert("10:05", host="web-3"),
    ]
    presorted = sorted(unsorted, key=lambda a: a.timestamp)
    groups = build_groups(unsorted)
    assert groups == build_groups(presorted)
    assert [[u.alert.timestamp for u in g.alerts] for g in groups] == [
        [ts("10:00"), ts("10:05")],
        [ts("10:30")],
    ]


def test_req03_ids_are_sequential_and_ordered_by_first_seen_service_smallest_key():
    alerts = [
        alert("11:30", "api", "api-1", "http", "error"),
        alert("10:00", "web", "web-1", "cpu", "critical"),
        alert("10:00", "db", "db-1", "lag", "warning"),
        alert("10:00", "web", "web-0", "mem", "info"),
    ]
    groups = build_groups(alerts)
    assert [g.id for g in groups] == ["INC-0001", "INC-0002", "INC-0003"]
    # same first_seen: db before web; then api at 11:30
    assert [g.service for g in groups] == ["db", "web", "api"]
    assert [g.first_seen for g in groups] == [ts("10:00"), ts("10:00"), ts("11:30")]


def test_req03_smallest_alert_key_breaks_ties_between_groups_of_one_service(monkeypatch):
    # Two sessions of the same service starting together can only come from the
    # flapping call point; the smallest key must order them.
    a = UniqueAlert(alert("10:00", "web", "web-2", "cpu", "warning"), 1)
    b = UniqueAlert(alert("10:00", "web", "web-1", "mem", "warning"), 1)
    monkeypatch.setattr(flapping, "split_flapping", lambda u: ([[a], [b]], []))
    groups = build_groups([a.alert, b.alert])
    assert [g.hosts for g in groups] == [("web-1",), ("web-2",)]
    assert [g.id for g in groups] == ["INC-0001", "INC-0002"]


def test_req03_group_fields_are_derived_from_all_events():
    alerts = [
        alert("10:00", "web", "web-1", "cpu", "warning"),
        alert("10:02", "web", "web-2", "mem", "error"),
        alert("10:04", "web", "web-1", "cpu", "ok"),
    ]
    group = build_groups(alerts)[0]
    assert group.service == "web"
    assert group.hosts == ("web-1", "web-2")
    assert group.checks == ("cpu", "mem")
    assert group.first_seen == ts("10:00")
    assert group.last_seen == ts("10:04")
    assert group.alert_count == 3
    assert group.unique_alert_count == 3
    assert group.duplicate_count == 0
    assert group.id == "INC-0001"


# --- flapping call point (stub until T-05) -----------------------------------


def test_flapping_stub_returns_no_sessions_and_all_alerts_remaining():
    unique = [UniqueAlert(alert(), 1), UniqueAlert(alert(host="web-2"), 2)]
    sessions, remaining = flapping.split_flapping(unique)
    assert sessions == []
    assert remaining == unique


def test_grouping_calls_split_flapping_with_the_deduplicated_alerts(monkeypatch):
    seen = []

    def spy(unique):
        seen.append(list(unique))
        return [], list(unique)

    monkeypatch.setattr(flapping, "split_flapping", spy)
    build_groups([alert(), alert(), alert(host="web-2")])
    assert seen == [[UniqueAlert(alert(), 2), UniqueAlert(alert(host="web-2"), 1)]]


def test_flapping_session_from_call_point_becomes_one_flapping_group(monkeypatch):
    opens = UniqueAlert(alert("10:00", "db", "db-1", "lag", "warning"), 1)
    closes = UniqueAlert(alert("10:05", "db", "db-1", "lag", "ok"), 1)
    normal = UniqueAlert(alert("10:01", "db", "db-2", "lag", "warning"), 1)

    def fake(unique):
        return [[opens, closes]], [u for u in unique if u not in (opens, closes)]

    monkeypatch.setattr(flapping, "split_flapping", fake)
    groups = build_groups([opens.alert, normal.alert, closes.alert])
    assert len(groups) == 2
    flapping_groups = [g for g in groups if g.flapping]
    normal_groups = [g for g in groups if not g.flapping]
    assert len(flapping_groups) == 1 and len(normal_groups) == 1
    assert flapping_groups[0].alert_count == 2
    assert flapping_groups[0].status == "resolved"
    assert normal_groups[0].hosts == ("db-2",)
    assert [g.id for g in groups] == ["INC-0001", "INC-0002"]


def test_grouping_module_has_no_wall_clock_or_env_access():
    source = open(grouping.__file__, encoding="utf-8").read()
    for forbidden in ("datetime.now", "utcnow", "time.time", "os.environ", "getenv"):
        assert forbidden not in source
