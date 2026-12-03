

# Tasks incident-triage

<!-- One section per task. Every requirement in spec.md must be covered by at least one task and every task must cover at least one requirement. -->
<!-- Coverage: REQ-01 T-02,T-08 | REQ-02 T-03,T-07 | REQ-03 T-03,T-05 | REQ-04 T-04 | REQ-05 T-07,T-08 | REQ-06 T-06,T-07 | REQ-07 T-01,T-10 | REQ-08 T-05 | REQ-09 T-09 -->
<!-- Dependency chain (acyclic): T-01 -> T-02 -> T-03 -> T-04 -> T-05 -> T-06 -> T-07 -> T-08 -> T-09 -> T-10 -->

### T-01 Scaffolding: bootstrap commit, branch, pyproject, package skeleton
- Covers: REQ-07
- Acceptance:
  - Coverage note: this task covers the REQ-07 parts "`CLAUDE.md` and `AGENTS.md` exist at the repo root" (committed here) and "the test command runs pytest and exits 0" (set up here). REQ-01 is not claimed; it is covered by T-02 and T-08.
  - Git, root commit: the bootstrap files are untracked today and the developer commits them. Order: write `.gitignore` with the editor tool; run `git status -sb` and confirm `.claude/settings.local.json` is not listed; run `git add -A` (no paths named, because the hook rejects mutating commands whose text matches `docs/`, `AGENTS.md`, `.claude/` or `specs/*(spec|plan).md`); run `git commit -m "chore: bootstrap repository"`. `git log --oneline` on `main` shows exactly that one commit, and `git show --stat HEAD` lists `AGENTS.md`, `CLAUDE.md`, the docs and specs files, `.claude/` files except `settings.local.json`, the challenge file and `.gitignore`.
  - Branch: `git switch -c feat/incident-triage`; then `git rev-parse --abbrev-ref HEAD` prints `feat/incident-triage`.
  - No commit message on the branch contains `docs/`, `AGENTS.md`, `.claude/`, `spec.md` or `plan.md`.
  - `.gitignore` lists `.venv/`, `__pycache__/`, `*.egg-info/`, `.pytest_cache/`, `.env`, `.claude/settings.local.json`.
  - `pyproject.toml`: requires-python >= 3.11, src layout, runtime deps only `fastapi` and `uvicorn`, extras `llm = [anthropic]` and `dev = [pytest, httpx, anthropic]`, `[tool.pytest.ini_options] testpaths = ["tests"]`.
  - `src/incident_triage/` has `__init__.py`, `__main__.py` and empty module stubs `ingest.py flapping.py grouping.py severity.py summary.py service.py api.py cli.py`. `tests/` exists.
  - After the user runs the setup command from AGENTS.md (the developer asks via QUESTION -> leader, because the hook blocks pip install), `python -c "import incident_triage"` exits 0, and `pytest` exits 0 with a trivial `tests/test_smoke_import.py`.
- Depends on: none
- Reviewers: reviewer, security-reviewer
- Status: done

### T-02 Ingest: load, validate, parse to UTC, sort, shared models and helpers
- Covers: REQ-01
- Acceptance:
  - `pytest tests/test_ingest.py` passes with hand-written fixtures covering:
    - 3 valid lines give 3 alerts with tz-aware UTC timestamps; a `+02:00` offset is converted to UTC.
    - The 5-line mixed file (malformed JSON, missing host, severity `fatal`, naive timestamp) gives 1 alert, rejected == 4, and no exception.
    - Out-of-order lines come back ascending, and ties keep file order.
    - A blank line is ignored and not counted.
    - Extra fields are ignored. Empty `service`/`host`/`check` or non-string fields are invalid.
    - A missing path raises `FileNotFoundError`.
    - `format_ts` gives `YYYY-MM-DDTHH:MM:SSZ`.
    - `plural(1, "host") == "1 host"`, `plural(3, "host") == "3 hosts"`, `plural(1, "alert") == "1 alert"`, `plural(0, "alert") == "0 alerts"`.
    - `resolve_alerts_path` precedence: `--file` > `INCIDENT_TRIAGE_ALERTS` > `data/alerts.jsonl`.
  - `ingest.py` defines the frozen dataclasses `Alert` (six fields, `key`, `is_open`) and `UniqueAlert(alert, count)`. `UniqueAlert` lives here so `flapping` can use it while importing only `ingest` (no cycle with `grouping`).
  - The module imports only stdlib and reads no env vars directly (env passed in).
- Depends on: T-01
- Reviewers: reviewer, security-reviewer
- Status: done

### T-03 Grouping: exact dedup, per-service gap grouping, ok handling, status, ids
- Covers: REQ-02, REQ-03
- Acceptance:
  - `pytest tests/test_grouping.py` passes with hand-written fixtures for every REQ-02 and REQ-03 criterion:
    - Same line x4 gives alert_count 4, unique 1, duplicates 3, and count 4 on the unique alert.
    - Alerts differing only in message, or by 1 s, stay 2 unique.
    - 3 hosts at 10:00/10:02/10:04 give 1 group with sorted hosts.
    - 10:00 and 10:10 give 1 group; 10:00 and 10:10:01 give 2.
    - 2 checks 3 min apart give 1 group with sorted checks.
    - `web` and `db` at the same time give 2 groups.
    - An orphan `ok` creates no group, is in none, and does not change any `last_seen`.
    - `warning` 10:00, `ok` 10:08, `warning` 10:17 on `(web, web-1, cpu)` give 1 group with first_seen 10:00, last_seen 10:17, status open; without the `ok`, 2 groups.
    - The resolved/open status rules hold.
    - The same input twice gives identical ids and contents.
    - Ids are `INC-0001`... ordered by (first_seen, service, smallest key).
  - `dedupe(alerts) -> list[UniqueAlert]` and `build_groups(alerts) -> list[Group]` exist. The `Group` frozen dataclass carries a `flapping: bool` field that defaults to `False`; a test asserts every group built in this task has `flapping is False`. T-04 uses this flag for the reason suffix and T-05 sets it.
  - `GROUP_GAP` is a named module constant. There is no wall clock and no env access.
  - Flapping integration is a call point that T-05 fills in. Until then it returns no flapping sessions and all events go through normal grouping.
- Depends on: T-02
- Reviewers: reviewer
- Status: done

### T-04 Severity rule table and reason
- Covers: REQ-04
- Acceptance:
  - `pytest tests/test_severity.py` passes with hand-written fixtures for every REQ-04 criterion:
    - critical x3 hosts gives SEV1 `critical-multi-host:`.
    - critical x2 hosts gives SEV2 `critical:`.
    - error x3 hosts gives SEV2 `error-multi-host:`.
    - Single error gives SEV3 `error:`.
    - warning x3 hosts gives SEV3 `warning-multi-host:`.
    - warning on 1 host + info gives SEV4 `low:`; only info gives SEV4 with `low: info alerts on ...`.
    - critical x5 duplicates on 1 host gives SEV2.
    - critical on web-1, web-2, web-3 of `web` gives exactly `critical-multi-host: critical alerts on 3 hosts of web (web-1, web-2, web-3)`.
    - single error on api-1 of `api` gives exactly `error: error alerts on 1 host of api (api-1)`.
    - No reason contains `host(s)`.
    - `ok` events are ignored for severity.
    - A `Group` constructed with `flapping=True` (warning/ok on db-1 of `db`) gives exactly `low: warning alerts on 1 host of db (db-1) (flapping)`.
  - `MULTI_HOST_THRESHOLD = 3` is a named constant, and rules are an ordered table.
  - `score(group) -> Incident` maps a group to the `Incident` model (every spec field except `summary`). `severity.py` does not build, sort, filter or serialize, and imports no `summary`/`service`/`api`/`cli`.
- Depends on: T-03
- Reviewers: reviewer
- Status: done

### T-05 Flapping detection and integration with grouping
- Covers: REQ-08, REQ-03
- Acceptance:
  - `pytest tests/test_flapping.py` passes with hand-written fixtures for every REQ-08 criterion:
    - warning/ok x3 every 5 min gives exactly 1 incident, flapping true, alert_count 6, resolved.
    - 2 cycles give flapping false, and the events are grouped by REQ-03.
    - 3 cycles with a 61-min gap between the 2nd and 3rd give no flapping.
    - A flapping key plus a concurrent same-service alert on another host give 2 incidents, only one of them flapping.
    - 4 cycles ending in an open event give 1 flapping incident with status open.
  - The integration follows plan.md exactly: dedup, then `flapping.split_flapping(unique alerts)`, then REQ-03 grouping on the remaining events, then status for all, then ids over all groups. A test asserts that no event appears in both a flapping and a normal group.
  - `FLAP_WINDOW = 60 min` and `FLAP_MIN_CYCLES = 3` are named constants. `flapping.py` imports only from `incident_triage.ingest` (checked by a test that parses its imports with `ast`).
  - All earlier tests still pass (`pytest`).
- Depends on: T-04
- Reviewers: reviewer
- Status: done

### T-06 Summary: exact template, LLM mode with stubbed client, lazy cache
- Covers: REQ-06
- Acceptance:
  - `pytest tests/test_summary.py` passes with no `ANTHROPIC_API_KEY` and no network (env is injected, never read from the real environment in tests). It covers:
    - With no key, the template is used, the stub factory is never called, and output is identical across runs.
    - Spec reference fixture A gives exactly `[SEV1] web: 3 alerts on 3 hosts (http_5xx_rate) from 10:00 to 10:04 UTC. Reason: critical-multi-host: critical alerts on 3 hosts of web (web-1, web-2, web-3). Status: open.`
    - Spec reference fixture B gives exactly `[SEV4] db: 6 alerts on 1 host (replication_lag) from 10:00 to 10:25 UTC. Reason: low: warning alerts on 1 host of db (db-1) (flapping). Status: resolved. Flapping.`
    - An incident with 1 unique alert on 1 host gives a template containing `1 alert on 1 host` and no `(s)`.
    - A template over 400 characters is cut to 397 + `...`.
    - `INCIDENT_TRIAGE_SUMMARY=template` with a key set never calls the client.
    - A stub that raises, or raises a timeout, falls back to the template without crashing.
    - A stub returning 600 chars falls back to the template. A stub returning 200 chars with newlines is used with the newlines replaced by spaces. Empty text falls back.
    - The cache calls the stub only once per incident id.
    - The prompt contains at most 10 unique messages, quoted as data.
    - Every summary is <= 400 chars and contains no `\n`.
  - The default model is `claude-haiku-5-5`, overridable via `INCIDENT_TRIAGE_MODEL`. The client is built with timeout 10 s and `max_retries=0`. `anthropic` is imported lazily, and an `ImportError` means template mode.
  - The API key never appears in logs, exceptions or return values. A test checks that a fake key string is absent from summaries and from captured logs.
  - `summary.py` contains no JSON serializer and imports no `service`/`api`/`cli`.
- Depends on: T-05
- Reviewers: reviewer, security-reviewer
- Status: done

### T-07 Service facade: build, sort, filter, find, serializer, summary wiring
- Covers: REQ-02, REQ-05, REQ-06
- Acceptance:
  - `pytest tests/test_service.py` passes with hand-written fixtures and an injected env without `ANTHROPIC_API_KEY`:
    - `build_incidents(alerts)` runs grouping (with flapping) and severity and returns incidents with ids `INC-0001`...
    - `sort_incidents` orders by severity ascending (SEV1 first), then first_seen, then id.
    - `filter_incidents(severity=..., service=...)` combines with AND, exact service match; unknown service gives `[]`.
    - `find_incident` returns the incident or `None`.
    - `incident_to_dict(..., include_alerts=False)` has every spec Incident field except `alerts`; with `include_alerts=True` it has `alerts` sorted by timestamp, each with the six fields and `count`. Same line x4 shows one alert with `count = 4` (REQ-02 show criterion). Timestamps use the `Z` format.
    - `load_service(path, env)` raises `FileNotFoundError` for a missing path and exposes `rejected` for invalid lines.
    - `list_incidents` / `get_incident` fill `summary` through one cached `Summarizer`; with no key the summary equals `template_summary` and a stub client factory is never called.
  - `service.py` re-exports `resolve_alerts_path`, so api and cli need no other package module.
- Depends on: T-06
- Reviewers: reviewer, security-reviewer
- Status: done

### T-08 API (FastAPI) and CLI (argparse) on the service facade
- Covers: REQ-05, REQ-01
- Acceptance:
  - `pytest tests/test_api.py` passes using `TestClient` on `create_app(svc)` with a hand-written fixture dataset and template mode:
    - `GET /incidents` returns 200, sorted, with every field except `alerts`.
    - `?severity=SEV1` and `&service=web` filters work.
    - `SEV9` and `sev1` give 422.
    - An unknown service gives 200 `[]`.
    - `GET /incidents/INC-0001` returns 200 with alerts sorted, each with `count`.
    - `INC-9999` gives 404 with JSON `detail`.
  - `pytest tests/test_cli.py` passes (env without `ANTHROPIC_API_KEY`):
    - `list --severity SEV2 --json` exits 0 and its JSON equals the API response for the same filter and file (template mode).
    - `show INC-9999` exits 1 with `incident not found: INC-9999` on stderr.
    - The table has exactly one header line, then exactly one line per incident in list order, each with id, severity, service, host count, alert_count, status, flapping and first_seen. A filter with no matches prints only the header and exits 0.
    - A file with 4 invalid lines prints `skipped 4 invalid lines` on stderr and exits 0, for `list` and `show`.
    - A missing `--file` path exits non-zero with exactly one stderr line naming the path and no `Traceback`, for `list`, `show` and `serve`; for `serve`, a monkeypatched `uvicorn.run` is asserted not called.
    - `serve` with a valid file calls a monkeypatched `uvicorn.run` with host `127.0.0.1` and port 8000 by default, and with the given `--host`/`--port` when passed (no real server in tests).
    - `INCIDENT_TRIAGE_ALERTS` is honoured.
  - A test parses `api.py` and `cli.py` with `ast` and asserts the only `incident_triage` modules imported are `service` (and `api` in `cli`). api.py and cli.py contain no grouping, severity, filter or sort logic.
- Depends on: T-07
- Reviewers: reviewer, security-reviewer
- Status: in-progress

### T-09 Synthetic dataset generator, committed data/alerts.jsonl, smoke test
- Covers: REQ-09
- Acceptance:
  - `python data/generate_alerts.py` (seed 42 by default, `--seed`, `--output`) uses only the stdlib, a fixed base time and no wall clock. It writes `data/alerts.jsonl`, which is committed.
  - `pytest tests/test_dataset.py` passes and checks:
    - Two generations to temporary paths are byte-identical to each other and to the committed file.
    - >= 200 lines over >= 4 h, >= 5 services, and rejected == 0.
    - The required patterns are present: >= 3 identical lines; a critical burst on >= 3 hosts of one service within 5 min; >= 2 checks of one service within 10 min; a key with >= 3 cycles within 60 min; an orphan `ok` (an `ok` line whose key has no non-`ok` line earlier in timestamp order); >= 5 isolated `warning`/`info` lines (no other line of the same service within 10 minutes before or after).
    - Built incidents include at least one SEV1, one flapping and one with duplicate_count > 0.
    - Load + build in template mode takes < 5 s (`time.perf_counter`; generous bound for the < 2 s target).
    - `TestClient` `GET /incidents` on the bundled dataset returns 200 with a non-empty array and no key.
  - The grouping, severity and flapping test modules do not read `data/alerts.jsonl`.
- Depends on: T-08
- Reviewers: reviewer
- Status: todo

### T-10 README and project docs
- Covers: REQ-07
- Acceptance:
  - `README.md` contains:
    - Setup steps (same as AGENTS.md).
    - Exactly one run command, `python -m incident_triage serve`, which serves the bundled dataset on 127.0.0.1:8000 with no key.
    - Exactly one test command, `pytest`.
    - Sections for Grouping rules (including that an attached `ok` extends the window), Severity rules (the table and reason format) and Flapping, with G = 10 min, flap window = 60 min, >= 3 cycles, >= 3 hosts, matching the code constants.
    - The env vars `ANTHROPIC_API_KEY`, `INCIDENT_TRIAGE_SUMMARY`, `INCIDENT_TRIAGE_MODEL` (default `claude-haiku-5-5`) and `INCIDENT_TRIAGE_ALERTS`.
    - CLI usage examples, including `--file` on `list`, `show` and `serve`.
    - How to regenerate the dataset.
  - Following the README on a clean checkout, then running the run command, makes `GET http://127.0.0.1:8000/incidents` return 200 with a non-empty array (the reviewer verifies this manually; it is also covered by the T-09 smoke test).
  - `pytest` exits 0.
  - `CLAUDE.md` and `AGENTS.md` exist at the root, and `CLAUDE.md` references `AGENTS.md`. `CLAUDE.md` is updated with non-obvious learnings, if any.
  - Optional: a test asserts that the README constants match the code constants.
- Depends on: T-08, T-09
- Reviewers: reviewer
- Status: todo


### Status
Valid `Status` values and who sets them:

- `todo`: pending. (leader)
- `in-progress`: the developer is working on it. (developer)
- `blocked`: the developer has a question for the leader and is waiting for an answer. (developer)
- `in-review`: implemented; waiting for all `Reviewers`. (developer)
- `changes-requested`: a reviewer asked for corrections; goes back to `in-progress` when the developer picks them up. (leader / orchestrator)
- `done`: all assigned `Reviewers` approved (REVIEW_OK in status.md). (leader)

Flow: `todo → in-progress → blocked → in-review → changes-requested → done`.
Available reviewers: `reviewer`, `security-reviewer` (or others added later).
