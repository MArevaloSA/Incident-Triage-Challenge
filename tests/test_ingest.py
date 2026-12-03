"""Tests for incident_triage.ingest (REQ-01). Hand-written fixtures only."""

import ast
import dataclasses
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from incident_triage import ingest
from incident_triage.ingest import (
    Alert,
    IngestResult,
    UniqueAlert,
    format_ts,
    load_alerts,
    plural,
    resolve_alerts_path,
)

UTC = timezone.utc


def line(
    timestamp="2026-11-30T10:00:00Z",
    service="web",
    host="web-1",
    check="cpu",
    severity="critical",
    message="m",
    **extra,
):
    data = {
        "timestamp": timestamp,
        "service": service,
        "host": host,
        "check": check,
        "severity": severity,
        "message": message,
    }
    data.update(extra)
    return json.dumps(data)


def write(tmp_path, lines, name="alerts.jsonl"):
    path = tmp_path / name
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


# --- REQ-01 criterion 1: 3 valid lines, tz-aware UTC -------------------------


def test_three_valid_lines_give_three_utc_alerts(tmp_path):
    path = write(
        tmp_path,
        [
            line("2026-11-30T10:00:00Z", host="web-1"),
            line("2026-11-30T10:01:00Z", host="web-2"),
            line("2026-11-30T10:02:00Z", host="web-3"),
        ],
    )
    result = load_alerts(path)
    assert isinstance(result, IngestResult)
    assert len(result.alerts) == 3
    assert result.rejected == 0
    for alert in result.alerts:
        assert alert.timestamp.tzinfo is not None
        assert alert.timestamp.utcoffset() == timedelta(0)
    assert result.alerts[0].timestamp == datetime(2026, 11, 30, 10, 0, 0, tzinfo=UTC)
    assert result.alerts[0].host == "web-1"


def test_load_alerts_accepts_str_and_path(tmp_path):
    path = write(tmp_path, [line()])
    assert len(load_alerts(str(path)).alerts) == 1
    assert len(load_alerts(path).alerts) == 1


def test_offset_timestamp_is_converted_to_utc(tmp_path):
    path = write(tmp_path, [line("2026-11-30T12:00:00+02:00")])
    (alert,) = load_alerts(path).alerts
    assert alert.timestamp == datetime(2026, 11, 30, 10, 0, 0, tzinfo=UTC)
    assert alert.timestamp.utcoffset() == timedelta(0)
    assert format_ts(alert.timestamp) == "2026-11-30T10:00:00Z"


def test_negative_offset_timestamp_is_converted_to_utc(tmp_path):
    path = write(tmp_path, [line("2026-11-30T23:30:00-05:00")])
    (alert,) = load_alerts(path).alerts
    assert alert.timestamp == datetime(2026, 12, 1, 4, 30, 0, tzinfo=UTC)


def test_zero_offset_is_accepted(tmp_path):
    path = write(tmp_path, [line("2026-11-30T10:00:00+00:00")])
    (alert,) = load_alerts(path).alerts
    assert alert.timestamp == datetime(2026, 11, 30, 10, 0, 0, tzinfo=UTC)


# --- REQ-01 criterion 2: 5-line mixed file ----------------------------------


def test_mixed_file_gives_one_alert_and_four_rejected(tmp_path):
    missing_host = json.loads(line())
    del missing_host["host"]
    path = write(
        tmp_path,
        [
            line(),  # the only valid one
            "{not json",  # malformed JSON
            json.dumps(missing_host),  # no host
            line(severity="fatal"),  # unknown severity
            line(timestamp="2026-11-30 10:00:00"),  # naive timestamp
        ],
    )
    result = load_alerts(path)
    assert len(result.alerts) == 1
    assert result.rejected == 4


# --- Timestamp strictness (leader answer, option A) -------------------------


@pytest.mark.parametrize(
    "raw",
    [
        "2026-11-30T10:00:00.123Z",  # fractional seconds
        "2026-11-30T10:00:00.123+02:00",  # fractional seconds with offset
        "2026-11-30T10:00Z",  # minute precision
        "2026-11-30 10:00:00Z",  # space instead of T
        "2026-11-30 10:00:00",  # naive, space (REQ-01 criterion 2)
        "2026-11-30T10:00:00",  # naive, T
        "20261130T100000Z",  # basic format
        "2026-11-30T10:00:00+0200",  # offset without colon
        "2026-11-30T10:00:00+02",  # hour-only offset
        "2026-11-30T10:00:00z",  # lowercase z
        "2026-11-30t10:00:00Z",  # lowercase t
        "2026-11-30T10:00:00Z\n",  # trailing newline (fullmatch, not $)
        " 2026-11-30T10:00:00Z",  # leading space
        "2026-11-30T10:00:00 Z",  # inner space
        "",  # empty
        "2026-13-30T10:00:00Z",  # month 13
        "2026-11-31T10:00:00Z",  # day out of range for month
        "2026-11-30T25:00:00Z",  # hour 25
        "2026-01-01T24:00:00Z",  # hour 24 (fromisoformat would roll to next day)
        "2026-11-30T24:00:00+02:00",  # hour 24 with offset
        "2026-11-30T10:00:00+02:00:00",  # extra offset seconds (fullmatch, not match)
        "2026-11-30T10:60:00Z",  # minute 60
        "2026-11-30T10:00:60Z",  # second 60
        "2026-11-30T10:00:00+24:00",  # offset out of range
        "2026-11-30T10:00:00+02:60",  # offset minutes out of range
        "0001-01-01T00:00:00+02:00",  # converts to before year 1 (overflow)
        "٢٠٢٦-11-30T10:00:00Z",  # non-ASCII digits
    ],
)
def test_rejected_timestamp_forms_are_counted_not_raised(tmp_path, raw):
    path = write(tmp_path, [line(timestamp=raw)])
    result = load_alerts(path)
    assert result.alerts == []
    assert result.rejected == 1


def test_rejects_fractional_seconds(tmp_path):
    result = load_alerts(write(tmp_path, [line("2026-11-30T10:00:00.5Z")]))
    assert (len(result.alerts), result.rejected) == (0, 1)


def test_rejects_minute_precision(tmp_path):
    result = load_alerts(write(tmp_path, [line("2026-11-30T10:00Z")]))
    assert (len(result.alerts), result.rejected) == (0, 1)


def test_rejects_space_instead_of_t(tmp_path):
    result = load_alerts(write(tmp_path, [line("2026-11-30 10:00:00Z")]))
    assert (len(result.alerts), result.rejected) == (0, 1)


def test_rejects_basic_format(tmp_path):
    result = load_alerts(write(tmp_path, [line("20261130T100000Z")]))
    assert (len(result.alerts), result.rejected) == (0, 1)


def test_rejects_offset_without_colon(tmp_path):
    lines = [line("2026-11-30T10:00:00+0200"), line("2026-11-30T10:00:00+02")]
    result = load_alerts(write(tmp_path, lines))
    assert (len(result.alerts), result.rejected) == (0, 2)


def test_rejects_lowercase_z_and_t(tmp_path):
    lines = [line("2026-11-30T10:00:00z"), line("2026-11-30t10:00:00Z")]
    result = load_alerts(write(tmp_path, lines))
    assert (len(result.alerts), result.rejected) == (0, 2)


def test_rejects_timestamp_without_timezone(tmp_path):
    result = load_alerts(write(tmp_path, [line("2026-11-30T10:00:00")]))
    assert (len(result.alerts), result.rejected) == (0, 1)


def test_rejects_out_of_range_month_hour_and_offset(tmp_path):
    lines = [
        line("2026-13-01T10:00:00Z"),
        line("2026-11-30T25:00:00Z"),
        line("2026-11-30T10:00:00+24:00"),
    ]
    result = load_alerts(write(tmp_path, lines))
    assert (len(result.alerts), result.rejected) == (0, 3)


# --- Field validation -------------------------------------------------------


def test_extra_fields_are_ignored(tmp_path):
    path = write(tmp_path, [line(extra_field="x", another=5)])
    result = load_alerts(path)
    assert len(result.alerts) == 1
    assert result.rejected == 0
    assert not hasattr(result.alerts[0], "extra_field")


@pytest.mark.parametrize("field", ["service", "host", "check"])
def test_empty_service_host_check_are_invalid(tmp_path, field):
    path = write(tmp_path, [line(**{field: ""})])
    result = load_alerts(path)
    assert result.alerts == []
    assert result.rejected == 1


def test_empty_message_is_valid(tmp_path):
    result = load_alerts(write(tmp_path, [line(message="")]))
    assert len(result.alerts) == 1
    assert result.alerts[0].message == ""


@pytest.mark.parametrize(
    "field", ["timestamp", "service", "host", "check", "severity", "message"]
)
@pytest.mark.parametrize("bad", [5, None, True, ["a"], {"a": 1}, 1.5])
def test_non_string_fields_are_invalid(tmp_path, field, bad):
    path = write(tmp_path, [line(**{field: bad})])
    result = load_alerts(path)
    assert result.alerts == []
    assert result.rejected == 1


@pytest.mark.parametrize(
    "field", ["timestamp", "service", "host", "check", "severity", "message"]
)
def test_each_missing_field_is_invalid(tmp_path, field):
    data = json.loads(line())
    del data[field]
    result = load_alerts(write(tmp_path, [json.dumps(data)]))
    assert result.alerts == []
    assert result.rejected == 1


@pytest.mark.parametrize("severity", ["critical", "error", "warning", "info", "ok"])
def test_every_allowed_severity_is_accepted(tmp_path, severity):
    result = load_alerts(write(tmp_path, [line(severity=severity)]))
    assert len(result.alerts) == 1
    assert result.alerts[0].severity == severity


@pytest.mark.parametrize("severity", ["fatal", "CRITICAL", "Warning", "", "ok "])
def test_unknown_or_miscased_severity_is_invalid(tmp_path, severity):
    result = load_alerts(write(tmp_path, [line(severity=severity)]))
    assert result.alerts == []
    assert result.rejected == 1


@pytest.mark.parametrize("text", ["[]", "123", '"str"', "null", "true", "[1, 2]"])
def test_non_object_json_is_invalid(tmp_path, text):
    result = load_alerts(write(tmp_path, [text]))
    assert result.alerts == []
    assert result.rejected == 1


def test_deeply_nested_json_is_counted_not_raised(tmp_path):
    deep = "[" * 100000 + "]" * 100000
    result = load_alerts(write(tmp_path, [deep, line()]))
    assert len(result.alerts) == 1
    assert result.rejected == 1


@pytest.mark.parametrize("field", ["message", "service", "host", "check"])
def test_lone_surrogate_escape_is_counted_not_raised(tmp_path, field):
    # json.dumps escapes the lone surrogate as the JSON text \ud800.
    bad = line(**{field: "x\ud800y"})
    assert "\\ud800" in bad
    result = load_alerts(write(tmp_path, [bad, line()]))
    assert len(result.alerts) == 1
    assert result.rejected == 1


def test_literal_lone_surrogate_escape_in_message_is_rejected(tmp_path):
    raw = (
        '{"timestamp":"2026-11-30T10:00:00Z","service":"web","host":"web-1",'
        '"check":"cpu","severity":"critical","message":"\\ud800"}'
    )
    result = load_alerts(write(tmp_path, [raw]))
    assert result.alerts == []
    assert result.rejected == 1


def test_valid_surrogate_pair_escape_is_accepted(tmp_path):
    raw = line(message="ok \U0001f600")  # default ensure_ascii: escaped pair
    assert "\\ud83d" in raw
    result = load_alerts(write(tmp_path, [raw]))
    assert result.rejected == 0
    assert result.alerts[0].message == "ok \U0001f600"
    result.alerts[0].message.encode("utf-8")


def test_invalid_utf8_line_is_counted_not_raised(tmp_path):
    path = tmp_path / "alerts.jsonl"
    path.write_bytes(line().encode() + b"\n" + b"\xff\xfe\x00bad\n" + line().encode() + b"\n")
    result = load_alerts(path)
    assert len(result.alerts) == 2
    assert result.rejected == 1


# --- REQ-01 criterion 4: ordering -------------------------------------------


def test_out_of_order_lines_come_back_ascending(tmp_path):
    path = write(
        tmp_path,
        [
            line("2026-11-30T10:05:00Z", host="c"),
            line("2026-11-30T10:00:00Z", host="a"),
            line("2026-11-30T10:02:00Z", host="b"),
        ],
    )
    result = load_alerts(path)
    assert [a.host for a in result.alerts] == ["a", "b", "c"]
    stamps = [a.timestamp for a in result.alerts]
    assert stamps == sorted(stamps)


def test_ties_keep_file_order(tmp_path):
    path = write(
        tmp_path,
        [
            line("2026-11-30T10:00:00Z", host="z"),
            line("2026-11-30T09:00:00Z", host="early"),
            line("2026-11-30T10:00:00Z", host="m"),
            line("2026-11-30T10:00:00Z", host="a"),
        ],
    )
    result = load_alerts(path)
    assert [a.host for a in result.alerts] == ["early", "z", "m", "a"]


def test_ties_across_different_offsets_keep_file_order(tmp_path):
    path = write(
        tmp_path,
        [
            line("2026-11-30T12:00:00+02:00", host="first"),
            line("2026-11-30T10:00:00Z", host="second"),
        ],
    )
    result = load_alerts(path)
    assert [a.host for a in result.alerts] == ["first", "second"]


# --- REQ-01 criterion 5: blank lines ----------------------------------------


def test_blank_lines_are_ignored_and_not_counted(tmp_path):
    path = tmp_path / "alerts.jsonl"
    path.write_text(
        "\n" + line() + "\n   \n\t\n" + line(host="web-2") + "\n\n", encoding="utf-8"
    )
    result = load_alerts(path)
    assert len(result.alerts) == 2
    assert result.rejected == 0


def test_crlf_line_endings_are_accepted(tmp_path):
    path = tmp_path / "alerts.jsonl"
    path.write_bytes((line() + "\r\n" + "\r\n" + line(host="web-2") + "\r\n").encode())
    result = load_alerts(path)
    assert len(result.alerts) == 2
    assert result.rejected == 0


def test_empty_file_gives_nothing(tmp_path):
    path = tmp_path / "alerts.jsonl"
    path.write_text("", encoding="utf-8")
    result = load_alerts(path)
    assert result.alerts == []
    assert result.rejected == 0


def test_last_line_without_newline_is_read(tmp_path):
    path = tmp_path / "alerts.jsonl"
    path.write_text(line(), encoding="utf-8")
    assert len(load_alerts(path).alerts) == 1


# --- REQ-01 criterion 6 (library part): missing path ------------------------


def test_missing_path_raises_file_not_found(tmp_path):
    with pytest.raises(FileNotFoundError):
        load_alerts(tmp_path / "does-not-exist.jsonl")


# --- Models -----------------------------------------------------------------


def test_alert_key_and_is_open():
    alert = Alert(
        timestamp=datetime(2026, 11, 30, 10, 0, tzinfo=UTC),
        service="web",
        host="web-1",
        check="cpu",
        severity="warning",
        message="",
    )
    assert alert.key == ("web", "web-1", "cpu")
    assert alert.is_open is True
    resolved = dataclasses.replace(alert, severity="ok")
    assert resolved.is_open is False


def test_alert_has_the_six_fields_and_is_frozen():
    names = [f.name for f in dataclasses.fields(Alert)]
    assert names == ["timestamp", "service", "host", "check", "severity", "message"]
    alert = Alert(datetime(2026, 11, 30, tzinfo=UTC), "s", "h", "c", "info", "")
    with pytest.raises(dataclasses.FrozenInstanceError):
        alert.host = "other"


def test_unique_alert_is_frozen_with_alert_and_count():
    alert = Alert(datetime(2026, 11, 30, tzinfo=UTC), "s", "h", "c", "info", "")
    unique = UniqueAlert(alert, 4)
    assert unique.alert is alert
    assert unique.count == 4
    assert [f.name for f in dataclasses.fields(UniqueAlert)] == ["alert", "count"]
    with pytest.raises(dataclasses.FrozenInstanceError):
        unique.count = 5


def test_ingest_result_is_frozen():
    result = IngestResult(alerts=[], rejected=0)
    with pytest.raises(dataclasses.FrozenInstanceError):
        result.rejected = 1


# --- format_ts --------------------------------------------------------------


def test_format_ts_gives_z_format():
    dt = datetime(2026, 11, 30, 10, 5, 9, tzinfo=UTC)
    assert format_ts(dt) == "2026-11-30T10:05:09Z"


def test_format_ts_drops_microseconds_and_converts_to_utc():
    dt = datetime(2026, 11, 30, 12, 0, 0, 999999, tzinfo=timezone(timedelta(hours=2)))
    assert format_ts(dt) == "2026-11-30T10:00:00Z"


def test_format_ts_pads_small_years():
    assert format_ts(datetime(5, 1, 2, 3, 4, 5, tzinfo=UTC)) == "0005-01-02T03:04:05Z"


def test_format_ts_rejects_naive_datetime():
    with pytest.raises(ValueError):
        format_ts(datetime(2026, 11, 30, 10, 0, 0))


def test_format_ts_round_trips_through_load(tmp_path):
    path = write(tmp_path, [line("2026-11-30T10:00:00+02:00")])
    (alert,) = load_alerts(path).alerts
    assert format_ts(alert.timestamp) == "2026-11-30T08:00:00Z"


# --- plural -----------------------------------------------------------------


def test_plural():
    assert plural(1, "host") == "1 host"
    assert plural(3, "host") == "3 hosts"
    assert plural(1, "alert") == "1 alert"
    assert plural(0, "alert") == "0 alerts"
    assert plural(2, "alert") == "2 alerts"


def test_plural_never_emits_the_s_in_parentheses():
    for n in (0, 1, 2, 10):
        for word in ("host", "alert"):
            assert "(s)" not in plural(n, word)


# --- resolve_alerts_path ----------------------------------------------------


def test_resolve_cli_value_beats_env_and_default():
    env = {"INCIDENT_TRIAGE_ALERTS": "/from/env.jsonl"}
    assert resolve_alerts_path("/from/cli.jsonl", env) == Path("/from/cli.jsonl")


def test_resolve_env_beats_default():
    env = {"INCIDENT_TRIAGE_ALERTS": "/from/env.jsonl"}
    assert resolve_alerts_path(None, env) == Path("/from/env.jsonl")


def test_resolve_default_when_nothing_given():
    assert resolve_alerts_path(None, {}) == Path("data/alerts.jsonl")


def test_resolve_empty_values_count_as_unset():
    assert resolve_alerts_path("", {"INCIDENT_TRIAGE_ALERTS": ""}) == Path(
        "data/alerts.jsonl"
    )
    env = {"INCIDENT_TRIAGE_ALERTS": "/from/env.jsonl"}
    assert resolve_alerts_path("", env) == Path("/from/env.jsonl")


def test_resolve_ignores_the_real_environment(monkeypatch):
    monkeypatch.setenv("INCIDENT_TRIAGE_ALERTS", "/real/env.jsonl")
    assert resolve_alerts_path(None, {}) == Path("data/alerts.jsonl")


# --- Module boundaries ------------------------------------------------------


def _module_tree():
    return ast.parse(Path(ingest.__file__).read_text(encoding="utf-8"))


def test_ingest_imports_only_the_standard_library():
    stdlib = sys.stdlib_module_names
    tree = _module_tree()
    imported = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            assert node.level == 0, "relative import in ingest"
            imported.add((node.module or "").split(".")[0])
    assert imported
    assert imported <= stdlib, imported - stdlib


def test_ingest_does_not_read_the_environment_directly():
    tree = _module_tree()
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute):
            assert node.attr not in {"environ", "getenv", "putenv"}
    source = Path(ingest.__file__).read_text(encoding="utf-8")
    assert "import os" not in source
