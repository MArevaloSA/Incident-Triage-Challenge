"""Tests for incident_triage.severity (REQ-04). Inline hand-written fixtures only."""

import ast
import dataclasses
from datetime import datetime, timezone
from pathlib import Path

import pytest

from incident_triage import severity
from incident_triage.grouping import Group, build_groups
from incident_triage.ingest import Alert, UniqueAlert
from incident_triage.severity import MULTI_HOST_THRESHOLD, RULES, Incident, score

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
):
    return Alert(
        timestamp=ts(hhmm),
        service=service,
        host=host,
        check=check,
        severity=severity,
        message=message,
    )


def one_group(alerts):
    """Build the groups for `alerts` and assert they form exactly one group."""
    groups = build_groups(alerts)
    assert len(groups) == 1
    return groups[0]


def handmade_group(events, *, flapping=False, service="web", id="INC-0001"):
    """A `Group` built by hand (bypassing grouping) from (alert, count) pairs."""
    uniques = tuple(UniqueAlert(alert=a, count=c) for a, c in events)
    return Group(
        service=service,
        alerts=uniques,
        hosts=tuple(sorted({u.alert.host for u in uniques})),
        checks=tuple(sorted({u.alert.check for u in uniques})),
        first_seen=uniques[0].alert.timestamp,
        last_seen=uniques[-1].alert.timestamp,
        alert_count=sum(u.count for u in uniques),
        unique_alert_count=len(uniques),
        duplicate_count=sum(u.count for u in uniques) - len(uniques),
        status="open",
        id=id,
        flapping=flapping,
    )


def hosts_alerts(severity_name, hosts, service="web", start_minute=0):
    return [
        alert(
            f"10:{start_minute + i:02d}",
            service=service,
            host=h,
            severity=severity_name,
        )
        for i, h in enumerate(hosts)
    ]


# --- constants / table / model ----------------------------------------------


def test_multi_host_threshold_is_named_constant():
    assert MULTI_HOST_THRESHOLD == 3


def test_rules_are_an_ordered_table_matching_the_spec():
    assert isinstance(RULES, tuple)
    assert [(r.code, r.result) for r in RULES] == [
        ("critical-multi-host", "SEV1"),
        ("critical", "SEV2"),
        ("error-multi-host", "SEV2"),
        ("error", "SEV3"),
        ("warning-multi-host", "SEV3"),
        ("low", "SEV4"),
    ]
    multi = [r for r in RULES if r.code.endswith("-multi-host")]
    assert all(r.min_hosts == MULTI_HOST_THRESHOLD for r in multi)


def test_incident_is_frozen_and_has_every_spec_field_except_summary():
    names = {f.name for f in dataclasses.fields(Incident)}
    assert names == {
        "id",
        "service",
        "hosts",
        "checks",
        "first_seen",
        "last_seen",
        "alert_count",
        "unique_alert_count",
        "duplicate_count",
        "severity",
        "severity_reason",
        "status",
        "flapping",
        "alerts",
    }
    assert "summary" not in names
    incident = score(one_group([alert()]))
    with pytest.raises(dataclasses.FrozenInstanceError):
        incident.severity = "SEV1"  # type: ignore[misc]


def test_score_carries_group_fields_through():
    group = one_group(
        [
            alert("10:00", host="web-1", check="cpu", severity="critical"),
            alert("10:00", host="web-1", check="cpu", severity="critical"),
            alert("10:03", host="web-2", check="mem", severity="warning"),
            alert("10:05", host="web-1", check="cpu", severity="ok"),
        ]
    )
    incident = score(group)
    assert incident.id == group.id == "INC-0001"
    assert incident.service == "web"
    assert incident.hosts == ("web-1", "web-2")
    assert incident.checks == ("cpu", "mem")
    assert incident.first_seen == ts("10:00")
    assert incident.last_seen == ts("10:05")
    assert incident.alert_count == 4
    assert incident.unique_alert_count == 3
    assert incident.duplicate_count == 1
    assert incident.status == group.status == "open"
    assert incident.flapping is False
    assert incident.alerts == group.alerts


def test_score_is_deterministic():
    group = one_group(hosts_alerts("error", ["api-2", "api-1", "api-3"], service="api"))
    assert score(group) == score(group)


# --- REQ-04 acceptance criteria ---------------------------------------------


def test_critical_on_3_hosts_is_sev1_critical_multi_host():
    incident = score(one_group(hosts_alerts("critical", ["web-1", "web-2", "web-3"])))
    assert incident.severity == "SEV1"
    assert incident.severity_reason.startswith("critical-multi-host:")


def test_critical_on_2_hosts_is_sev2_critical():
    incident = score(one_group(hosts_alerts("critical", ["web-1", "web-2"])))
    assert incident.severity == "SEV2"
    assert incident.severity_reason.startswith("critical:")


def test_error_on_3_hosts_without_critical_is_sev2_error_multi_host():
    incident = score(one_group(hosts_alerts("error", ["web-1", "web-2", "web-3"])))
    assert incident.severity == "SEV2"
    assert incident.severity_reason.startswith("error-multi-host:")


def test_single_error_is_sev3_error():
    incident = score(one_group([alert(severity="error")]))
    assert incident.severity == "SEV3"
    assert incident.severity_reason.startswith("error:")


def test_warning_on_3_hosts_is_sev3_warning_multi_host():
    incident = score(one_group(hosts_alerts("warning", ["web-1", "web-2", "web-3"])))
    assert incident.severity == "SEV3"
    assert incident.severity_reason.startswith("warning-multi-host:")


def test_warning_on_one_host_plus_info_is_sev4_low():
    incident = score(
        one_group(
            [
                alert("10:00", host="web-1", severity="warning"),
                alert("10:01", host="web-2", severity="info"),
            ]
        )
    )
    assert incident.severity == "SEV4"
    assert incident.severity_reason.startswith("low:")


def test_low_with_warning_and_info_lists_only_warning_hosts():
    incident = score(
        one_group(
            [
                alert("10:00", host="web-1", severity="warning"),
                alert("10:01", host="web-2", severity="info"),
            ]
        )
    )
    assert incident.severity_reason == "low: warning alerts on 1 host of web (web-1)"


def test_only_info_is_sev4_with_info_reason():
    incident = score(
        one_group(
            [
                alert("10:00", service="db", host="db-1", severity="info"),
                alert("10:01", service="db", host="db-2", severity="info"),
            ]
        )
    )
    assert incident.severity == "SEV4"
    assert incident.severity_reason == "low: info alerts on 2 hosts of db (db-1, db-2)"


def test_warning_on_two_hosts_is_still_low():
    incident = score(one_group(hosts_alerts("warning", ["web-1", "web-2"])))
    assert incident.severity == "SEV4"
    assert incident.severity_reason == "low: warning alerts on 2 hosts of web (web-1, web-2)"


def test_critical_repeated_5_times_on_same_host_is_sev2_not_sev1():
    incident = score(one_group([alert("10:00", host="web-1", severity="critical")] * 5))
    assert incident.alert_count == 5
    assert incident.severity == "SEV2"
    assert incident.severity_reason == "critical: critical alerts on 1 host of web (web-1)"


def test_duplicates_on_handmade_group_do_not_add_hosts():
    # Same host with a large count and a distinct message: still 1 host.
    group = handmade_group(
        [
            (alert("10:00", host="web-1", severity="critical", message="a"), 5),
            (alert("10:01", host="web-1", severity="critical", message="b"), 4),
        ]
    )
    incident = score(group)
    assert incident.severity == "SEV2"
    assert incident.severity_reason == "critical: critical alerts on 1 host of web (web-1)"


def test_reason_for_critical_on_three_web_hosts_is_exact():
    incident = score(one_group(hosts_alerts("critical", ["web-1", "web-2", "web-3"])))
    assert incident.severity_reason == (
        "critical-multi-host: critical alerts on 3 hosts of web (web-1, web-2, web-3)"
    )
    assert "3 hosts" in incident.severity_reason
    assert "web" in incident.severity_reason


def test_reason_for_single_error_on_api_1_is_exact():
    incident = score(one_group([alert(service="api", host="api-1", severity="error")]))
    assert incident.severity_reason == "error: error alerts on 1 host of api (api-1)"


def test_reasons_never_contain_host_s_literal():
    groups = [
        one_group([alert(severity="critical")]),
        one_group(hosts_alerts("critical", ["h1", "h2", "h3"])),
        one_group([alert(severity="info")]),
        handmade_group([(alert(severity="warning"), 1)], flapping=True),
    ]
    for group in groups:
        reason = score(group).severity_reason
        assert "host(s)" not in reason
        assert "(s)" not in reason


# --- boundaries and rule order (mutation guards) ----------------------------


@pytest.mark.parametrize(
    "sev,two_code,two_sev,three_code,three_sev",
    [
        ("critical", "critical", "SEV2", "critical-multi-host", "SEV1"),
        ("error", "error", "SEV3", "error-multi-host", "SEV2"),
        ("warning", "low", "SEV4", "warning-multi-host", "SEV3"),
    ],
)
def test_multi_host_boundary_is_at_least_three(
    sev, two_code, two_sev, three_code, three_sev
):
    two = score(one_group(hosts_alerts(sev, ["web-1", "web-2"])))
    assert (two.severity_reason.split(":")[0], two.severity) == (two_code, two_sev)
    three = score(one_group(hosts_alerts(sev, ["web-1", "web-2", "web-3"])))
    assert (three.severity_reason.split(":")[0], three.severity) == (three_code, three_sev)
    four = score(one_group(hosts_alerts(sev, ["web-1", "web-2", "web-3", "web-4"])))
    assert (four.severity_reason.split(":")[0], four.severity) == (three_code, three_sev)
    assert "4 hosts" in four.severity_reason


def test_critical_multi_host_wins_over_error_multi_host():
    incident = score(
        one_group(
            hosts_alerts("critical", ["web-1", "web-2", "web-3"])
            + hosts_alerts("error", ["web-4", "web-5", "web-6"], start_minute=5)
        )
    )
    assert incident.severity == "SEV1"
    assert incident.severity_reason == (
        "critical-multi-host: critical alerts on 3 hosts of web (web-1, web-2, web-3)"
    )


def test_single_critical_wins_over_error_multi_host():
    incident = score(
        one_group(
            [alert("10:00", host="web-1", severity="critical")]
            + hosts_alerts("error", ["web-2", "web-3", "web-4"], start_minute=1)
        )
    )
    assert incident.severity == "SEV2"
    assert incident.severity_reason == "critical: critical alerts on 1 host of web (web-1)"


def test_error_multi_host_wins_over_single_error_and_warning_multi_host():
    incident = score(
        one_group(
            hosts_alerts("error", ["web-1", "web-2", "web-3"])
            + hosts_alerts("warning", ["web-4", "web-5", "web-6"], start_minute=5)
        )
    )
    assert incident.severity == "SEV2"
    assert incident.severity_reason.startswith("error-multi-host:")


def test_single_error_wins_over_warning_multi_host():
    incident = score(
        one_group(
            [alert("10:00", host="web-1", severity="error")]
            + hosts_alerts("warning", ["web-2", "web-3", "web-4"], start_minute=1)
        )
    )
    assert incident.severity == "SEV3"
    assert incident.severity_reason == "error: error alerts on 1 host of web (web-1)"


def test_hosts_are_counted_per_input_severity_not_overall():
    # 3 distinct hosts overall, but only 2 have a critical: not multi-host.
    critical_mixed = score(
        one_group(
            hosts_alerts("critical", ["web-1", "web-2"])
            + hosts_alerts("error", ["web-3"], start_minute=2)
        )
    )
    assert critical_mixed.severity == "SEV2"
    assert critical_mixed.severity_reason == (
        "critical: critical alerts on 2 hosts of web (web-1, web-2)"
    )
    # 2 error hosts + 1 warning host: not error-multi-host.
    error_mixed = score(
        one_group(
            hosts_alerts("error", ["web-1", "web-2"])
            + hosts_alerts("warning", ["web-3"], start_minute=2)
        )
    )
    assert error_mixed.severity == "SEV3"
    assert error_mixed.severity_reason == "error: error alerts on 2 hosts of web (web-1, web-2)"
    # 2 warning hosts + 1 info host: not warning-multi-host.
    warning_mixed = score(
        one_group(
            hosts_alerts("warning", ["web-1", "web-2"])
            + hosts_alerts("info", ["web-3"], start_minute=2)
        )
    )
    assert warning_mixed.severity == "SEV4"


def test_a_host_with_two_severities_counts_for_each_but_only_once_per_severity():
    # web-1 has critical x2 (different checks) and error: critical hosts = 1.
    incident = score(
        one_group(
            [
                alert("10:00", host="web-1", check="cpu", severity="critical"),
                alert("10:01", host="web-1", check="mem", severity="critical"),
                alert("10:02", host="web-1", check="disk", severity="error"),
            ]
        )
    )
    assert incident.severity == "SEV2"
    assert incident.severity_reason == "critical: critical alerts on 1 host of web (web-1)"


def test_reason_host_list_is_sorted():
    group = handmade_group(
        [
            (alert("10:00", host="web-3", severity="critical"), 1),
            (alert("10:01", host="web-1", severity="critical"), 1),
            (alert("10:02", host="web-2", severity="critical"), 1),
        ]
    )
    assert score(group).severity_reason == (
        "critical-multi-host: critical alerts on 3 hosts of web (web-1, web-2, web-3)"
    )


def test_reason_names_the_group_service():
    incident = score(one_group([alert(service="payments-api", host="p-1", severity="error")]))
    assert incident.severity_reason == "error: error alerts on 1 host of payments-api (p-1)"


# --- ok events are ignored --------------------------------------------------


def test_ok_events_do_not_add_hosts_or_raise_severity():
    # Two critical hosts plus an ok on a third host: still 2 hosts -> SEV2.
    group = handmade_group(
        [
            (alert("10:00", host="web-1", severity="critical"), 1),
            (alert("10:01", host="web-2", severity="critical"), 1),
            (alert("10:02", host="web-3", severity="ok"), 1),
        ]
    )
    incident = score(group)
    assert incident.severity == "SEV2"
    assert incident.severity_reason == (
        "critical: critical alerts on 2 hosts of web (web-1, web-2)"
    )


def test_ok_events_do_not_count_toward_alert_hosts_in_a_real_group():
    incident = score(
        one_group(
            [
                alert("10:00", host="web-1", severity="warning"),
                alert("10:02", host="web-1", severity="ok"),
            ]
        )
    )
    assert incident.status == "resolved"
    assert incident.severity == "SEV4"
    assert incident.severity_reason == "low: warning alerts on 1 host of web (web-1)"


# Defensive case only: grouping and flapping never produce a group made of
# `ok` events alone (orphan `ok` events are discarded).
def test_a_group_with_only_ok_events_is_low_info_with_no_hosts():
    group = handmade_group([(alert("10:00", host="web-1", severity="ok"), 1)])
    incident = score(group)
    assert incident.severity == "SEV4"
    assert incident.severity_reason == "low: info alerts on 0 hosts of web ()"


def test_ok_on_a_critical_key_does_not_hide_the_critical():
    incident = score(
        one_group(
            [
                alert("10:00", host="web-1", severity="critical"),
                alert("10:05", host="web-1", severity="ok"),
            ]
        )
    )
    assert incident.severity == "SEV2"
    assert incident.status == "resolved"


# --- flapping suffix --------------------------------------------------------


def test_flapping_group_reason_has_exact_suffix():
    group = handmade_group(
        [
            (alert("10:00", service="db", host="db-1", check="lag", severity="warning"), 1),
            (alert("10:05", service="db", host="db-1", check="lag", severity="ok"), 1),
        ],
        flapping=True,
        service="db",
    )
    incident = score(group)
    assert incident.flapping is True
    assert incident.severity == "SEV4"
    assert incident.severity_reason == "low: warning alerts on 1 host of db (db-1) (flapping)"


def test_flapping_suffix_applies_to_every_rule_and_non_flapping_has_none():
    events = [(alert(f"10:0{i}", host=f"web-{i}", severity="critical"), 1) for i in (1, 2, 3)]
    flapping_reason = score(handmade_group(events, flapping=True)).severity_reason
    assert flapping_reason == (
        "critical-multi-host: critical alerts on 3 hosts of web (web-1, web-2, web-3) (flapping)"
    )
    plain_reason = score(handmade_group(events, flapping=False)).severity_reason
    assert plain_reason == flapping_reason.removesuffix(" (flapping)")
    assert "flapping" not in plain_reason


# --- module boundaries ------------------------------------------------------


def test_severity_imports_only_grouping_and_ingest_from_the_package():
    tree = ast.parse(Path(severity.__file__).read_text(encoding="utf-8"))
    imported = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module)
        elif isinstance(node, ast.Import):
            imported.update(a.name for a in node.names)
    package_modules = {m for m in imported if m.startswith("incident_triage")}
    assert package_modules <= {"incident_triage.grouping", "incident_triage.ingest"}
    for forbidden in ("summary", "service", "api", "cli"):
        assert f"incident_triage.{forbidden}" not in imported


def test_severity_module_has_no_build_sort_filter_or_serialize_functions():
    public = {
        name
        for name, value in vars(severity).items()
        if callable(value) and getattr(value, "__module__", None) == severity.__name__
    }
    assert "score" in public
    for name in public:
        assert not name.startswith(("build", "sort", "filter", "find", "to_dict", "serialize"))
