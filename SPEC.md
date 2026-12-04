<!-- Snapshot of specs/incident-triage/spec.md as approved and implemented (all 10 tasks done). The specs/ folder is the source of truth. -->

## Spec - Incident Triage Copilot

- Source: manual. Requirements come from the user's file "Incident Triage Challenge.md" (core requirements 1-6 plus the "flapping detection" stretch goal) and the user's decisions that the orchestrator passed on.
- Owner: user (repo owner)
- Spec folder: specs/incident-triage
- Timebox: about 4h of total work, hard cap 5h. The scope below is kept small to fit.

### Context
Monitoring emits hundreds of alerts an hour. On-call engineers lose time working out which alerts are the same problem. This service reads a raw alert stream (a JSONL file) and turns it into a short list of incidents a person can act on. Each incident has deduplicated and grouped alerts, a SEV1-SEV4 severity with a stated reason, a flapping flag, and a short plain-English summary. Incidents are available through an HTTP API (FastAPI) and a CLI. No real `alerts.jsonl` exists, so the project ships a reproducible synthetic dataset and its generator.

### Goals / Non-goals
- Goals:
  - Ingest `alerts.jsonl` with a fixed, documented schema. Invalid lines do not crash the run.
  - Deduplicate exact repeats and group related alerts into incidents using documented, deterministic rules.
  - Assign SEV1-SEV4 with a machine-checkable reason, using documented rules.
  - Detect flapping (an alert that opens and closes repeatedly) and represent it as one incident with `flapping: true`.
  - List incidents, filter them by severity and/or service, and show one incident with its alerts. This works through both the HTTP API and the CLI.
  - Produce a short summary per incident. Use an LLM (Anthropic SDK) when it is available, with a deterministic template fallback otherwise.
  - Provide a reproducible synthetic dataset (fixed seed) and its generator script.
  - Provide one run command and one test command, both documented in the README.
- Non-goals:
  - Live/streaming mode, tailing files, or any message-queue input.
  - Web UI.
  - MCP server.
  - An evaluation set or scoring for summary quality.
  - A custom Claude Code slash command.
  - Persistence (database). All state is in memory and rebuilt from the file at startup.
  - Authentication/authorization on the API (local tool only; see Constraints).
  - Grouping across services (topology or dependency correlation).
  - AI_LOG.md and transcripts/ (the user handles these outside this spec).

### Data model

#### Input alert (one JSON object per line in `data/alerts.jsonl`, UTF-8)
| field | type | rules |
|---|---|---|
| timestamp | string | ISO-8601 in UTC with a `Z` suffix and second precision, e.g. `2026-11-30T10:00:00Z`. Values with an offset (e.g. `+02:00`) are converted to UTC. Values without a timezone are invalid. |
| service | string | non-empty, e.g. `payments-api` |
| host | string | non-empty, e.g. `payments-api-01` |
| check | string | non-empty, e.g. `http_5xx_rate`, `disk_usage` |
| severity | string | exactly one of `critical`, `error`, `warning`, `info`, `ok` (lowercase) |
| message | string | may be empty; free text |

- Alert key: `(service, host, check)`.
- Open vs close: any severity other than `ok` is an **open** event for its alert key. `ok` is a **close/resolved** event for that key. No other field represents state.
- Extra fields are ignored. Missing required fields, wrong types, unparseable timestamps or unknown severity values make the line **invalid**.

#### Incident (output)
| field | type | notes |
|---|---|---|
| id | string | `INC-0001`, `INC-0002`, ... Assigned by sorting incidents on (first_seen, service, smallest alert key). Stable across runs on the same input. |
| service | string | |
| hosts | list[string] | distinct, sorted |
| checks | list[string] | distinct, sorted |
| first_seen / last_seen | string | ISO-8601 UTC with `Z` |
| alert_count | int | number of input lines in the incident, duplicates included |
| unique_alert_count | int | after deduplication |
| duplicate_count | int | `alert_count - unique_alert_count` |
| severity | string | `SEV1`..`SEV4` |
| severity_reason | string | starts with the rule code (see REQ-04), then `: `, then a human-readable explanation |
| status | string | `open` or `resolved` (see REQ-03) |
| flapping | bool | |
| summary | string | see REQ-06 |
| alerts | list[alert] | only in "show one incident" output, sorted by timestamp, each with a `count` of exact duplicates |

#### Pluralization rule (applies to every generated text)
Counted nouns are written `1 host` / `N hosts` and `1 alert` / `N alerts` (singular only when the number is exactly 1). The literal strings `host(s)` and `alert(s)` never appear in any output.

### Requirements

#### REQ-01 Ingest alerts.jsonl
- Description: Load alerts from a JSONL file whose path is configurable. Default: `data/alerts.jsonl`. Override with the env var `INCIDENT_TRIAGE_ALERTS` or the CLI option `--file`. Validate each line against the schema above. Skip invalid lines and count them. Sort valid alerts by timestamp, keeping file order for ties.
- Acceptance criteria:
  - [ ] Given a file with 3 valid lines, when it is ingested, then 3 alerts are returned with `timestamp` parsed as timezone-aware UTC datetimes.
  - [ ] Given a file with 5 lines where one is malformed JSON, one has no `host`, one has severity `fatal` and one has timestamp `2026-11-30 10:00:00` (no timezone), when it is ingested, then 1 alert is returned, the rejected count is 4, and no exception is raised.
  - [ ] Given invalid lines, when the CLI runs, then it writes `skipped 4 invalid lines` (with the actual count) to stderr and still exits 0.
  - [ ] Given lines out of chronological order, when they are ingested, then alerts come back in ascending timestamp order.
  - [ ] Given a blank line, when it is ingested, then it is ignored and not counted as invalid.
  - [ ] Given a path that does not exist, when the CLI runs, then it exits with a non-zero code and a one-line error naming the path (no traceback).

#### REQ-02 Deduplicate exact repeats
- Description: Two alerts are exact duplicates when all six fields are identical after parsing. Duplicates collapse into one unique alert with `count = n`. They still count toward `alert_count`.
- Acceptance criteria:
  - [ ] Given the same alert line 4 times, when incidents are built, then the incident has `alert_count = 4`, `unique_alert_count = 1`, `duplicate_count = 3`, and in "show" output that alert appears once with `count = 4`.
  - [ ] Given two alerts that differ only in `message` or only by 1 second in `timestamp`, when they are deduplicated, then they stay 2 unique alerts (they may still land in the same incident under REQ-03).

#### REQ-03 Group related alerts into incidents (documented rules)
- Description: These rules apply to the deduplicated alerts that are not part of a flapping session (REQ-08). They run in this order:
  1. **Per service:** alerts are only ever grouped with alerts of the same `service`.
  2. **Time-gap window (G = 10 minutes):** walk a service's open events in time order. An open event joins the service's current incident if `timestamp - incident.last_seen <= G`. Otherwise it starts a new incident. A burst across several hosts, or related checks of one service, therefore become one incident.
  3. **Close events (`ok`):** an `ok` event is attached to the service's current incident if that incident already contains an open event for the same alert key and `timestamp - incident.last_seen <= G`. Otherwise it is discarded (an orphan recovery). An `ok` event never creates an incident. An attached `ok` event **does** update `incident.last_seen`, so a recovery within G of the last event keeps the window going. Example (same service): open at 10:00, attached `ok` at 10:08, open at 10:17 -> one incident (10:17 - 10:08 = 9 min <= G). Without the `ok`, the 10:17 open would start a new incident (17 min > G). A discarded orphan `ok` does not update anything.
  4. **Status:** an incident is `resolved` if the last event of every alert key in it is `ok`. Otherwise it is `open`.
  - G is a single named constant. The rules are also documented in the README.
- Acceptance criteria:
  - [ ] Given `critical` alerts for service `web` on hosts `web-1`, `web-2`, `web-3` at 10:00, 10:02 and 10:04, when they are grouped, then there is exactly 1 incident with `hosts = [web-1, web-2, web-3]`.
  - [ ] Given alerts for service `web` at 10:00 and 10:10 (exactly 10 min apart), then they share 1 incident. Given alerts at 10:00 and 10:10:01, then there are 2 incidents.
  - [ ] Given alerts for checks `http_5xx_rate` and `latency_p99` on service `api` 3 minutes apart, then there is 1 incident with `checks = [http_5xx_rate, latency_p99]`.
  - [ ] Given alerts for services `web` and `db` at the same timestamp, then there are 2 incidents.
  - [ ] Given an `ok` for a key with no prior open event in the current incident, then no incident is created and no incident contains that event.
  - [ ] Given service `web`, key `(web, web-1, cpu)`: `warning` at 10:00, `ok` at 10:08, `warning` at 10:17, then there is exactly 1 incident with `first_seen` 10:00, `last_seen` 10:17 and `status = open`. Given only `warning` at 10:00 and `warning` at 10:17 (no `ok`), then there are 2 incidents.
  - [ ] Given open then `ok` for every key in an incident, then `status = resolved`. If any key's last event is an open event, then `status = open`.
  - [ ] Given the same input twice, when incidents are built, then the ids and contents are identical.

#### REQ-04 Assign severity SEV1-SEV4 with a reason
- Description: Severity is computed from the open events of the incident (the `ok` events are ignored). The first matching rule wins. `distinct hosts` counts hosts that have at least one event of the stated input severity.

  | order | rule code | condition | result |
  |---|---|---|---|
  | 1 | `critical-multi-host` | `critical` on >= 3 distinct hosts | SEV1 |
  | 2 | `critical` | any `critical` | SEV2 |
  | 3 | `error-multi-host` | `error` on >= 3 distinct hosts | SEV2 |
  | 4 | `error` | any `error` | SEV3 |
  | 5 | `warning-multi-host` | `warning` on >= 3 distinct hosts | SEV3 |
  | 6 | `low` | otherwise (only `warning`/`info`) | SEV4 |

  `severity_reason` has the exact format `<rule code>: <sev> alerts on <n> host|hosts of <service> (<host list>)`, where:
  - `<sev>` is the input severity of the matched rule (`critical`, `error` or `warning`). For rule `low` it is `warning` if the incident has any `warning` open event, otherwise `info`.
  - `<host list>` is the sorted distinct hosts that have at least one open event of `<sev>`, joined with `, `; `<n>` is their number, written with the pluralization rule (`1 host`, `N hosts`).
  - Flapping incidents use the same table, and their reason has ` (flapping)` appended.
  - Examples: `critical-multi-host: critical alerts on 3 hosts of web (web-1, web-2, web-3)`; `error: error alerts on 1 host of api (api-1)`; `low: warning alerts on 1 host of db (db-1) (flapping)`.
- Acceptance criteria:
  - [ ] Given `critical` on 3 distinct hosts, then SEV1 and the reason starts with `critical-multi-host:`.
  - [ ] Given `critical` on 2 hosts, then SEV2 with `critical:`.
  - [ ] Given `error` on 3 hosts and no critical, then SEV2 with `error-multi-host:`.
  - [ ] Given a single `error`, then SEV3 with `error:`.
  - [ ] Given `warning` on 3 hosts, then SEV3 with `warning-multi-host:`.
  - [ ] Given only `warning` on 1 host plus `info`, then SEV4 with `low:`.
  - [ ] Given `critical` repeated 5 times on the same host (duplicates), then SEV2, not SEV1, because duplicates do not add hosts.
  - [ ] Given `critical` on `web-1`, `web-2`, `web-3` of service `web`, then the reason equals exactly `critical-multi-host: critical alerts on 3 hosts of web (web-1, web-2, web-3)` (so it contains `3 hosts` and `web`).
  - [ ] Given a single `error` on `api-1` of service `api`, then the reason equals exactly `error: error alerts on 1 host of api (api-1)`. No reason ever contains `host(s)`.

#### REQ-05 List, filter and show incidents (HTTP API and CLI)
- Description: Expose the same operations through FastAPI and a CLI. Both use the same core functions. List order: severity ascending (SEV1 first), then `first_seen` ascending, then `id`.
  - HTTP:
    - `GET /incidents?severity=SEVn&service=name` returns a JSON array of incidents without `alerts`. Both filters are optional and combine with AND. `service` is an exact match.
    - `GET /incidents/{id}` returns one incident including `alerts`.
  - CLI (`python -m incident_triage <command>`):
    - `list [--severity SEVn] [--service NAME] [--json] [--file PATH]` prints a table by default, or JSON when `--json` is given.
    - `show <id> [--json] [--file PATH]`.
    - `serve [--host HOST] [--port PORT] [--file PATH]` starts the API (default `127.0.0.1:8000`). The file is loaded before the server starts.
    - All three commands resolve the file the same way (REQ-01) and behave the same on file problems: a missing file gives a non-zero exit and a one-line error naming the path on stderr, with no traceback (for `serve`, the server is not started); invalid lines are skipped and `skipped N invalid lines` is written to stderr.
- Acceptance criteria:
  - [ ] Given a loaded dataset, when `GET /incidents` is called, then the response is 200 with a JSON array sorted as described, and each item has every Incident field except `alerts`.
  - [ ] When `GET /incidents?severity=SEV1` is called, then every returned item has `severity == "SEV1"`. With `&service=web`, every item also has `service == "web"`.
  - [ ] When `GET /incidents?severity=SEV9` (or `sev1`) is called, then the response is 422.
  - [ ] When `GET /incidents?service=does-not-exist` is called, then the response is 200 with `[]`.
  - [ ] When `GET /incidents/INC-0001` is called, then the response is 200 and includes `alerts` sorted by timestamp, each with `count`. When `GET /incidents/INC-9999` is called, then the response is 404 with a JSON `detail`.
  - [ ] In template mode (no `ANTHROPIC_API_KEY`, or `INCIDENT_TRIAGE_SUMMARY=template`), when `python -m incident_triage list --severity SEV2 --json` runs, then it exits 0 and prints a JSON array equal to the API response for the same filter and the same file. (In LLM mode summaries may differ between processes, so equality is only required in template mode.)
  - [ ] When `python -m incident_triage show INC-9999` runs, then it exits 1 with `incident not found: INC-9999` on stderr.
  - [ ] The CLI table output has exactly one header line, followed by exactly one line per incident in list order. Each line shows at least id, severity, service, host count, alert_count, status, flapping and first_seen. With no matching incidents, only the header line is printed and the exit code is 0.
  - [ ] When `python -m incident_triage serve --file <missing path>` runs, then it exits non-zero with a one-line error naming the path on stderr, no traceback, and no server is started.

#### REQ-06 Plain-English incident summary (LLM with deterministic fallback)
- Description: Each incident has a `summary` that is at most 400 characters long and has no newlines. It must be suitable to paste into a chat channel.
  - **LLM mode:** used only when `ANTHROPIC_API_KEY` is set **and** `INCIDENT_TRIAGE_SUMMARY` is not `template`. The prompt contains only the incident's structured fields and at most 10 unique alert messages. Alert text is passed as quoted data, never as instructions. The model is configurable via the env var `INCIDENT_TRIAGE_MODEL` (the default is chosen in the plan). Each call has a 10 s timeout.
  - **Template mode (fallback):** a deterministic string built from incident fields. It is used when LLM mode is off, or when the LLM call fails, times out, or returns empty or over-length text.
  - Summaries are generated lazily and cached per incident id for the life of the process.
  - Template format (exact): `[<SEV>] <service>: <unique_alert_count> alert|alerts on <n> host|hosts (<checks>) from <HH:MM> to <HH:MM> UTC. Reason: <severity_reason>. Status: <status>.`, with ` Flapping.` appended when `flapping` is true. `<n>` is the length of the incident's `hosts`; both counts follow the pluralization rule. `<checks>` is the incident's sorted `checks` joined with `, `. The two `HH:MM` values are `first_seen` and `last_seen` in UTC. If the result is longer than 400 characters, cut it to 397 characters and add `...`.
  - Reference fixture A (non-flapping): service `web`, `critical` on `http_5xx_rate` at 2026-11-30 10:00 (`web-1`), 10:02 (`web-2`), 10:04 (`web-3`), no `ok`. So `unique_alert_count = 3`, `hosts` has 3 entries, SEV1, `severity_reason = critical-multi-host: critical alerts on 3 hosts of web (web-1, web-2, web-3)`, `status = open`. Expected template:
    `[SEV1] web: 3 alerts on 3 hosts (http_5xx_rate) from 10:00 to 10:04 UTC. Reason: critical-multi-host: critical alerts on 3 hosts of web (web-1, web-2, web-3). Status: open.`
  - Reference fixture B (flapping): key `(db, db-1, replication_lag)` with `warning, ok, warning, ok, warning, ok` at 2026-11-30 10:00, 10:05, 10:10, 10:15, 10:20, 10:25. So `unique_alert_count = 6`, 1 host, SEV4, `severity_reason = low: warning alerts on 1 host of db (db-1) (flapping)`, `status = resolved`. Expected template:
    `[SEV4] db: 6 alerts on 1 host (replication_lag) from 10:00 to 10:25 UTC. Reason: low: warning alerts on 1 host of db (db-1) (flapping). Status: resolved. Flapping.`
- Acceptance criteria:
  - [ ] Given no `ANTHROPIC_API_KEY`, when summaries are produced, then every incident gets the template summary, no network call is made, and identical input gives an identical summary.
  - [ ] Given reference fixture A, then the template summary equals exactly the fixture A string above.
  - [ ] Given reference fixture B, then the template summary equals exactly the fixture B string above (so it ends with `Flapping.`).
  - [ ] Given an incident with 1 unique alert on 1 host, then the template contains `1 alert on 1 host` and never `(s)`.
  - [ ] Given LLM mode with a stubbed client that raises an error or times out, then the template summary is returned and the process does not fail.
  - [ ] Given LLM mode with a stubbed client that returns 600 characters, then the template summary is returned. If the stub returns 200 characters, that text is used, with newlines replaced by spaces.
  - [ ] Every summary is at most 400 characters and contains no `\n`.
  - [ ] The test suite passes with no API key and no network access.

#### REQ-07 One run command and one test command (README) + project docs
- Description: The README documents setup, exactly one run command (it starts the API on the bundled dataset) and exactly one test command, plus the grouping rules (REQ-03), the severity table (REQ-04), the flapping rule (REQ-08), and the env vars. `CLAUDE.md` exists at the repo root, says how the project works, and points to `AGENTS.md`.
- Acceptance criteria:
  - [ ] Given a clean checkout, when the README's setup steps are followed and then the run command is executed, then `GET http://127.0.0.1:8000/incidents` returns 200 with a non-empty array and no API key is needed.
  - [ ] When the README's test command is executed, then pytest runs and exits 0.
  - [ ] The README contains sections that describe grouping rules, severity rules and flapping, with the same constants as the code (G = 10 min, flap window = 60 min, >= 3 cycles, >= 3 hosts).
  - [ ] `CLAUDE.md` and `AGENTS.md` exist at the repo root, and `CLAUDE.md` references `AGENTS.md`.

#### REQ-08 Flapping detection (stretch)
- Description: For each alert key, split its events (open and `ok`, in time order) into sessions where consecutive events are at most F = 60 minutes apart. A session that has >= 3 **cycles** is flapping. A cycle is an open event immediately followed (for that key) by an `ok` event. A flapping session becomes **one** incident with `flapping: true`, containing all events of that session. Those events are removed from normal grouping (REQ-03). Severity follows REQ-04, and status follows REQ-03 rule 4. F and the threshold of 3 are named constants.
- Acceptance criteria:
  - [ ] Given key `(db, db-1, replication_lag)` with the sequence `warning, ok, warning, ok, warning, ok` every 5 minutes, then exactly 1 incident exists for these events, with `flapping = true`, `alert_count = 6` and `status = resolved`.
  - [ ] Given the same pattern with only 2 cycles, then `flapping = false` and the events are grouped by REQ-03.
  - [ ] Given 3 cycles where the gap between the 2nd and 3rd cycle is 61 minutes, then no incident is flapping.
  - [ ] Given a flapping key and, at the same time, a non-flapping alert of the same service on another host, then the flapping key is its own incident and the other alert is in a separate non-flapping incident.
  - [ ] Given 4 cycles ending in an open event, then the result is 1 flapping incident with `status = open`.

#### REQ-09 Synthetic, reproducible dataset
- Description: A generator script `data/generate_alerts.py` with a fixed seed (default 42, overridable with `--seed`) writes `data/alerts.jsonl` following the schema above. The generated file is committed. The dataset must contain the patterns below so the demo is meaningful. Tests for grouping, severity and flapping use **hand-written fixtures in `tests/`**, not the generated file, so the generator cannot bias the logic tests.
- Acceptance criteria:
  - [ ] When `python data/generate_alerts.py` runs twice, then the two outputs are byte-identical, and they are identical to the committed `data/alerts.jsonl`.
  - [ ] The file has >= 200 lines over a span of >= 4 hours and covers >= 5 services, and every line is valid under REQ-01 (rejected count 0).
  - [ ] It contains at least: one set of >= 3 exact duplicate lines; one burst (same service, >= 3 hosts, `critical`, within 5 min); one related-checks group (same service, >= 2 checks, within 10 min); one flapping key (>= 3 cycles within 60 min); one orphan `ok`, defined as an `ok` line whose alert key has no non-`ok` line earlier in the file's timestamp order; and isolated low-severity noise, defined as >= 5 lines with severity `warning` or `info` such that no other line of the same service has a timestamp within 10 minutes before or after it.
  - [ ] Given the committed dataset, when incidents are built, then at least one incident each exists with SEV1, flapping = true, and duplicate_count > 0. A smoke test checks this.

### Constraints
- Stack: Python >= 3.11, FastAPI + uvicorn, pytest (+ httpx for TestClient), `anthropic` SDK (optional at runtime: the code must work in template mode when no key is set). CLI uses stdlib `argparse`. Packaging is via `pyproject.toml` with no other runtime dependencies. Any extra dependency must be justified in the plan.
- Architecture (recorded in docs/ARCHITECTURE.md): package `src/incident_triage/` with modules `ingest`, `flapping`, `grouping`, `severity`, `summary`, `service`, `api`, `cli`. Dependencies flow one way: ingest -> flapping -> grouping -> severity -> summary -> service -> api/cli (`grouping` calls `flapping`; `flapping` imports only `ingest` models). `service` is the facade (build, sort, filter, find, JSON serialization, summary wiring) and is the only package module `api` and `cli` import (`cli` also imports `api` for `serve`). The api and cli layers hold no business logic. Tests go in `tests/`. The dataset and its generator go in `data/`.
- Determinism: all logic except LLM mode is pure and deterministic. There is no wall-clock dependency in grouping/severity/flapping.
- Security:
  - The API binds to `127.0.0.1` by default and has no auth (local tool).
  - The API key is read only from the environment and is never logged or returned.
  - Alert text sent to the LLM is treated as untrusted data (prompt-injection aware), and LLM output is length-checked before use.
  - Only alert fields are sent to the external API (no other files).
- Performance: loading the bundled dataset and building incidents in template mode targets < 2 s on a laptop. The automated check (smoke test, `time.perf_counter`) asserts < 5 s, a generous bound so the test is not flaky on slow machines. The tests must not use the network.
- Time: about 4h total, hard cap 5h. If the timebox is at risk, cut LLM mode polish first, then the CLI table formatting. Never cut tests for grouping/severity/flapping.

### Assumptions (decided by leader; override if wrong)
1. Close/resolved is represented by `severity: "ok"` on the same `(service, host, check)` key. There is no separate state field, so the input stays at the six fields in the brief.
2. Grouping never crosses services, and the window is a 10-minute gap (session window), not fixed buckets.
3. "Deduplicate" means all six fields are identical. Near-identical repeats are handled by grouping, not by dedup.
4. Thresholds: 3 distinct hosts for "multi-host", F = 60 min, 3 cycles for flapping.
5. The run command starts the HTTP API (`serve`) on the bundled dataset. The CLI is the secondary interface.
6. Incident ids are positional (`INC-0001`...) and only stable for the same input file.

### Open questions
- None blocking. Assumptions 1-6 above are the leader's defaults and can be changed before PLAN.
