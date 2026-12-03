"""Tests for incident_triage.api (REQ-05, HTTP side).

TestClient on `create_app(svc)` with the inline fixture dataset from conftest.py,
template mode (env without ANTHROPIC_API_KEY). No server, key or network.
"""

import ast
from pathlib import Path

import pytest
from conftest import FIXTURE_LIST_ORDER, LIST_FIELDS
from fastapi.testclient import TestClient

from incident_triage import api, cli, service
from incident_triage.service import load_service

FIXTURE_A_SUMMARY = (
    "[SEV1] web: 3 alerts on 3 hosts (http_5xx_rate) from 10:00 to 10:04 UTC. "
    "Reason: critical-multi-host: critical alerts on 3 hosts of web "
    "(web-1, web-2, web-3). Status: open."
)


@pytest.fixture
def client(alerts_file):
    svc = load_service(alerts_file, {})
    return TestClient(api.create_app(svc))


def ids(response):
    return [item["id"] for item in response.json()]


# --- GET /incidents ---------------------------------------------------------


def test_list_returns_200_with_array_sorted_by_severity_first_seen_id(client):
    response = client.get("/incidents")
    assert response.status_code == 200
    assert isinstance(response.json(), list)
    # severity ascending, then first_seen, then id (not plain id order)
    assert ids(response) == FIXTURE_LIST_ORDER


def test_list_items_have_every_incident_field_except_alerts(client):
    items = client.get("/incidents").json()
    assert items
    for item in items:
        assert set(item) == LIST_FIELDS
        assert "alerts" not in item


def test_list_item_values_for_the_sev1_incident(client):
    item = client.get("/incidents").json()[0]
    assert item == {
        "id": "INC-0003",
        "service": "web",
        "hosts": ["web-1", "web-2", "web-3"],
        "checks": ["http_5xx_rate"],
        "first_seen": "2026-11-30T10:00:00Z",
        "last_seen": "2026-11-30T10:04:00Z",
        "alert_count": 4,
        "unique_alert_count": 3,
        "duplicate_count": 1,
        "severity": "SEV1",
        "severity_reason": (
            "critical-multi-host: critical alerts on 3 hosts of web "
            "(web-1, web-2, web-3)"
        ),
        "status": "open",
        "flapping": False,
        "summary": FIXTURE_A_SUMMARY,
    }


def test_list_includes_the_flapping_incident_resolved(client):
    by_id = {i["id"]: i for i in client.get("/incidents").json()}
    db = by_id["INC-0005"]
    assert db["flapping"] is True
    assert db["status"] == "resolved"
    assert db["alert_count"] == 6
    assert db["severity_reason"].endswith("(flapping)")


# --- filters ----------------------------------------------------------------


def test_severity_filter_returns_only_that_severity(client):
    response = client.get("/incidents", params={"severity": "SEV1"})
    assert response.status_code == 200
    assert ids(response) == ["INC-0003"]
    assert all(i["severity"] == "SEV1" for i in response.json())


def test_severity_filter_keeps_list_order(client):
    response = client.get("/incidents?severity=SEV2")
    assert ids(response) == ["INC-0002", "INC-0004"]
    assert all(i["severity"] == "SEV2" for i in response.json())


def test_service_filter_is_exact_match(client):
    response = client.get("/incidents", params={"service": "web"})
    assert response.status_code == 200
    assert ids(response) == ["INC-0003", "INC-0006"]
    assert client.get("/incidents", params={"service": "we"}).json() == []
    assert client.get("/incidents", params={"service": "WEB"}).json() == []


def test_severity_and_service_filters_combine_with_and(client):
    response = client.get("/incidents", params={"severity": "SEV4", "service": "web"})
    assert response.status_code == 200
    assert ids(response) == ["INC-0006"]
    # SEV4 matches db too and service web matches the SEV1 incident too
    assert all(i["severity"] == "SEV4" and i["service"] == "web" for i in response.json())
    assert client.get("/incidents?severity=SEV1&service=db").json() == []


def test_sev9_gives_422(client):
    assert client.get("/incidents", params={"severity": "SEV9"}).status_code == 422


def test_lowercase_sev1_gives_422(client):
    assert client.get("/incidents", params={"severity": "sev1"}).status_code == 422


def test_empty_severity_gives_422(client):
    assert client.get("/incidents", params={"severity": ""}).status_code == 422


def test_unknown_service_gives_200_empty_array(client):
    response = client.get("/incidents", params={"service": "does-not-exist"})
    assert response.status_code == 200
    assert response.json() == []


# --- GET /incidents/{id} ------------------------------------------------------


def test_show_returns_200_with_alerts_sorted_and_counted(client):
    response = client.get("/incidents/INC-0003")
    assert response.status_code == 200
    body = response.json()
    assert set(body) == LIST_FIELDS | {"alerts"}
    timestamps = [a["timestamp"] for a in body["alerts"]]
    assert timestamps == sorted(timestamps)
    assert timestamps == [
        "2026-11-30T10:00:00Z",
        "2026-11-30T10:02:00Z",
        "2026-11-30T10:04:00Z",
    ]
    assert all(
        set(a) == {"timestamp", "service", "host", "check", "severity", "message", "count"}
        for a in body["alerts"]
    )
    # the duplicated web-1 line shows once with count 2
    assert [(a["host"], a["count"]) for a in body["alerts"]] == [
        ("web-1", 2),
        ("web-2", 1),
        ("web-3", 1),
    ]
    assert body["alert_count"] == 4
    assert body["unique_alert_count"] == 3


def test_show_has_the_same_list_fields_as_the_list_route(client):
    listed = {i["id"]: i for i in client.get("/incidents").json()}
    for incident_id, item in listed.items():
        body = client.get(f"/incidents/{incident_id}").json()
        assert {k: v for k, v in body.items() if k != "alerts"} == item


def test_show_flapping_incident_keeps_ok_events_in_order(client):
    body = client.get("/incidents/INC-0005").json()
    assert [a["severity"] for a in body["alerts"]] == ["warning", "ok"] * 3
    assert body["flapping"] is True


def test_unknown_id_gives_404_with_json_detail(client):
    response = client.get("/incidents/INC-9999")
    assert response.status_code == 404
    assert response.headers["content-type"].startswith("application/json")
    assert response.json() == {"detail": "incident not found: INC-9999"}


def test_a_known_id_is_never_404_and_unknown_is_never_200(client):
    assert client.get("/incidents/INC-0001").status_code == 200
    assert client.get("/incidents/INC-0007").status_code == 404
    assert client.get("/incidents/inc-0001").status_code == 404


# --- boundary: api and cli import only service, hold no logic ----------------


def package_imports(module):
    tree = ast.parse(Path(module.__file__).read_text(encoding="utf-8"))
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
    return imported


def test_api_imports_only_the_service_module():
    assert package_imports(api) == {"service"}


def test_cli_imports_only_service_and_api():
    assert package_imports(cli) == {"service", "api"}


@pytest.mark.parametrize("module", [api, cli])
def test_api_and_cli_hold_no_sort_or_filter_logic(module):
    tree = ast.parse(Path(module.__file__).read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            func = node.func
            name = func.id if isinstance(func, ast.Name) else getattr(func, "attr", "")
            assert name not in {"sorted", "sort", "filter", "build_incidents"}
            assert name not in {"filter_incidents", "sort_incidents", "find_incident"}


def test_service_is_the_facade_the_api_wraps():
    assert service.TriageService is api.TriageService
