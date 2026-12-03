"""Tests for incident_triage.service (REQ-02 show output, REQ-05 core, REQ-06 wiring).

Inline hand-written fixtures only (never data/alerts.jsonl). `env` is always an
injected dict and clients are always stubs: no key and no network are needed.
"""

import ast
import dataclasses
import json
import os
import re
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

from incident_triage import ingest, service, summary
from incident_triage.ingest import Alert
from incident_triage.service import (
    TriageService,
    build_incidents,
    filter_incidents,
    find_incident,
    incident_to_dict,
    load_service,
    resolve_alerts_path,
    sort_incidents,
)
from incident_triage.summary import Summarizer, template_summary

UTC = timezone.utc
FAKE_KEY = "sk-ant-FAKE-test-key-0123456789"
TS_FORMAT = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z")

LIST_FIELDS = [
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
    "summary",
]
ALERT_FIELDS = ["timestamp", "service", "host", "check", "severity", "message"]


def ts(hhmm, sec=0):
    hour, minute = (int(p) for p in hhmm.split(":"))
    return datetime(2026, 11, 30, hour, minute, sec, tzinfo=UTC)


def alert(
    hhmm="10:00",
    service="web",
    host="web-1",
    check="http_5xx_rate",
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


def alert_line(a):
    return json.dumps(
        {
            "timestamp": a.timestamp.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "service": a.service,
            "host": a.host,
            "check": a.check,
            "severity": a.severity,
            "message": a.message,
        }
    )


def write_alerts(tmp_path, alerts, extra_lines=(), name="alerts.jsonl"):
    path = tmp_path / name
    lines = [alert_line(a) for a in alerts] + list(extra_lines)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def mixed_alerts():
    """Several incidents: SEV1, SEV2 x2, SEV3 x2, and a flapping SEV4."""
    alerts = [
        # web: critical on 3 hosts -> SEV1
        alert("10:00", "web", "web-1"),
        alert("10:02", "web", "web-2"),
        alert("10:04", "web", "web-3"),
        # payments: critical on 2 hosts -> SEV2, later first_seen
        alert("11:00", "payments", "pay-1"),
        alert("11:01", "payments", "pay-2"),
        # auth: critical on 1 host -> SEV2, earlier first_seen
        alert("09:30", "auth", "auth-1"),
        # api and cache: one error each at the same time -> SEV3
        alert("09:00", "api", "api-1", "cpu", "error"),
        alert("09:00", "cache", "cache-1", "cpu", "error"),
    ]
    # db: warning/ok x3 on one key every 5 min -> flapping SEV4
    for i, sev in enumerate(["warning", "ok"] * 3):
        alerts.append(
            alert(f"12:{5 * i:02d}", "db", "db-1", "replication_lag", sev)
        )
    return alerts


def mixed_incidents():
    return build_incidents(mixed_alerts())


class StubClient:
    """Anthropic-like stub: records calls and returns fixed text."""

    def __init__(self, text="LLM says hello", delay=0.0):
        self.text = text
        self.delay = delay
        self.calls = []
        self.messages = SimpleNamespace(create=self._create)

    def _create(self, **kwargs):
        self.calls.append(kwargs)
        if self.delay:
            time.sleep(self.delay)
        return SimpleNamespace(content=[SimpleNamespace(type="text", text=self.text)])


class StubFactory:
    def __init__(self, client):
        self.client = client
        self.calls = []

    def __call__(self, **kwargs):
        self.calls.append(kwargs)
        return self.client


def make_service(alerts=None, summarizer=None, rejected=0):
    return TriageService(
        build_incidents(alerts if alerts is not None else mixed_alerts()),
        summarizer or Summarizer(env={}),
        rejected,
    )


# --- build_incidents -------------------------------------------------------


def test_build_incidents_assigns_ids_and_severity_end_to_end():
    incidents = build_incidents(
        [
            alert("10:00", "web", "web-1"),
            alert("10:02", "web", "web-2"),
            alert("10:04", "web", "web-3"),
            alert("09:00", "api", "api-1", "cpu", "error"),
        ]
    )
    assert [i.id for i in incidents] == ["INC-0001", "INC-0002"]
    by_service = {i.service: i for i in incidents}
    assert by_service["api"].id == "INC-0001"
    assert by_service["api"].severity == "SEV3"
    assert by_service["web"].severity == "SEV1"
    assert by_service["web"].severity_reason == (
        "critical-multi-host: critical alerts on 3 hosts of web (web-1, web-2, web-3)"
    )


def test_build_incidents_flapping_end_to_end_reason_and_status():
    sequence = ["warning", "ok"] * 3
    alerts = [
        alert(f"10:{5 * i:02d}", "db", "db-1", "replication_lag", sev)
        for i, sev in enumerate(sequence)
    ]
    (incident,) = build_incidents(alerts)
    assert incident.flapping is True
    assert incident.status == "resolved"
    assert incident.alert_count == 6
    assert incident.severity == "SEV4"
    assert incident.severity_reason == (
        "low: warning alerts on 1 host of db (db-1) (flapping)"
    )
    assert incident.severity_reason.endswith(" (flapping)")


def test_build_incidents_flapping_ending_open_is_open_and_separate():
    alerts = []
    for i in range(4):
        alerts.append(alert(f"10:{10 * i:02d}", "db", "db-1", "lag", "warning"))
        alerts.append(alert(f"10:{10 * i + 5:02d}", "db", "db-1", "lag", "ok"))
    alerts.append(alert("11:10", "db", "db-1", "lag", "warning"))  # 4 cycles + open
    alerts.append(alert("10:03", "db", "db-2", "cpu", "error"))  # same service
    incidents = build_incidents(alerts)
    flapping = [i for i in incidents if i.flapping]
    normal = [i for i in incidents if not i.flapping]
    assert len(flapping) == 1 and len(normal) == 1
    assert flapping[0].status == "open"
    assert normal[0].hosts == ("db-2",)


# --- sort_incidents --------------------------------------------------------


def test_sort_incidents_severity_then_first_seen_then_id():
    ordered = sort_incidents(mixed_incidents())
    summary_view = [(i.severity, i.service) for i in ordered]
    assert summary_view == [
        ("SEV1", "web"),
        ("SEV2", "auth"),  # first_seen 09:30 before payments 11:00
        ("SEV2", "payments"),
        ("SEV3", "api"),  # same first_seen, id order (api before cache)
        ("SEV3", "cache"),
        ("SEV4", "db"),
    ]


def test_sort_incidents_severity_ascending_not_descending():
    ordered = sort_incidents(mixed_incidents())
    assert ordered[0].severity == "SEV1"
    assert ordered[-1].severity == "SEV4"
    assert [i.severity for i in ordered] == sorted(i.severity for i in ordered)


def test_sort_incidents_first_seen_ascending_within_severity():
    ordered = sort_incidents(mixed_incidents())
    sev2 = [i for i in ordered if i.severity == "SEV2"]
    assert [i.first_seen for i in sev2] == sorted(i.first_seen for i in sev2)
    assert sev2[0].first_seen < sev2[1].first_seen


def test_sort_incidents_id_breaks_ties_ascending():
    base = build_incidents([alert("10:00", "web", "web-1", "cpu", "error")])[0]
    low = dataclasses.replace(base, id="INC-0001")
    high = dataclasses.replace(base, id="INC-0002")
    assert [i.id for i in sort_incidents([high, low])] == ["INC-0001", "INC-0002"]
    assert [i.id for i in sort_incidents([low, high])] == ["INC-0001", "INC-0002"]


def test_sort_incidents_first_seen_beats_id_within_the_same_severity():
    base = build_incidents([alert("10:00", "web", "web-1", "cpu", "error")])[0]
    # the higher id has the earlier first_seen, so id order and time order differ
    later = dataclasses.replace(base, id="INC-0001", first_seen=ts("10:05"))
    earlier = dataclasses.replace(base, id="INC-0002", first_seen=ts("10:00"))
    assert [i.id for i in sort_incidents([later, earlier])] == ["INC-0002", "INC-0001"]
    assert [i.id for i in sort_incidents([earlier, later])] == ["INC-0002", "INC-0001"]


def test_sort_incidents_does_not_mutate_input():
    incidents = mixed_incidents()
    before = list(incidents)
    sort_incidents(incidents)
    assert incidents == before


# --- filter_incidents / find_incident --------------------------------------


def test_filter_by_severity_only():
    result = filter_incidents(mixed_incidents(), severity="SEV2")
    assert {i.service for i in result} == {"auth", "payments"}
    assert all(i.severity == "SEV2" for i in result)


def test_filter_by_service_only_is_exact_match():
    incidents = mixed_incidents()
    assert [i.service for i in filter_incidents(incidents, service="web")] == ["web"]
    assert filter_incidents(incidents, service="we") == []
    assert filter_incidents(incidents, service="WEB") == []
    assert filter_incidents(incidents, service="web-api") == []


def test_filter_combines_with_and_not_or():
    incidents = mixed_incidents()
    both = filter_incidents(incidents, severity="SEV2", service="auth")
    assert [i.service for i in both] == ["auth"]
    # severity matches the web incident, the service matches payments: AND gives none
    assert filter_incidents(incidents, severity="SEV1", service="payments") == []


def test_filter_unknown_service_gives_empty_list():
    assert filter_incidents(mixed_incidents(), service="does-not-exist") == []


def test_filter_without_arguments_keeps_everything_in_order():
    incidents = mixed_incidents()
    assert filter_incidents(incidents) == incidents


def test_find_incident_returns_incident_or_none():
    incidents = mixed_incidents()
    found = find_incident(incidents, "INC-0002")
    assert found is not None and found.id == "INC-0002"
    assert find_incident(incidents, "INC-9999") is None
    assert find_incident(incidents, "inc-0002") is None
    assert find_incident([], "INC-0001") is None


# --- incident_to_dict ------------------------------------------------------


def web_incident():
    return build_incidents(
        [
            alert("10:00", "web", "web-1"),
            alert("10:02", "web", "web-2"),
            alert("10:04", "web", "web-3"),
        ]
    )[0]


def test_list_form_has_every_field_except_alerts():
    data = incident_to_dict(web_incident(), "sum", include_alerts=False)
    assert "alerts" not in data
    assert list(data) == LIST_FIELDS
    assert data["summary"] == "sum"
    assert data["id"] == "INC-0001"
    assert data["service"] == "web"
    assert data["hosts"] == ["web-1", "web-2", "web-3"]
    assert data["checks"] == ["http_5xx_rate"]
    assert data["alert_count"] == 3
    assert data["unique_alert_count"] == 3
    assert data["duplicate_count"] == 0
    assert data["severity"] == "SEV1"
    assert data["status"] == "open"
    assert data["flapping"] is False
    assert isinstance(data["hosts"], list) and isinstance(data["checks"], list)


def test_timestamps_use_the_z_format():
    incident = web_incident()
    data = incident_to_dict(incident, "s", include_alerts=True)
    assert data["first_seen"] == "2026-11-30T10:00:00Z"
    assert data["last_seen"] == "2026-11-30T10:04:00Z"
    assert TS_FORMAT.fullmatch(data["first_seen"])
    assert TS_FORMAT.fullmatch(data["last_seen"])
    for item in data["alerts"]:
        assert TS_FORMAT.fullmatch(item["timestamp"])
    assert data["alerts"][0]["timestamp"] == "2026-11-30T10:00:00Z"


def test_show_form_has_alerts_with_six_fields_and_count():
    data = incident_to_dict(web_incident(), "s", include_alerts=True)
    assert list(data) == LIST_FIELDS + ["alerts"]
    assert len(data["alerts"]) == 3
    for item in data["alerts"]:
        assert list(item) == ALERT_FIELDS + ["count"]
        assert item["count"] == 1
    assert data["alerts"][1] == {
        "timestamp": "2026-11-30T10:02:00Z",
        "service": "web",
        "host": "web-2",
        "check": "http_5xx_rate",
        "severity": "critical",
        "message": "m",
        "count": 1,
    }


def test_show_form_alerts_are_sorted_by_timestamp():
    incident = web_incident()
    shuffled = dataclasses.replace(incident, alerts=tuple(reversed(incident.alerts)))
    data = incident_to_dict(shuffled, "s", include_alerts=True)
    stamps = [a["timestamp"] for a in data["alerts"]]
    assert stamps == sorted(stamps)
    assert stamps[0] == "2026-11-30T10:00:00Z"
    assert stamps[-1] == "2026-11-30T10:04:00Z"


def test_show_form_same_alert_four_times_appears_once_with_count_four():
    (incident,) = build_incidents([alert("10:00", message="boom")] * 4)
    assert incident.alert_count == 4
    assert incident.unique_alert_count == 1
    assert incident.duplicate_count == 3
    data = incident_to_dict(incident, "s", include_alerts=True)
    assert data["alert_count"] == 4
    assert data["unique_alert_count"] == 1
    assert data["duplicate_count"] == 3
    assert len(data["alerts"]) == 1
    assert data["alerts"][0]["count"] == 4
    assert data["alerts"][0]["message"] == "boom"


def test_show_form_keeps_ok_events_as_alerts():
    sequence = ["warning", "ok"] * 3
    alerts = [
        alert(f"10:{5 * i:02d}", "db", "db-1", "lag", sev)
        for i, sev in enumerate(sequence)
    ]
    (incident,) = build_incidents(alerts)
    data = incident_to_dict(incident, "s", include_alerts=True)
    assert [a["severity"] for a in data["alerts"]] == sequence
    assert data["flapping"] is True


def test_dict_is_json_serializable():
    data = incident_to_dict(web_incident(), "s", include_alerts=True)
    assert json.loads(json.dumps(data)) == data


# --- TriageService: list / get ---------------------------------------------


def test_list_incidents_is_sorted_and_without_alerts():
    items = make_service().list_incidents()
    assert [(i["severity"], i["service"]) for i in items] == [
        ("SEV1", "web"),
        ("SEV2", "auth"),
        ("SEV2", "payments"),
        ("SEV3", "api"),
        ("SEV3", "cache"),
        ("SEV4", "db"),
    ]
    for item in items:
        assert "alerts" not in item
        assert list(item) == LIST_FIELDS


def test_list_incidents_filters_use_and_and_exact_service():
    svc = make_service()
    assert [i["service"] for i in svc.list_incidents(severity="SEV2")] == [
        "auth",
        "payments",
    ]
    assert [i["id"] for i in svc.list_incidents(service="web")] == [
        find_id(svc, "web")
    ]
    assert svc.list_incidents(severity="SEV1", service="payments") == []
    assert svc.list_incidents(service="does-not-exist") == []
    only = svc.list_incidents(severity="SEV2", service="payments")
    assert [(i["severity"], i["service"]) for i in only] == [("SEV2", "payments")]


def find_id(svc, service):
    (item,) = svc.list_incidents(service=service)
    return item["id"]


def test_get_incident_returns_show_form_or_none():
    svc = make_service()
    web_id = find_id(svc, "web")
    data = svc.get_incident(web_id)
    assert data is not None
    assert data["id"] == web_id
    assert list(data) == LIST_FIELDS + ["alerts"]
    assert [a["host"] for a in data["alerts"]] == ["web-1", "web-2", "web-3"]
    assert svc.get_incident("INC-9999") is None


def test_get_incident_shows_dedup_count():
    svc = make_service([alert("10:00", message="boom")] * 4)
    data = svc.get_incident("INC-0001")
    assert data["alert_count"] == 4
    assert [a["count"] for a in data["alerts"]] == [4]


def test_list_and_get_agree_on_list_fields():
    svc = make_service()
    for item in svc.list_incidents():
        shown = svc.get_incident(item["id"])
        assert {k: v for k, v in shown.items() if k != "alerts"} == item


# --- summaries (REQ-06 wiring) ---------------------------------------------


def test_template_mode_summary_equals_template_summary_and_factory_unused():
    client = StubClient()
    factory = StubFactory(client)
    svc = make_service(summarizer=Summarizer(client_factory=factory, env={}))
    incidents = sort_incidents(mixed_incidents())
    items = svc.list_incidents()
    assert [i["summary"] for i in items] == [template_summary(i) for i in incidents]
    assert svc.get_incident("INC-0001")["summary"] == template_summary(
        find_incident(incidents, "INC-0001")
    )
    assert factory.calls == []
    assert client.calls == []


def test_summaries_are_filled_and_within_limits():
    for item in make_service().list_incidents():
        assert item["summary"]
        assert len(item["summary"]) <= 400
        assert "\n" not in item["summary"]


def test_llm_summaries_are_cached_across_list_and_get():
    client = StubClient(text="LLM says hello")
    factory = StubFactory(client)
    env = {"ANTHROPIC_API_KEY": FAKE_KEY}
    svc = make_service(summarizer=Summarizer(client_factory=factory, env=env))
    first = svc.list_incidents()
    assert len(client.calls) == len(first) == 6
    assert all(i["summary"] == "LLM says hello" for i in first)
    svc.list_incidents()
    svc.list_incidents(severity="SEV2")
    shown = svc.get_incident(first[0]["id"])
    assert shown["summary"] == "LLM says hello"
    assert len(client.calls) == 6  # cached: no further LLM calls
    assert len(factory.calls) == 1  # one client, one Summarizer


def test_filtered_list_only_summarizes_listed_incidents():
    client = StubClient()
    env = {"ANTHROPIC_API_KEY": FAKE_KEY}
    svc = make_service(
        summarizer=Summarizer(client_factory=StubFactory(client), env=env)
    )
    svc.list_incidents(severity="SEV1")
    assert len(client.calls) == 1


def test_concurrent_cache_miss_calls_the_llm_once_per_incident():
    client = StubClient(delay=0.05)
    env = {"ANTHROPIC_API_KEY": FAKE_KEY}
    svc = make_service(
        [alert("10:00", "web", "web-1")],
        Summarizer(client_factory=StubFactory(client), env=env),
    )
    results = []
    barrier = threading.Barrier(8)

    def worker():
        barrier.wait()
        results.append(svc.get_incident("INC-0001")["summary"])

    threads = [threading.Thread(target=worker) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert results == ["LLM says hello"] * 8
    assert len(client.calls) == 1


# --- load_service ----------------------------------------------------------


def test_load_service_builds_from_file_in_template_mode(tmp_path):
    path = write_alerts(tmp_path, mixed_alerts())
    svc = load_service(path, {})
    assert isinstance(svc, TriageService)
    assert svc.rejected == 0
    items = svc.list_incidents()
    assert len(items) == 6
    assert items[0]["severity"] == "SEV1"
    flapping = [i for i in items if i["flapping"]]
    assert len(flapping) == 1
    assert flapping[0]["severity_reason"].endswith(" (flapping)")
    assert flapping[0]["status"] == "resolved"
    assert flapping[0]["summary"].endswith("Flapping.")


def test_load_service_exposes_rejected_count(tmp_path):
    bad = [
        "{not json",
        json.dumps({"timestamp": "2026-11-30T10:00:00Z", "service": "web"}),
        json.dumps(
            {
                "timestamp": "2026-11-30 10:00:00",
                "service": "web",
                "host": "web-1",
                "check": "cpu",
                "severity": "critical",
                "message": "",
            }
        ),
        "",
    ]
    path = write_alerts(tmp_path, [alert("10:00")], extra_lines=bad)
    svc = load_service(path, {})
    assert svc.rejected == 3  # the blank line is not counted
    assert len(svc.list_incidents()) == 1


def test_load_service_missing_path_raises_file_not_found(tmp_path):
    with pytest.raises(FileNotFoundError):
        load_service(tmp_path / "nope.jsonl", {})


def test_load_service_directory_path_raises_oserror(tmp_path):
    with pytest.raises(OSError):
        load_service(tmp_path, {})


@pytest.mark.skipif(
    not hasattr(os, "geteuid") or os.geteuid() == 0,
    reason="file permissions are not enforced for root",
)
def test_load_service_unreadable_path_raises_oserror(tmp_path):
    path = write_alerts(tmp_path, [alert("10:00")])
    path.chmod(0)
    try:
        with pytest.raises(PermissionError):
            load_service(path, {})
    finally:
        path.chmod(0o600)


def test_load_service_accepts_str_path(tmp_path):
    path = write_alerts(tmp_path, [alert("10:00")])
    assert len(load_service(str(path), {}).list_incidents()) == 1


def test_load_service_passes_env_to_the_summarizer(tmp_path, monkeypatch):
    path = write_alerts(tmp_path, [alert("10:00")])
    client = StubClient(text="from llm")
    factory = StubFactory(client)
    monkeypatch.setattr(summary, "_default_client_factory", factory)

    with_key = load_service(path, {"ANTHROPIC_API_KEY": FAKE_KEY})
    assert with_key.list_incidents()[0]["summary"] == "from llm"
    assert len(client.calls) == 1
    assert factory.calls[0]["api_key"] == FAKE_KEY

    client.calls.clear()
    factory.calls.clear()
    forced = load_service(
        path, {"ANTHROPIC_API_KEY": FAKE_KEY, "INCIDENT_TRIAGE_SUMMARY": "template"}
    )
    assert forced.list_incidents()[0]["summary"].startswith("[SEV2] web: ")
    no_key = load_service(path, {})
    assert no_key.list_incidents()[0]["summary"].startswith("[SEV2] web: ")
    assert client.calls == [] and factory.calls == []


def test_load_service_uses_one_summarizer_for_all_calls(tmp_path, monkeypatch):
    path = write_alerts(tmp_path, mixed_alerts())
    client = StubClient()
    factory = StubFactory(client)
    monkeypatch.setattr(summary, "_default_client_factory", factory)
    svc = load_service(path, {"ANTHROPIC_API_KEY": FAKE_KEY})
    svc.list_incidents()
    svc.list_incidents()
    svc.get_incident("INC-0001")
    assert len(factory.calls) == 1
    assert len(client.calls) == 6


def test_template_mode_is_deterministic_across_loads(tmp_path):
    path = write_alerts(tmp_path, mixed_alerts())
    first = load_service(path, {}).list_incidents()
    second = load_service(path, {}).list_incidents()
    assert first == second
    assert json.dumps(first, sort_keys=True) == json.dumps(second, sort_keys=True)
    one = load_service(path, {}).get_incident("INC-0001")
    two = load_service(path, {}).get_incident("INC-0001")
    assert one == two


def test_api_and_cli_data_come_from_the_same_function(tmp_path):
    path = write_alerts(tmp_path, mixed_alerts())
    svc = load_service(path, {})
    assert json.dumps(svc.list_incidents(severity="SEV2")) == json.dumps(
        svc.list_incidents(severity="SEV2")
    )


# --- re-export and module boundaries ---------------------------------------


def test_service_reexports_resolve_alerts_path():
    assert service.resolve_alerts_path is ingest.resolve_alerts_path
    assert resolve_alerts_path("x.jsonl", {}) == Path("x.jsonl")
    assert resolve_alerts_path(None, {"INCIDENT_TRIAGE_ALERTS": "e.jsonl"}) == Path(
        "e.jsonl"
    )


def service_source():
    return Path(service.__file__).read_text(encoding="utf-8")


def test_service_imports_only_allowed_package_modules():
    tree = ast.parse(service_source())
    imported = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module:
            if node.module == "incident_triage":
                imported.update(a.name for a in node.names)
            elif node.module.startswith("incident_triage."):
                imported.add(node.module.split(".")[1])
        elif isinstance(node, ast.Import):
            for a in node.names:
                if a.name.startswith("incident_triage."):
                    imported.add(a.name.split(".")[1])
    assert imported <= {"ingest", "flapping", "grouping", "severity", "summary"}
    assert imported  # sanity: the pattern above did find the imports


def test_service_does_not_read_the_environment():
    tree = ast.parse(service_source())
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            assert "os" not in [a.name for a in node.names]
        if isinstance(node, ast.ImportFrom):
            assert node.module != "os"
        if isinstance(node, ast.Attribute):
            assert node.attr not in {"environ", "getenv"}
