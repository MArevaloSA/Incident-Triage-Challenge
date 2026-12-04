"""REQ-07: the README and the project docs match the code (T-10).

The README is checked through clearly marked sections (second-level headings)
and fenced code blocks. Constants are read from the modules, so a constant that
changes in the code but not in the README makes a test fail. The checks look for
specific phrases (for example `G = 10 min`), not for bare numbers, so a number
that happens to appear elsewhere in the text cannot hide a stale value.
"""

import re
from pathlib import Path

import pytest

from incident_triage import cli, flapping, grouping, severity, summary

ROOT = Path(__file__).resolve().parent.parent
README = ROOT / "README.md"
SRC = ROOT / "src" / "incident_triage"

RUN_COMMAND = "python -m incident_triage serve"
TEST_COMMAND = "pytest"


def readme_text():
    return README.read_text(encoding="utf-8")


def section(heading):
    """Body of the `## <heading>` section, up to the next `## ` heading."""
    text = readme_text()
    match = re.search(
        rf"^## {re.escape(heading)}\s*$(.*?)(?=^## |\Z)", text, re.MULTILINE | re.DOTALL
    )
    assert match, f"README has no '## {heading}' section"
    return match.group(1)


def fenced_lines(text):
    """Every non-blank line inside fenced code blocks, stripped."""
    blocks = re.findall(r"^```[^\n]*\n(.*?)^```", text, re.MULTILINE | re.DOTALL)
    return [line.strip() for block in blocks for line in block.splitlines() if line.strip()]


def table_rows(text):
    """Cells of every markdown table row (separator rows excluded)."""
    rows = []
    for line in text.splitlines():
        if line.startswith("|") and not re.fullmatch(r"[|\-\s]+", line):
            rows.append([cell.strip() for cell in line.strip().strip("|").split("|")])
    return rows


def minutes(delta):
    return int(delta.total_seconds() // 60)


# --- (a) exactly one run command and one test command --------------------------


def test_readme_exists_and_has_the_marked_sections():
    assert README.is_file()
    for heading in (
        "Setup",
        "Run command",
        "Test command",
        "Grouping rules",
        "Severity rules",
        "Flapping",
        "Environment variables",
        "CLI usage",
    ):
        assert section(heading).strip()


def test_run_section_has_exactly_the_one_run_command():
    assert fenced_lines(section("Run command")) == [RUN_COMMAND]


def test_test_section_has_exactly_the_one_test_command():
    assert fenced_lines(section("Test command")) == [TEST_COMMAND]


def test_run_and_test_commands_appear_once_in_the_whole_readme():
    lines = fenced_lines(readme_text())
    assert lines.count(RUN_COMMAND) == 1
    assert lines.count(TEST_COMMAND) == 1


def test_no_alternative_run_or_test_command_is_listed():
    for line in fenced_lines(readme_text()):
        assert not line.startswith("pytest "), line
        assert "-m pytest" not in line, line
        assert not line.startswith("uvicorn"), line
        # other `serve` lines are CLI usage examples and must carry options
        if line.startswith("python -m incident_triage serve"):
            assert line == RUN_COMMAND or line.startswith(RUN_COMMAND + " --"), line


def test_commands_match_agents_md():
    agents = (ROOT / "AGENTS.md").read_text(encoding="utf-8")
    readme_lines = fenced_lines(readme_text())
    commands = {}
    for label in ("Setup", "Run", "Test"):
        match = re.search(rf"^- {label}[^`\n]*`([^`]+)`", agents, re.MULTILINE)
        assert match, f"AGENTS.md has no '{label}' command"
        commands[label] = match.group(1)
    assert commands["Run"] == RUN_COMMAND
    assert commands["Test"] == TEST_COMMAND
    assert commands["Setup"] in readme_lines
    assert fenced_lines(section("Setup")) == [commands["Setup"]]


def test_run_section_states_the_bind_address_from_the_cli_defaults():
    assert f"{cli.DEFAULT_HOST}:{cli.DEFAULT_PORT}" in section("Run command")


# --- (b) the README constants match the code ------------------------------------


def test_grouping_section_states_the_gap_constant():
    text = section("Grouping rules")
    assert re.findall(r"G = (\d+) min", text)  # stated at least once
    assert set(re.findall(r"G = (\d+) min", text)) == {str(minutes(grouping.GROUP_GAP))}


def test_grouping_section_documents_the_ok_rules():
    text = section("Grouping rules")
    assert "extends the window" in text
    assert "orphan" in text
    assert "10:17" in text and "10:08" in text  # the spec example


def test_flapping_section_states_the_window_and_cycle_constants():
    text = section("Flapping")
    windows = re.findall(r"F = (\d+) min", text)
    assert windows
    assert set(windows) == {str(minutes(flapping.FLAP_WINDOW))}
    cycles = re.findall(r">= (\d+) cycles", text)
    assert cycles
    assert set(cycles) == {str(flapping.FLAP_MIN_CYCLES)}


def test_severity_section_states_the_multi_host_threshold():
    text = section("Severity rules")
    thresholds = re.findall(r">= (\d+) distinct hosts", text)
    assert thresholds
    assert set(thresholds) == {str(severity.MULTI_HOST_THRESHOLD)}


def test_severity_table_equals_the_rule_table_in_order():
    rows = [r for r in table_rows(section("Severity rules")) if r[0].isdigit()]
    assert len(rows) == len(severity.RULES)
    for position, (row, rule) in enumerate(zip(rows, severity.RULES), start=1):
        order, code, condition, result = row
        assert int(order) == position
        assert code == f"`{rule.code}`"
        assert result == rule.result
        if rule.min_hosts == severity.MULTI_HOST_THRESHOLD:
            assert f">= {severity.MULTI_HOST_THRESHOLD} distinct hosts" in condition


def test_severity_section_gives_the_reason_format_and_examples():
    text = section("Severity rules")
    assert "<rule code>: <sev> alerts on <n> host|hosts of <service> (<host list>)" in text
    assert "critical-multi-host: critical alerts on 3 hosts of web (web-1, web-2, web-3)" in text
    assert "low: warning alerts on 1 host of db (db-1) (flapping)" in text
    assert "(flapping)" in text and severity.FLAPPING_SUFFIX == " (flapping)"
    assert "host(s)" not in text


def test_summary_section_states_the_summary_constants():
    text = section("Summaries")
    assert f"{summary.SUMMARY_MAX_LEN} characters" in text
    assert f"{summary.SUMMARY_MAX_LEN - len('...')} characters plus `...`" in text
    assert f"Timeout {summary.LLM_TIMEOUT_S} s" in text
    assert f"at most {summary.MAX_PROMPT_MESSAGES} unique alert messages" in text
    assert f"{summary.MAX_PROMPT_MESSAGE_LEN} characters" in section("Known limits and security notes")
    assert f"`{summary.DEFAULT_MODEL}`" in text


def test_readme_does_not_claim_a_failed_summary_call_is_retried():
    # Summarizer caches the template fallback per incident id (REQ-06).
    text = readme_text().lower()
    assert "not remembered" not in text
    assert "tries again" not in text
    assert "until the process restarts" in section("Environment variables").lower()


def test_summary_section_shows_fixture_a_template_exactly():
    expected = (
        "[SEV1] web: 3 alerts on 3 hosts (http_5xx_rate) from 10:00 to 10:04 UTC. "
        "Reason: critical-multi-host: critical alerts on 3 hosts of web "
        "(web-1, web-2, web-3). Status: open."
    )
    assert expected in fenced_lines(section("Summaries"))


def test_exit_codes_table_matches_the_cli_constants():
    rows = {r[0]: r[1] for r in table_rows(section("CLI usage")) if r[0].isdigit()}
    assert set(rows) == {"0", str(cli.EXIT_NOT_FOUND), str(cli.EXIT_FILE_ERROR)}
    assert "not found" in rows[str(cli.EXIT_NOT_FOUND)]
    assert "file error" in rows[str(cli.EXIT_FILE_ERROR)]
    assert "usage error" in rows[str(cli.EXIT_FILE_ERROR)]
    assert "skipped N invalid lines" in section("CLI usage")


# --- (c) CLAUDE.md and AGENTS.md ---------------------------------------------------


def test_claude_md_and_agents_md_exist_and_claude_md_points_to_agents_md():
    assert (ROOT / "AGENTS.md").is_file()
    claude = ROOT / "CLAUDE.md"
    assert claude.is_file()
    assert "AGENTS.md" in claude.read_text(encoding="utf-8")


# --- (d) every documented env var is used in the code, and vice versa ---------------

ENV_NAME = re.compile(r"INCIDENT_TRIAGE_[A-Z_]+|ANTHROPIC_API_KEY")


def documented_env_vars():
    names = []
    for row in table_rows(section("Environment variables")):
        match = re.fullmatch(r"`([A-Z][A-Z_]+)`", row[0])
        if match:
            names.append(match.group(1))
    return names


def source_text():
    return "\n".join(path.read_text(encoding="utf-8") for path in sorted(SRC.glob("*.py")))


def test_env_var_table_lists_the_four_variables_once():
    names = documented_env_vars()
    assert sorted(names) == [
        "ANTHROPIC_API_KEY",
        "INCIDENT_TRIAGE_ALERTS",
        "INCIDENT_TRIAGE_MODEL",
        "INCIDENT_TRIAGE_SUMMARY",
    ]


@pytest.mark.parametrize("name", documented_env_vars())
def test_every_documented_env_var_is_used_in_the_code(name):
    assert name in source_text()


def test_every_env_var_in_the_code_is_documented():
    assert set(ENV_NAME.findall(source_text())) == set(documented_env_vars())


def test_env_defaults_match_the_code():
    rows = {r[0]: r for r in table_rows(section("Environment variables"))}
    assert f"`{summary.DEFAULT_MODEL}`" in rows["`INCIDENT_TRIAGE_MODEL`"][1]
    assert "`data/alerts.jsonl`" in rows["`INCIDENT_TRIAGE_ALERTS`"][1]
    assert summary.DEFAULT_MODEL == "claude-haiku-5-5"
