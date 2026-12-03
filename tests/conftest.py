"""Shared fixtures for the API and CLI tests.

The dataset is hand-written and inline (never data/alerts.jsonl). Expected
incidents, in id order (first_seen, service, smallest key):

    INC-0001 api       09:00  error x1 on api-1                     SEV3
    INC-0002 auth      09:30  critical x1 on auth-1                 SEV2
    INC-0003 web       10:00  critical on web-1 (x2), web-2, web-3  SEV1
    INC-0004 payments  11:00  critical on pay-1, pay-2              SEV2
    INC-0005 db        12:00  warning/ok x3 on db-1 (flapping)      SEV4 resolved
    INC-0006 web       14:00  warning x1 on web-9                   SEV4

List order (severity, first_seen, id): 0003, 0002, 0004, 0001, 0005, 0006.
"""

import json

import pytest

FIXTURE_LIST_ORDER = [
    "INC-0003",
    "INC-0002",
    "INC-0004",
    "INC-0001",
    "INC-0005",
    "INC-0006",
]

LIST_FIELDS = {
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
}


def row(hhmm, service, host, check, severity, message="m"):
    return {
        "timestamp": f"2026-11-30T{hhmm}:00Z",
        "service": service,
        "host": host,
        "check": check,
        "severity": severity,
        "message": message,
    }


def fixture_rows():
    """The dataset above, deliberately not in chronological order."""
    rows = [
        row("10:04", "web", "web-3", "http_5xx_rate", "critical", "5xx spike"),
        row("10:00", "web", "web-1", "http_5xx_rate", "critical", "5xx spike"),
        row("10:00", "web", "web-1", "http_5xx_rate", "critical", "5xx spike"),
        row("10:02", "web", "web-2", "http_5xx_rate", "critical", "5xx spike"),
        row("11:01", "payments", "pay-2", "latency_p99", "critical", "slow"),
        row("11:00", "payments", "pay-1", "latency_p99", "critical", "slow"),
        row("09:30", "auth", "auth-1", "login_failures", "critical", "locked"),
        row("09:00", "api", "api-1", "cpu", "error", "cpu high"),
        row("14:00", "web", "web-9", "disk_usage", "warning", "disk 85%"),
    ]
    for i, severity in enumerate(["warning", "ok"] * 3):
        rows.append(row(f"12:{5 * i:02d}", "db", "db-1", "replication_lag", severity))
    return rows


def write_jsonl(path, rows, extra_lines=()):
    lines = [json.dumps(r) for r in rows] + list(extra_lines)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


@pytest.fixture
def alerts_file(tmp_path):
    return write_jsonl(tmp_path / "alerts.jsonl", fixture_rows())
