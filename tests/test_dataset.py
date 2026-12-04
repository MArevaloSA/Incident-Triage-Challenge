"""REQ-09: the synthetic dataset, its generator and the smoke test (T-09).

This is the ONLY test module that reads the bundled `data/alerts.jsonl`. The
pattern checks analyse the raw lines with plain `json`/`datetime` code (not the
package pipeline), so they stay independent of the logic under test. The
checkers themselves are unit-tested on tiny hand-written rows, including the
boundary cases, so a checker that is too lax is caught.
"""

import ast
import json
import os
import re
import subprocess
import sys
import time
from collections import Counter
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from incident_triage import api, ingest, service

ROOT = Path(__file__).resolve().parent.parent
GENERATOR = ROOT / "data" / "generate_alerts.py"
BUNDLED = ROOT / "data" / "alerts.jsonl"

SEVERITIES = {"critical", "error", "warning", "info", "ok"}
FIELDS = {"timestamp", "service", "host", "check", "severity", "message"}
TS_FORMAT = re.compile(r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$")

BURST_WINDOW = timedelta(minutes=5)
RELATED_WINDOW = timedelta(minutes=10)
FLAP_SPAN = timedelta(minutes=60)
ISOLATION = timedelta(minutes=10)  # isolated means STRICTLY more than this


# --- independent analysis of raw rows -------------------------------------


def read_rows(path):
    """Raw rows of a JSONL file, in file order (no package code involved)."""
    text = Path(path).read_bytes().decode("utf-8")
    return [json.loads(line) for line in text.split("\n") if line.strip()]


def when(row):
    return datetime.fromisoformat(row["timestamp"].replace("Z", "+00:00"))


def key_of(row):
    return (row["service"], row["host"], row["check"])


def by_time(rows):
    return sorted(rows, key=when)  # stable: ties keep file order


def max_identical_lines(path):
    lines = Path(path).read_bytes().decode("utf-8").split("\n")
    return max(Counter(line for line in lines if line.strip()).values())


def has_burst(rows):
    """Same service, `critical`, >= 3 distinct hosts within 5 minutes."""
    critical = [r for r in rows if r["severity"] == "critical"]
    for first in critical:
        hosts = {
            r["host"]
            for r in critical
            if r["service"] == first["service"]
            and timedelta(0) <= when(r) - when(first) <= BURST_WINDOW
        }
        if len(hosts) >= 3:
            return True
    return False


def has_related_checks(rows):
    """Same service, >= 2 distinct checks among open events within 10 minutes."""
    opens = [r for r in rows if r["severity"] != "ok"]
    for first in opens:
        checks = {
            r["check"]
            for r in opens
            if r["service"] == first["service"]
            and timedelta(0) <= when(r) - when(first) <= RELATED_WINDOW
        }
        if len(checks) >= 2:
            return True
    return False


def flapping_keys(rows):
    """Keys with >= 3 cycles (open immediately followed by ok, for that key)
    whose first open and third ok are at most 60 minutes apart."""
    events = {}
    for row in by_time(rows):
        events.setdefault(key_of(row), []).append(row)
    found = []
    for key, seq in events.items():
        cycles = [
            (when(a), when(b))
            for a, b in zip(seq, seq[1:])
            if a["severity"] != "ok" and b["severity"] == "ok"
        ]
        if any(
            cycles[i + 2][1] - cycles[i][0] <= FLAP_SPAN for i in range(len(cycles) - 2)
        ):
            found.append(key)
    return found


def orphan_oks(rows):
    """`ok` rows whose key has no earlier non-`ok` row in timestamp order."""
    seen = set()
    orphans = []
    for row in by_time(rows):
        if row["severity"] == "ok":
            if key_of(row) not in seen:
                orphans.append(row)
        else:
            seen.add(key_of(row))
    return orphans


def isolated_noise(rows):
    """`warning`/`info` rows with no OTHER row of the same service within 10
    minutes before or after (exactly 10 minutes away is not isolated)."""
    return [
        row
        for i, row in enumerate(rows)
        if row["severity"] in ("warning", "info")
        and all(
            abs(when(other) - when(row)) > ISOLATION
            for j, other in enumerate(rows)
            if j != i and other["service"] == row["service"]
        )
    ]


def make_row(hhmmss, service="web", host="web-1", check="cpu", severity="warning"):
    return {
        "timestamp": f"2026-11-30T{hhmmss}Z",
        "service": service,
        "host": host,
        "check": check,
        "severity": severity,
        "message": "m",
    }


# --- running the generator -------------------------------------------------


def run_generator(output, seed=None, env_extra=None, cwd=None):
    env = {k: v for k, v in os.environ.items() if k != "ANTHROPIC_API_KEY"}
    env.update(env_extra or {})
    command = [sys.executable, str(GENERATOR), "--output", str(output)]
    if seed is not None:
        command += ["--seed", str(seed)]
    subprocess.run(command, check=True, env=env, cwd=cwd, capture_output=True, timeout=60)
    return Path(output).read_bytes()


@pytest.fixture(scope="module")
def committed():
    return BUNDLED.read_bytes()


@pytest.fixture(scope="module", params=["committed", "seed-7"])
def dataset(request, tmp_path_factory):
    """The patterns must hold for the committed file and for another seed, so
    they come from deliberate injection, not from a lucky draw."""
    if request.param == "committed":
        return BUNDLED
    path = tmp_path_factory.mktemp("seed7") / "alerts.jsonl"
    run_generator(path, seed=7)
    return path


# --- (1) reproducibility ----------------------------------------------------


def test_generator_twice_is_byte_identical_and_equals_committed(tmp_path, committed):
    first = run_generator(tmp_path / "first.jsonl")
    second = run_generator(tmp_path / "second.jsonl")
    assert first == second
    assert first == committed


def test_generator_does_not_depend_on_hash_seed_timezone_or_cwd(tmp_path, committed):
    # Unordered set iteration, the local time zone or the working directory would
    # change the bytes between these two runs.
    run_a = run_generator(
        tmp_path / "a.jsonl",
        env_extra={"PYTHONHASHSEED": "1", "TZ": "Pacific/Kiritimati"},
        cwd=tmp_path,
    )
    run_b = run_generator(
        tmp_path / "b.jsonl",
        env_extra={"PYTHONHASHSEED": "987", "TZ": "America/Anchorage"},
        cwd=ROOT,
    )
    assert run_a == run_b == committed


def test_explicit_default_seed_equals_default(tmp_path, committed):
    assert run_generator(tmp_path / "s.jsonl", seed=42) == committed


def test_other_seed_changes_the_output(tmp_path, committed):
    other = run_generator(tmp_path / "s.jsonl", seed=43)
    assert other != committed
    assert run_generator(tmp_path / "t.jsonl", seed=43) == other


def test_output_is_stable_ascii_with_lf_line_endings(committed):
    assert committed.endswith(b"\n")
    assert b"\r" not in committed
    committed.decode("ascii")  # raises on any non-ASCII byte
    lines = committed.decode("ascii").split("\n")[:-1]
    assert all(line for line in lines)  # no blank lines
    for line in lines:
        row = json.loads(line)
        # sorted keys and compact separators: re-encoding gives the same text
        assert (
            json.dumps(row, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
            == line
        )


def test_generator_imports_only_the_standard_library():
    tree = ast.parse(GENERATOR.read_text(encoding="utf-8"))
    imported = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported |= {alias.name.split(".")[0] for alias in node.names}
        elif isinstance(node, ast.ImportFrom):
            imported.add((node.module or "").split(".")[0])
    assert imported <= set(sys.stdlib_module_names)
    assert "incident_triage" not in imported


# --- (2) size, span, services, validity --------------------------------------


def test_committed_dataset_size_span_services_and_validity():
    rows = read_rows(BUNDLED)
    assert len(rows) >= 200
    stamps = [when(r) for r in rows]
    assert max(stamps) - min(stamps) >= timedelta(hours=4)
    assert len({r["service"] for r in rows}) >= 5
    assert BUNDLED.stat().st_size < 100_000  # small enough to commit and read

    # REQ-01 through the real loader: nothing rejected, every line loaded
    result = ingest.load_alerts(BUNDLED)
    assert result.rejected == 0
    assert len(result.alerts) == len(rows)

    # and the schema checked independently of the loader
    for row in rows:
        assert set(row) == FIELDS
        assert all(isinstance(row[name], str) for name in FIELDS)
        assert TS_FORMAT.match(row["timestamp"])
        assert row["severity"] in SEVERITIES
        assert row["service"] and row["host"] and row["check"]


# --- (3) required patterns (committed file and another seed) -----------------


def test_has_exact_duplicate_lines(dataset):
    assert max_identical_lines(dataset) >= 3


def test_has_critical_burst_on_three_hosts_within_five_minutes(dataset):
    assert has_burst(read_rows(dataset))


def test_has_related_checks_of_one_service_within_ten_minutes(dataset):
    assert has_related_checks(read_rows(dataset))


def test_has_flapping_key_with_three_cycles_within_an_hour(dataset):
    assert flapping_keys(read_rows(dataset))


def test_has_orphan_ok(dataset):
    assert orphan_oks(read_rows(dataset))


def test_has_at_least_five_isolated_low_severity_lines(dataset):
    assert len(isolated_noise(read_rows(dataset))) >= 5


def test_seed_7_also_meets_the_size_requirements(tmp_path):
    path = tmp_path / "alerts.jsonl"
    run_generator(path, seed=7)
    rows = read_rows(path)
    assert len(rows) >= 200
    assert max(map(when, rows)) - min(map(when, rows)) >= timedelta(hours=4)
    assert len({r["service"] for r in rows}) >= 5
    assert ingest.load_alerts(path).rejected == 0


# --- the checkers are strict enough (boundaries and mutations) ----------------


def test_checker_isolated_boundary_is_strictly_more_than_ten_minutes():
    base = make_row("10:00:00")
    exactly_ten = make_row("10:10:00", host="web-2")
    just_over = make_row("10:10:01", host="web-2")
    assert isolated_noise([base, exactly_ten]) == []  # grouping would join them
    assert isolated_noise([base, just_over]) == [base, just_over]


def test_checker_isolated_ignores_other_services_and_counts_any_severity():
    base = make_row("10:00:00")
    other_service = make_row("10:01:00", service="db", host="db-1")
    assert isolated_noise([base, other_service]) == [base, other_service]
    ok_nearby = make_row("10:05:00", host="web-2", severity="ok")
    assert isolated_noise([base, ok_nearby]) == []
    exact_copy = dict(base)
    assert isolated_noise([base, exact_copy]) == []  # a duplicate is another line


def test_checker_isolated_only_counts_warning_and_info():
    rows = [make_row("10:00:00", severity="error"), make_row("12:00:00", severity="ok")]
    assert isolated_noise(rows) == []


def test_checker_orphan_ok_uses_timestamp_order_not_file_order():
    late_open = make_row("10:05:00", severity="warning")
    early_ok = make_row("10:00:00", severity="ok")
    assert orphan_oks([late_open, early_ok]) == [early_ok]  # ok first in time
    early_open = make_row("10:00:00", severity="warning")
    late_ok = make_row("10:05:00", severity="ok")
    assert orphan_oks([late_ok, early_open]) == []  # file order is irrelevant
    other_key_open = make_row("10:00:00", host="web-2", severity="warning")
    assert orphan_oks([other_key_open, late_ok]) == [late_ok]  # key must match


def test_checker_flapping_needs_three_cycles_within_sixty_minutes():
    def sequence(minutes_by_event):
        severities = ["warning", "ok"] * (len(minutes_by_event) // 2)
        return [
            make_row(f"{10 + m // 60:02d}:{m % 60:02d}:00", severity=s)
            for m, s in zip(minutes_by_event, severities)
        ]

    assert flapping_keys(sequence([0, 5, 10, 15, 20, 25]))
    assert not flapping_keys(sequence([0, 5, 10, 15]))  # only 2 cycles
    assert flapping_keys(sequence([0, 10, 20, 30, 40, 60]))  # exactly 60 min
    assert not flapping_keys(sequence([0, 10, 20, 30, 40, 61]))  # 61 min
    # two opens in a row break the "immediately followed" rule
    broken = [
        make_row("10:00:00", severity="warning"),
        make_row("10:05:00", severity="warning"),
        make_row("10:10:00", severity="ok"),
        make_row("10:15:00", severity="warning"),
        make_row("10:20:00", severity="ok"),
    ]
    assert not flapping_keys(broken)


def test_checker_flapping_uses_timestamp_order_not_file_order():
    in_time_order = [
        make_row("10:00:00", severity="warning"),
        make_row("10:05:00", severity="ok"),
        make_row("10:10:00", severity="warning"),
        make_row("10:15:00", severity="ok"),
        make_row("10:20:00", severity="warning"),
        make_row("10:25:00", severity="ok"),
    ]
    # Read in file order this is ok, warning, ok, warning, ok, warning: only 2
    # cycles, so a checker that ignored timestamps would miss the flapping key.
    shuffled = [in_time_order[i] for i in (1, 0, 3, 2, 5, 4)]
    assert flapping_keys(shuffled) == flapping_keys(in_time_order)
    assert flapping_keys(shuffled)


def test_checker_burst_needs_three_hosts_critical_one_service_within_five_minutes():
    def crit(hhmmss, host, service="web", severity="critical"):
        return make_row(hhmmss, service=service, host=host, severity=severity)

    ok_rows = [crit("10:00:00", "w1"), crit("10:02:00", "w2"), crit("10:05:00", "w3")]
    assert has_burst(ok_rows)
    assert not has_burst([crit("10:00:00", "w1"), crit("10:02:00", "w2")])
    assert not has_burst(  # 5 min 1 s
        [crit("10:00:00", "w1"), crit("10:02:00", "w2"), crit("10:05:01", "w3")]
    )
    assert not has_burst(  # repeated host does not add hosts
        [crit("10:00:00", "w1"), crit("10:01:00", "w1"), crit("10:02:00", "w2")]
    )
    assert not has_burst(  # not critical
        [crit(t, h, severity="error") for t, h in [("10:00:00", "w1"), ("10:01:00", "w2"), ("10:02:00", "w3")]]
    )
    assert not has_burst(  # mixed services
        [crit("10:00:00", "w1"), crit("10:01:00", "w2"), crit("10:02:00", "d3", service="db")]
    )


def test_checker_related_checks_needs_two_checks_of_one_service_within_ten_minutes():
    a = make_row("10:00:00", check="cpu")
    assert has_related_checks([a, make_row("10:10:00", check="disk")])
    assert not has_related_checks([a, make_row("10:10:01", check="disk")])
    assert not has_related_checks([a, make_row("10:01:00", check="cpu", host="web-2")])
    assert not has_related_checks([a, make_row("10:01:00", check="disk", service="db")])
    assert not has_related_checks([a, make_row("10:01:00", check="disk", severity="ok")])


# --- (4) smoke test: incidents, performance, API ------------------------------


def test_bundled_dataset_yields_sev1_flapping_and_duplicate_incidents():
    incidents = service.build_incidents(ingest.load_alerts(BUNDLED).alerts)
    assert any(i.severity == "SEV1" for i in incidents)
    assert any(i.flapping for i in incidents)
    assert any(i.duplicate_count > 0 for i in incidents)


def test_bundled_dataset_makes_the_demo_meaningful():
    """The README run command should show variety, not one kind of incident."""
    rows = read_rows(BUNDLED)
    incidents = service.build_incidents(ingest.load_alerts(BUNDLED).alerts)
    assert {i.severity for i in incidents} == {"SEV1", "SEV2", "SEV3", "SEV4"}
    assert {i.status for i in incidents} == {"open", "resolved"}
    assert any(i.flapping and i.status == "resolved" for i in incidents)
    assert any(i.flapping and i.status == "open" for i in incidents)
    assert any(i.severity == "SEV1" and i.duplicate_count > 0 for i in incidents)
    # an orphan ok is discarded: it belongs to no incident
    assert sum(i.alert_count for i in incidents) < len(rows)


def test_load_and_build_in_template_mode_is_fast():
    started = time.perf_counter()
    svc = service.load_service(BUNDLED, {})
    elapsed = time.perf_counter() - started
    assert svc.rejected == 0
    assert elapsed < 5.0  # the target is < 2 s; 5 s keeps the test non-flaky


def test_get_incidents_on_bundled_dataset_without_api_key():
    svc = service.load_service(BUNDLED, {})  # explicit empty env: no key
    response = TestClient(api.create_app(svc)).get("/incidents")
    assert response.status_code == 200
    body = response.json()
    assert isinstance(body, list) and body
    assert all(item["summary"].startswith("[SEV") for item in body)  # template mode


# --- the logic tests do not read the bundled file ----------------------------


@pytest.mark.parametrize("name", ["grouping", "severity", "flapping"])
def test_logic_tests_use_hand_written_fixtures_not_the_bundled_dataset(name):
    path = Path(__file__).resolve().parent / f"test_{name}.py"
    tree = ast.parse(path.read_text(encoding="utf-8"))
    docstring_nodes = {
        id(node.body[0].value)
        for node in ast.walk(tree)
        if isinstance(node, (ast.Module, ast.FunctionDef, ast.ClassDef))
        and node.body
        and isinstance(node.body[0], ast.Expr)
        and isinstance(node.body[0].value, ast.Constant)
    }
    strings = [
        node.value
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant)
        and isinstance(node.value, str)
        and id(node) not in docstring_nodes
    ]
    assert not [s for s in strings if "data/alerts" in s or "generate_alerts" in s]
    assert "generate_alerts" not in path.read_text(encoding="utf-8")
