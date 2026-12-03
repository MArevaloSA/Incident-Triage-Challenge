"""Tests for incident_triage.cli (REQ-05 CLI side, REQ-01 CLI criteria).

`cli.main(argv)` with captured stdout/stderr, an environment without
ANTHROPIC_API_KEY (template mode) and a monkeypatched `uvicorn.run`: no key, no
network and no real server. One subprocess test runs `python -m incident_triage`.
Datasets are the inline fixtures from conftest.py written to tmp_path.
"""

import json
import os
import subprocess
import sys

import pytest
import uvicorn
from conftest import FIXTURE_LIST_ORDER, LIST_FIELDS, fixture_rows, row, write_jsonl
from fastapi.testclient import TestClient

from incident_triage import api, cli, service
from incident_triage.service import load_service

BIDI_OVERRIDE = chr(0x202E)
LINE_SEPARATOR = chr(0x2028)
C1_CONTROL = chr(0x85)

HEADER_WORDS = ["ID", "SEVERITY", "SERVICE", "HOSTS", "ALERTS", "STATUS", "FLAPPING"]


@pytest.fixture(autouse=True)
def template_env(monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("INCIDENT_TRIAGE_ALERTS", raising=False)
    monkeypatch.setenv("INCIDENT_TRIAGE_SUMMARY", "template")


@pytest.fixture
def uvicorn_calls(monkeypatch):
    calls = []

    def fake_run(app, **kwargs):
        calls.append((app, kwargs))

    monkeypatch.setattr(uvicorn, "run", fake_run)
    return calls


def run(capsys, *argv):
    code = cli.main(list(argv))
    captured = capsys.readouterr()
    return code, captured.out, captured.err


def lines_of(text):
    return text.splitlines()


def api_client(path):
    return TestClient(api.create_app(load_service(path, {})))


def has_unsafe_char(text):
    for ch in text:
        code = ord(ch)
        if ch == "\n" or ch == "\t":
            continue
        if code < 0x20 or 0x7F <= code <= 0x9F or code in (0x2028, 0x2029, 0x202E):
            return True
    return False


# --- list: table --------------------------------------------------------------


def test_list_table_has_one_header_then_one_line_per_incident_in_list_order(
    capsys, alerts_file
):
    code, out, err = run(capsys, "list", "--file", str(alerts_file))
    assert code == 0
    assert err == ""
    lines = lines_of(out)
    assert len(lines) == 1 + len(FIXTURE_LIST_ORDER)
    assert lines[0].split()[:7] == HEADER_WORDS
    assert [line.split()[0] for line in lines[1:]] == FIXTURE_LIST_ORDER
    # exactly one header: no other line starts with the header word
    assert sum(1 for line in lines if line.startswith("ID")) == 1


def test_list_table_line_shows_id_severity_service_hosts_alerts_status_flapping_first_seen(
    capsys, alerts_file
):
    _, out, _ = run(capsys, "list", "--file", str(alerts_file))
    cells = {line.split()[0]: line.split() for line in lines_of(out)[1:]}
    assert cells["INC-0003"] == [
        "INC-0003",
        "SEV1",
        "web",
        "3",  # host count
        "4",  # alert_count, duplicates included
        "open",
        "no",
        "2026-11-30T10:00:00Z",
    ]
    assert cells["INC-0005"] == [
        "INC-0005",
        "SEV4",
        "db",
        "1",
        "6",
        "resolved",
        "yes",
        "2026-11-30T12:00:00Z",
    ]
    assert cells["INC-0004"][3] == "2"  # payments has two hosts


def test_list_table_respects_the_severity_filter(capsys, alerts_file):
    code, out, _ = run(capsys, "list", "--severity", "SEV2", "--file", str(alerts_file))
    assert code == 0
    assert [line.split()[0] for line in lines_of(out)[1:]] == ["INC-0002", "INC-0004"]


def test_list_table_respects_severity_and_service_filters(capsys, alerts_file):
    code, out, _ = run(
        capsys,
        "list",
        "--severity",
        "SEV4",
        "--service",
        "web",
        "--file",
        str(alerts_file),
    )
    assert code == 0
    assert [line.split()[0] for line in lines_of(out)[1:]] == ["INC-0006"]


def test_list_with_no_match_prints_only_the_header_and_exits_0(capsys, alerts_file):
    code, out, err = run(
        capsys, "list", "--service", "does-not-exist", "--file", str(alerts_file)
    )
    assert code == 0
    assert err == ""
    lines = lines_of(out)
    assert len(lines) == 1
    assert lines[0].split()[:7] == HEADER_WORDS


def test_list_empty_file_prints_only_the_header(capsys, tmp_path):
    path = tmp_path / "empty.jsonl"
    path.write_text("", encoding="utf-8")
    code, out, err = run(capsys, "list", "--file", str(path))
    assert code == 0
    assert err == ""
    assert len(lines_of(out)) == 1


@pytest.mark.parametrize("bad", ["SEV9", "sev1", "SEV0", ""])
def test_list_rejects_an_invalid_severity_through_argparse(capsys, alerts_file, bad):
    with pytest.raises(SystemExit) as exc:
        cli.main(["list", "--severity", bad, "--file", str(alerts_file)])
    assert exc.value.code == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "invalid choice" in captured.err


def test_no_command_is_a_usage_error(capsys):
    with pytest.raises(SystemExit) as exc:
        cli.main([])
    assert exc.value.code == 2


# --- list --json equals the API ------------------------------------------------


def test_list_severity_sev2_json_equals_the_api_response(capsys, alerts_file):
    code, out, err = run(
        capsys, "list", "--severity", "SEV2", "--json", "--file", str(alerts_file)
    )
    assert code == 0
    assert err == ""
    expected = api_client(alerts_file).get("/incidents", params={"severity": "SEV2"})
    assert expected.status_code == 200
    assert json.loads(out) == expected.json()
    assert [i["id"] for i in json.loads(out)] == ["INC-0002", "INC-0004"]


def test_list_json_unfiltered_equals_the_api_response(capsys, alerts_file):
    code, out, _ = run(capsys, "list", "--json", "--file", str(alerts_file))
    assert code == 0
    expected = api_client(alerts_file).get("/incidents").json()
    assert json.loads(out) == expected
    assert [i["id"] for i in expected] == FIXTURE_LIST_ORDER
    assert all(set(i) == LIST_FIELDS for i in json.loads(out))


def test_list_json_with_both_filters_equals_the_api_response(capsys, alerts_file):
    code, out, _ = run(
        capsys,
        "list",
        "--severity",
        "SEV4",
        "--service",
        "web",
        "--json",
        "--file",
        str(alerts_file),
    )
    assert code == 0
    expected = api_client(alerts_file).get(
        "/incidents", params={"severity": "SEV4", "service": "web"}
    )
    assert json.loads(out) == expected.json()


def test_list_json_with_no_match_prints_an_empty_array(capsys, alerts_file):
    code, out, _ = run(
        capsys, "list", "--service", "nope", "--json", "--file", str(alerts_file)
    )
    assert code == 0
    assert json.loads(out) == []


# --- show ------------------------------------------------------------------------


def test_show_unknown_id_exits_1_with_message_on_stderr(capsys, alerts_file):
    code, out, err = run(capsys, "show", "INC-9999", "--file", str(alerts_file))
    assert code == 1
    assert out == ""
    assert err == "incident not found: INC-9999\n"


def test_show_unknown_id_with_json_flag_also_exits_1(capsys, alerts_file):
    code, out, err = run(capsys, "show", "INC-9999", "--json", "--file", str(alerts_file))
    assert code == 1
    assert out == ""
    assert err == "incident not found: INC-9999\n"


def test_show_json_equals_the_api_response(capsys, alerts_file):
    client = api_client(alerts_file)
    for incident_id in FIXTURE_LIST_ORDER:
        code, out, err = run(
            capsys, "show", incident_id, "--json", "--file", str(alerts_file)
        )
        assert code == 0
        assert err == ""
        assert json.loads(out) == client.get(f"/incidents/{incident_id}").json()


def test_show_text_prints_fields_then_one_line_per_alert_with_count(
    capsys, alerts_file
):
    code, out, err = run(capsys, "show", "INC-0003", "--file", str(alerts_file))
    assert code == 0
    assert err == ""
    lines = lines_of(out)
    text = "\n".join(lines)
    assert "id: INC-0003" in lines
    assert "service: web" in lines
    assert "severity: SEV1" in lines
    assert "status: open" in lines
    assert "flapping: no" in lines
    assert "hosts: web-1, web-2, web-3" in lines
    assert "checks: http_5xx_rate" in lines
    assert "alert_count: 4" in lines
    assert "unique_alert_count: 3" in lines
    assert "duplicate_count: 1" in lines
    assert any(l.startswith("summary: [SEV1] web: 3 alerts on 3 hosts") for l in lines)
    assert any(l.startswith("severity_reason: critical-multi-host:") for l in lines)
    assert "first_seen: 2026-11-30T10:00:00Z" in lines
    assert "last_seen: 2026-11-30T10:04:00Z" in lines
    alert_lines = lines[lines.index("alerts:") + 1 :]
    assert len(alert_lines) == 3
    assert alert_lines[0].split()[:2] == ["2026-11-30T10:00:00Z", "critical"]
    assert "web-1" in alert_lines[0] and "count=2" in alert_lines[0]
    assert "web-2" in alert_lines[1] and "count=1" in alert_lines[1]
    assert "web-3" in alert_lines[2] and "5xx spike" in text


# --- invalid lines and file problems ----------------------------------------------


def invalid_lines():
    return [
        "{not json",
        json.dumps({k: v for k, v in row("10:00", "web", "web-1", "c", "info").items() if k != "host"}),
        json.dumps(row("10:00", "web", "web-1", "c", "fatal")),
        json.dumps({**row("10:00", "web", "web-1", "c", "info"), "timestamp": "2026-11-30 10:00:00"}),
    ]


@pytest.fixture
def file_with_invalid_lines(tmp_path):
    return write_jsonl(
        tmp_path / "mixed.jsonl", fixture_rows(), extra_lines=invalid_lines()
    )


def test_list_reports_skipped_invalid_lines_on_stderr_and_exits_0(
    capsys, file_with_invalid_lines
):
    code, out, err = run(capsys, "list", "--file", str(file_with_invalid_lines))
    assert code == 0
    assert err == "skipped 4 invalid lines\n"
    assert len(lines_of(out)) == 1 + len(FIXTURE_LIST_ORDER)


def test_list_json_reports_skipped_lines_on_stderr_not_stdout(
    capsys, file_with_invalid_lines
):
    code, out, err = run(capsys, "list", "--json", "--file", str(file_with_invalid_lines))
    assert code == 0
    assert err == "skipped 4 invalid lines\n"
    assert isinstance(json.loads(out), list)


def test_show_reports_skipped_invalid_lines_on_stderr_and_exits_0(
    capsys, file_with_invalid_lines
):
    code, out, err = run(capsys, "show", "INC-0001", "--file", str(file_with_invalid_lines))
    assert code == 0
    assert err == "skipped 4 invalid lines\n"
    assert "id: INC-0001" in lines_of(out)


def test_serve_reports_skipped_invalid_lines_and_still_starts_the_server(
    capsys, file_with_invalid_lines, uvicorn_calls
):
    code, out, err = run(capsys, "serve", "--file", str(file_with_invalid_lines))
    assert code == 0
    assert err == "skipped 4 invalid lines\n"
    assert len(uvicorn_calls) == 1


def test_no_skipped_message_when_every_line_is_valid(capsys, alerts_file):
    _, _, err = run(capsys, "list", "--file", str(alerts_file))
    assert "skipped" not in err


def test_skipped_count_uses_the_actual_number(capsys, tmp_path):
    path = write_jsonl(tmp_path / "one.jsonl", fixture_rows(), extra_lines=["oops"])
    _, _, err = run(capsys, "list", "--file", str(path))
    assert err == "skipped 1 invalid lines\n"


def check_one_line_error(code, out, err, path):
    assert code != 0
    assert out == ""
    assert "Traceback" not in err
    assert len(lines_of(err)) == 1
    assert err.endswith("\n")
    assert str(path) in err


@pytest.mark.parametrize("argv", [["list"], ["show", "INC-0001"], ["serve"]])
def test_missing_file_gives_one_stderr_line_naming_the_path(
    capsys, tmp_path, uvicorn_calls, argv
):
    missing = tmp_path / "nope" / "alerts.jsonl"
    code, out, err = run(capsys, *argv, "--file", str(missing))
    check_one_line_error(code, out, err, missing)
    assert code == 2


def test_serve_with_a_missing_file_never_starts_uvicorn(
    capsys, tmp_path, uvicorn_calls
):
    code, _, _ = run(capsys, "serve", "--file", str(tmp_path / "missing.jsonl"))
    assert code != 0
    assert uvicorn_calls == []


@pytest.mark.parametrize("argv", [["list"], ["show", "INC-0001"], ["serve"]])
def test_a_directory_as_the_file_gives_one_stderr_line_and_exit_2(
    capsys, tmp_path, uvicorn_calls, argv
):
    code, out, err = run(capsys, *argv, "--file", str(tmp_path))
    check_one_line_error(code, out, err, tmp_path)
    assert code == 2
    assert uvicorn_calls == []


@pytest.mark.skipif(
    hasattr(os, "geteuid") and os.geteuid() == 0,
    reason="root can read any file",
)
@pytest.mark.parametrize("argv", [["list"], ["show", "INC-0001"], ["serve"]])
def test_an_unreadable_file_gives_one_stderr_line_and_exit_2(
    capsys, alerts_file, uvicorn_calls, argv
):
    alerts_file.chmod(0)
    try:
        code, out, err = run(capsys, *argv, "--file", str(alerts_file))
    finally:
        alerts_file.chmod(0o600)
    check_one_line_error(code, out, err, alerts_file)
    assert code == 2
    assert uvicorn_calls == []


def test_a_path_with_control_characters_cannot_inject_into_the_error_line(
    capsys, tmp_path
):
    bad = str(tmp_path / ("x\x1b[31m\nINJECTED\x07" + BIDI_OVERRIDE + ".jsonl"))
    code, out, err = run(capsys, "list", "--file", bad)
    assert code == 2
    assert len(lines_of(err)) == 1
    assert not has_unsafe_char(err)
    assert err.startswith("alerts file not found: ")


@pytest.fixture
def load_must_not_run(monkeypatch):
    """Fail fast (instead of blocking on a FIFO) if a non-regular file is opened."""

    def fail(path, env):
        raise AssertionError(f"load_service must not be called for {path}")

    monkeypatch.setattr(service, "load_service", fail)


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="needs os.mkfifo")
@pytest.mark.parametrize("argv", [["list"], ["show", "INC-0001"], ["serve"]])
def test_a_fifo_is_rejected_with_one_stderr_line_before_reading(
    capsys, tmp_path, uvicorn_calls, load_must_not_run, argv
):
    fifo = tmp_path / "alerts.fifo"
    os.mkfifo(fifo)
    code, out, err = run(capsys, *argv, "--file", str(fifo))
    check_one_line_error(code, out, err, fifo)
    assert code == 2
    assert "not a regular file" in err
    assert uvicorn_calls == []


@pytest.mark.skipif(not os.path.exists("/dev/zero"), reason="needs /dev/zero")
def test_a_character_device_is_rejected_with_one_stderr_line(
    capsys, load_must_not_run
):
    code, out, err = run(capsys, "list", "--file", "/dev/zero")
    check_one_line_error(code, out, err, "/dev/zero")
    assert code == 2


def test_a_symlink_to_a_regular_file_is_accepted(capsys, tmp_path, alerts_file):
    link = tmp_path / "link.jsonl"
    link.symlink_to(alerts_file)
    code, out, _ = run(capsys, "list", "--json", "--file", str(link))
    assert code == 0
    assert len(json.loads(out)) == len(FIXTURE_LIST_ORDER)


# --- file resolution --------------------------------------------------------------


def test_env_var_is_honoured_when_no_file_option_is_given(
    capsys, monkeypatch, alerts_file
):
    monkeypatch.setenv("INCIDENT_TRIAGE_ALERTS", str(alerts_file))
    code, out, _ = run(capsys, "list", "--json")
    assert code == 0
    assert [i["id"] for i in json.loads(out)] == FIXTURE_LIST_ORDER


def test_env_var_is_honoured_by_show_and_serve(
    capsys, monkeypatch, alerts_file, uvicorn_calls
):
    monkeypatch.setenv("INCIDENT_TRIAGE_ALERTS", str(alerts_file))
    code, out, _ = run(capsys, "show", "INC-0001")
    assert code == 0
    assert "id: INC-0001" in lines_of(out)
    code, _, _ = run(capsys, "serve")
    assert code == 0
    assert len(uvicorn_calls) == 1


def test_file_option_wins_over_the_env_var(capsys, monkeypatch, tmp_path, alerts_file):
    monkeypatch.setenv("INCIDENT_TRIAGE_ALERTS", str(tmp_path / "missing.jsonl"))
    code, out, _ = run(capsys, "list", "--json", "--file", str(alerts_file))
    assert code == 0
    assert len(json.loads(out)) == len(FIXTURE_LIST_ORDER)


def test_env_var_pointing_to_a_missing_file_names_that_path(
    capsys, monkeypatch, tmp_path
):
    missing = tmp_path / "from-env.jsonl"
    monkeypatch.setenv("INCIDENT_TRIAGE_ALERTS", str(missing))
    code, out, err = run(capsys, "list")
    check_one_line_error(code, out, err, missing)


def test_default_path_is_resolved_through_the_service_function(
    capsys, monkeypatch, tmp_path
):
    seen = []

    def fake_resolve(cli_value, env):
        seen.append((cli_value, env))
        return tmp_path / "default-missing.jsonl"

    monkeypatch.setattr(service, "resolve_alerts_path", fake_resolve)
    code, _, err = run(capsys, "list")
    assert code == 2
    assert "default-missing.jsonl" in err
    assert seen == [(None, os.environ)]


# --- serve ------------------------------------------------------------------------


def test_serve_defaults_to_127_0_0_1_port_8000(capsys, alerts_file, uvicorn_calls):
    code, out, err = run(capsys, "serve", "--file", str(alerts_file))
    assert code == 0
    assert (out, err) == ("", "")
    assert len(uvicorn_calls) == 1
    app, kwargs = uvicorn_calls[0]
    assert kwargs == {"host": "127.0.0.1", "port": 8000}
    assert app.title  # a FastAPI app built by api.create_app


def test_serve_passes_the_given_host_and_port(capsys, alerts_file, uvicorn_calls):
    code, _, _ = run(
        capsys, "serve", "--host", "0.0.0.0", "--port", "9100", "--file", str(alerts_file)
    )
    assert code == 0
    assert len(uvicorn_calls) == 1
    assert uvicorn_calls[0][1] == {"host": "0.0.0.0", "port": 9100}


def test_serve_builds_the_app_over_the_loaded_file(capsys, alerts_file, uvicorn_calls):
    run(capsys, "serve", "--file", str(alerts_file))
    app = uvicorn_calls[0][0]
    response = TestClient(app).get("/incidents")
    assert response.status_code == 200
    assert [i["id"] for i in response.json()] == FIXTURE_LIST_ORDER


def test_serve_rejects_a_non_integer_port(capsys, alerts_file, uvicorn_calls):
    with pytest.raises(SystemExit) as exc:
        cli.main(["serve", "--port", "abc", "--file", str(alerts_file)])
    assert exc.value.code == 2
    assert uvicorn_calls == []


# --- C1: control characters never reach the terminal in text output ---------------

HOSTILE = "a\x1b[31mred\x07b\x00c\x7fd" + BIDI_OVERRIDE + "e" + LINE_SEPARATOR + C1_CONTROL + "f"


@pytest.fixture
def hostile_file(tmp_path):
    rows = [
        row("10:00", "svc" + HOSTILE, "host" + HOSTILE, "check" + HOSTILE, "critical", "msg" + HOSTILE),
        row("10:01", "svc" + HOSTILE, "host2", "check" + HOSTILE, "critical", "tab\there"),
    ]
    return write_jsonl(tmp_path / "hostile.jsonl", rows)


def test_the_hostile_fixture_really_reaches_the_service_unchanged(hostile_file):
    svc = load_service(hostile_file, {})
    incident = svc.get_incident("INC-0001")
    assert incident["service"] == "svc" + HOSTILE
    assert incident["alerts"][0]["message"] == "msg" + HOSTILE


def test_list_table_neutralises_control_characters(capsys, hostile_file):
    code, out, err = run(capsys, "list", "--file", str(hostile_file))
    assert code == 0
    assert not has_unsafe_char(out)
    assert not has_unsafe_char(err)
    lines = lines_of(out)
    assert len(lines) == 2  # still one header and one incident line
    assert "svca [31mred b c d" in lines[1]  # ESC, BEL, NUL, DEL became spaces


def test_show_text_neutralises_control_characters_in_every_field_and_the_summary(
    capsys, hostile_file
):
    code, out, err = run(capsys, "show", "INC-0001", "--file", str(hostile_file))
    assert code == 0
    assert not has_unsafe_char(out)
    assert not has_unsafe_char(err)
    lines = lines_of(out)
    alert_lines = lines[lines.index("alerts:") + 1 :]
    assert len(alert_lines) == 2  # a line separator in a message cannot add lines
    assert "msga [31mred b c d" in alert_lines[0]
    assert "hosta [31mred b c d" in alert_lines[0]
    assert "checka [31mred b c d" in alert_lines[0]
    summary_line = [l for l in lines if l.startswith("summary: ")]
    assert len(summary_line) == 1
    assert "svca [31mred b c d" in summary_line[0]


def test_show_text_keeps_tab_characters(capsys, hostile_file):
    _, out, _ = run(capsys, "show", "INC-0001", "--file", str(hostile_file))
    assert "tab\there" in out


def test_show_unknown_id_error_neutralises_control_characters(capsys, alerts_file):
    code, out, err = run(capsys, "show", "INC\x1b[2J\nX" + BIDI_OVERRIDE, "--file", str(alerts_file))
    assert code == 1
    assert len(lines_of(err)) == 1
    assert not has_unsafe_char(err)
    assert err.startswith("incident not found: INC")


def test_cli_does_not_rely_on_the_summary_module_cleaning_fields(
    capsys, alerts_file, monkeypatch
):
    dirty = "ok\x1b[31mred\x07\x00\x7f" + BIDI_OVERRIDE + LINE_SEPARATOR + "end"

    def fake_get(self, incident_id):
        return {
            "id": incident_id,
            "service": dirty,
            "hosts": [dirty],
            "checks": [dirty],
            "first_seen": "2026-11-30T10:00:00Z",
            "last_seen": "2026-11-30T10:00:00Z",
            "alert_count": 1,
            "unique_alert_count": 1,
            "duplicate_count": 0,
            "severity": "SEV1",
            "severity_reason": dirty,
            "status": "open",
            "flapping": False,
            "summary": dirty,
            "alerts": [
                {
                    "timestamp": "2026-11-30T10:00:00Z",
                    "service": dirty,
                    "host": dirty,
                    "check": dirty,
                    "severity": "critical",
                    "message": dirty,
                    "count": 1,
                }
            ],
        }

    def fake_list(self, severity=None, service=None):
        item = {k: v for k, v in fake_get(self, "INC-0001").items() if k != "alerts"}
        return [item]

    monkeypatch.setattr(service.TriageService, "get_incident", fake_get)
    monkeypatch.setattr(service.TriageService, "list_incidents", fake_list)

    _, shown, _ = run(capsys, "show", "INC-0001", "--file", str(alerts_file))
    assert not has_unsafe_char(shown)
    assert "ok [31mred" in shown
    assert len(lines_of(shown)) == 15 + 1  # fields, "alerts:" and one alert line

    _, listed, _ = run(capsys, "list", "--file", str(alerts_file))
    assert not has_unsafe_char(listed)
    assert len(lines_of(listed)) == 2


def test_json_output_is_not_altered_by_the_text_cleaning(capsys, hostile_file):
    code, out, _ = run(capsys, "show", "INC-0001", "--json", "--file", str(hostile_file))
    assert code == 0
    assert "\x1b" not in out  # json.dumps escapes it
    body = json.loads(out)
    assert body["alerts"][0]["message"] == "msg" + HOSTILE
    assert body == api_client(hostile_file).get("/incidents/INC-0001").json()
    code, out, _ = run(capsys, "list", "--json", "--file", str(hostile_file))
    assert json.loads(out)[0]["service"] == "svc" + HOSTILE


# --- real process ------------------------------------------------------------------


def clean_env():
    return {
        "PATH": os.environ.get("PATH", ""),
        "HOME": os.environ.get("HOME", ""),
        "INCIDENT_TRIAGE_SUMMARY": "template",
    }


def test_python_dash_m_list_runs_end_to_end_without_an_api_key(tmp_path, alerts_file):
    env = clean_env()
    assert "ANTHROPIC_API_KEY" not in env
    result = subprocess.run(
        [sys.executable, "-m", "incident_triage", "list", "--file", str(alerts_file)],
        capture_output=True,
        text=True,
        env=env,
        cwd=tmp_path,  # no data/alerts.jsonl here: the --file option must win
        timeout=60,
    )
    assert result.returncode == 0, result.stderr
    assert result.stderr == ""
    lines = lines_of(result.stdout)
    assert [line.split()[0] for line in lines[1:]] == FIXTURE_LIST_ORDER


def test_python_dash_m_missing_file_exits_non_zero_without_traceback(tmp_path):
    missing = tmp_path / "missing.jsonl"
    result = subprocess.run(
        [sys.executable, "-m", "incident_triage", "show", "INC-0001", "--file", str(missing)],
        capture_output=True,
        text=True,
        env=clean_env(),
        cwd=tmp_path,
        timeout=60,
    )
    assert result.returncode == 2
    assert result.stdout == ""
    assert "Traceback" not in result.stderr
    assert len(lines_of(result.stderr)) == 1
    assert str(missing) in result.stderr
