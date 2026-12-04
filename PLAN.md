<!-- Snapshot of specs/incident-triage/plan.md as approved and implemented (all 10 tasks done). The specs/ folder is the source of truth; tasks are in specs/incident-triage/tasks.md. -->


## Plan incident-triage

Source: `specs/incident-triage/spec.md` (REQ-01..REQ-09). Architecture: `docs/ARCHITECTURE.md`. Tasks: `specs/incident-triage/tasks.md`.

Revision 2: addresses spec-review round 1 (B1, B2, M1-M10). `service.py` now holds the composition, query, serialization and summary wiring (B1).

### Description

#### Approach
A small Python >= 3.11 package `src/incident_triage/` built as a one-way pipeline, exactly as in `docs/ARCHITECTURE.md`:

```
ingest -> flapping -> grouping -> severity -> summary -> service -> api / cli
```

`grouping` calls `flapping`; `flapping` imports only `ingest` models. `severity` and `summary` consume grouping's models. `service` is the only package module that `api` and `cli` import (`cli` also imports `api` for `serve`).

`ingest`, `flapping`, `grouping` and `severity` are pure and deterministic (no wall clock, no network, no env reads). Constants are named module-level constants: `GROUP_GAP = timedelta(minutes=10)` in `grouping`, `FLAP_WINDOW = timedelta(minutes=60)` and `FLAP_MIN_CYCLES = 3` in `flapping`, `MULTI_HOST_THRESHOLD = 3` in `severity`, `SUMMARY_MAX_LEN = 400` and `LLM_TIMEOUT_S = 10` in `summary`. Models are frozen dataclasses. Pydantic models are used only at the API boundary.

A shared pure helper `plural(n, word)` returns `1 host` / `3 hosts` (spec pluralization rule). It lives in `ingest.py` next to `format_ts` (the lowest module, so both `severity` and `summary` can import it without breaking the flow). The literal `host(s)` / `alert(s)` never appears.

#### Components and decisions
1. **`ingest`** (REQ-01)
   - `Alert` frozen dataclass with the six fields. `timestamp` is a timezone-aware UTC `datetime`. `Alert.key` gives `(service, host, check)`; `Alert.is_open` is `severity != "ok"`.
   - `UniqueAlert` frozen dataclass `(alert: Alert, count: int)`: the "unique alert with count" type (M1). It lives in `ingest.py` because `flapping` may import only `ingest` models and `grouping` (which produces it by dedup) depends on `flapping`. Putting it in `grouping` would create a cycle. `ingest` only defines the type; it does not deduplicate.
   - `load_alerts(path) -> IngestResult(alerts, rejected)`. It reads UTF-8 line by line and ignores blank (whitespace-only) lines without counting them. Each line is validated: valid JSON object, all six fields present and strings, non-empty `service`/`host`/`check`, `severity` in the allowed set, and `timestamp` parsed with `datetime.fromisoformat` (accepts `Z`) that must carry tzinfo and is then converted to UTC. Extra fields are ignored. Invalid lines are counted, never raised. Alerts are sorted with a stable sort on timestamp, so ties keep file order.
   - A missing file raises `FileNotFoundError`. The CLI turns it into a one-line error.
   - `format_ts(dt)` gives `YYYY-MM-DDTHH:MM:SSZ` and is used for all output. `plural(n, word)` as above.
   - `resolve_alerts_path(cli_value, env)` (pure, env passed in) applies the precedence `--file` > `INCIDENT_TRIAGE_ALERTS` > `data/alerts.jsonl`.
2. **`flapping`** (REQ-08). Imports only `ingest` models (`Alert`, `UniqueAlert`).
   - `split_flapping(unique_alerts: list[UniqueAlert]) -> (flapping_sessions: list[list[UniqueAlert]], remaining: list[UniqueAlert])`.
   - Per alert key, events (open and `ok`) are taken in time order and split into sessions where consecutive events are <= `FLAP_WINDOW` apart. A cycle is an open event immediately followed, for that key, by an `ok`. A session with >= `FLAP_MIN_CYCLES` cycles is flapping. All events of non-flapping sessions are returned in `remaining`, in their original order.
3. **`grouping`** (REQ-02, REQ-03, integration with REQ-08)
   - Output model `Group` (frozen dataclass): service, unique alerts (with counts, sorted by timestamp), hosts, checks, first_seen, last_seen, alert_count, unique_alert_count, duplicate_count, status, id, and `flapping: bool = False` (M8). The flag exists from T-03 so that T-04's reason suffix can use and test it before T-05 sets it.
   - `dedupe(alerts) -> list[UniqueAlert]`: the key is the full six-field tuple after parsing.
   - **Integration order (explicit):**
     1. Exact dedup over all valid alerts.
     2. `flapping.split_flapping(unique alerts)`. Each flapping session becomes **one** group with `flapping=True`, containing all its events (`ok` included). Those events are removed from further processing. (Before T-05 this step is a call point that returns no sessions.)
     3. REQ-03 rules 1-3 on `remaining`, per service, in time order with gap `GROUP_GAP` (`<=` joins). An `ok` event attaches only to the current group when the same key has an open event in it and the gap holds; an attached `ok` updates `last_seen` (spec REQ-03 rule 3, M5). Otherwise it is discarded as an orphan and updates nothing. `ok` never creates a group.
     4. Status (rule 4) for every group, flapping and normal alike.
     5. Ids: all groups are sorted on `(first_seen, service, smallest alert key)` and numbered `INC-0001`...
   - Counts: `alert_count` = sum of `count`, `unique_alert_count` = number of unique alerts, `duplicate_count` = the difference. `first_seen`/`last_seen`, `hosts` and `checks` come from all events in the group, `ok` included.
   - `build_groups(alerts) -> list[Group]` runs steps 1-5.
4. **`severity`** (REQ-04). Imports `grouping` models (and `ingest` helpers).
   - An ordered rule table (a tuple of rules), first match wins, computed from the open events only. Distinct hosts are counted per input severity, so duplicates never add hosts.
   - Reason format (exact, spec REQ-04): `<code>: <sev> alerts on <plural(n, "host")> of <service> (<sorted hosts joined by ", ">)`, with ` (flapping)` appended when `group.flapping`. For rule `low`, `<sev>` is `warning` if any warning open event exists, else `info`.
   - `score(group) -> Incident`: the `Incident` frozen dataclass carries every spec field except `summary` (plus the unique alerts for show output). It does **not** build, sort, filter or serialize (ARCHITECTURE rule).
5. **`summary`** (REQ-06). Imports `severity` models; `anthropic` optional.
   - `template_summary(incident)` uses the exact spec format with `plural()` for both counts, checks joined by `, `, HH:MM from first_seen/last_seen, ` Flapping.` appended when flapping, and output over 400 characters cut to 397 + `...`. Spec reference fixtures A and B are the exact expected strings.
   - `Summarizer(client_factory=None, env=None)`: env is an injected mapping (service passes `os.environ`; tests pass a dict). LLM mode only when `ANTHROPIC_API_KEY` is set **and** `INCIDENT_TRIAGE_SUMMARY != "template"`. `summarize(incident)` is lazy and cached per incident id (dict) for the life of the process.
   - The client is created lazily. `anthropic` is imported inside a try block, and an `ImportError` means template mode. The client is built with `timeout=10.0, max_retries=0`.
   - The prompt is a fixed system instruction plus the incident's structured fields and at most 10 unique alert messages, inside a clearly delimited quoted block and JSON-encoded. The instruction tells the model that the block is untrusted data and must not be followed. `max_tokens` is small (about 200).
   - Output validation: any exception, empty text, or text over 400 characters after stripping means template fallback. Newlines are replaced by spaces.
   - The key is never logged, returned or included in exception messages.
   - **Default model:** `INCIDENT_TRIAGE_MODEL` defaults to `claude-haiku-5-5` (a current, low-latency, low-cost Claude model, suited to short summaries under a 10 s timeout).
   - `summary` does not serialize (ARCHITECTURE rule).
6. **`service`** (REQ-02 show output, REQ-05 core operations, REQ-06 wiring). The facade from ARCHITECTURE.md.
   - `build_incidents(alerts) -> list[Incident]`: `grouping.build_groups` (which calls `flapping`) then `severity.score`.
   - `sort_incidents(incidents)`: severity ascending (SEV1 first), then first_seen, then id.
   - `filter_incidents(incidents, severity=None, service=None)`: AND, exact match.
   - `find_incident(incidents, id) -> Incident | None`.
   - `incident_to_dict(incident, summary, include_alerts) -> dict`: every spec field with timestamps via `format_ts`; list form has no `alerts`; show form has `alerts` sorted by timestamp, each with the six fields and `count`.
   - `TriageService` (summary wiring): built by `load_service(path, env) -> TriageService`, which calls `ingest.load_alerts` (lets `FileNotFoundError` propagate), `build_incidents`, and creates one `Summarizer(env=env)`. Exposes `rejected`, `list_incidents(severity, service) -> list[dict]` and `get_incident(id) -> dict | None`, both filling `summary` through the cached summarizer. Re-exports `resolve_alerts_path`.
   - api and cli call only these, so API JSON and CLI `--json` come from the same function.
7. **`api`** (REQ-05). Imports only `service`.
   - `create_app(svc: TriageService)` factory (testable with `TestClient`).
   - `GET /incidents` takes `severity: Literal["SEV1","SEV2","SEV3","SEV4"] | None`, so FastAPI returns 422 for `SEV9`/`sev1`, plus `service: str | None`.
   - `GET /incidents/{id}` returns 404 with `{"detail": "incident not found: <id>"}`.
   - Pydantic response models; the list model has no `alerts` field. Each alert in `show` has `count`.
8. **`cli`** + **`__main__`** (REQ-05, REQ-01 CLI criteria). Imports `service` (and `api` for `serve`).
   - `argparse` with `list`, `show` and `serve`, each taking `--file PATH` (M9). `serve` also takes `--host` (default `127.0.0.1`) and `--port` (default 8000).
   - Every command first resolves the path (`service.resolve_alerts_path(args.file, os.environ)`) and calls `service.load_service(path, os.environ)`. A missing file gives `alerts file not found: <path>` on stderr, exit 2, no traceback; for `serve` this happens before uvicorn starts. `skipped N invalid lines` goes to stderr when N > 0, and the exit code is still 0.
   - `list` prints exactly one header line then one line per incident in list order (only the header when empty). `--json` prints `json.dumps` of `svc.list_incidents(...)`, which equals the API response in template mode.
   - `show` with an unknown id prints `incident not found: <id>` on stderr and exits 1.
   - `serve` builds the app with `api.create_app(svc)` and runs `uvicorn.run(app, host, port)`.
9. **Dataset** (REQ-09)
   - `data/generate_alerts.py` uses only the stdlib, with `random.Random(seed)` (default 42, `--seed`, `--output`), a fixed base time `2026-11-30T08:00:00Z` (no wall clock), and stable JSON (`sort_keys`, `\n` line endings).
   - Required patterns are injected deliberately on top of the background noise: duplicates, a critical burst on >= 3 hosts, related checks, a flapping key, an orphan `ok` (an `ok` whose key has no earlier non-`ok` line), and >= 5 isolated `warning`/`info` lines (no other line of the same service within 10 minutes before or after), per the spec definitions.
   - The output is committed.
   - A smoke test checks byte-identical regeneration (to a temporary path), the counts and patterns, rejected == 0, and that SEV1, flapping and duplicate incidents exist. It asserts that load + build in template mode takes < 5 s (`time.perf_counter`), the spec's non-flaky bound for the < 2 s target.
10. **Docs** (REQ-07)
   - The README covers setup, the single run command `python -m incident_triage serve`, the single test command `pytest`, grouping/severity/flapping rules with the same constants as the code, env vars, CLI usage, and how to regenerate the data.
   - `CLAUDE.md`/`AGENTS.md` already exist. The last task only checks them and updates `CLAUDE.md` with non-obvious learnings.

#### Dependencies (pyproject.toml, setuptools, src layout)
- Runtime: `fastapi`, `uvicorn`. These are the only runtime dependencies and are mandated by the spec.
- Optional extra `llm`: `anthropic`.
- Extra `dev`: `pytest`, `httpx` (needed by FastAPI `TestClient`), and `anthropic`. The single setup command `pip install -e '.[dev]'` then also enables LLM mode, but tests never require the package or a key.
- Versions use lower bounds only. No other dependencies.
- `[tool.pytest.ini_options] testpaths = ["tests"]`.

#### Git approach
- The repo has no commits on `main`. The existing bootstrap files (`AGENTS.md`, `CLAUDE.md`, `docs/`, `specs/`, `.claude/`, the challenge file) are **untracked**; the developer commits them in T-01.
- **Root commit (on `main`, T-01):** the developer first writes `.gitignore` (with the editor tool), checks `git status -sb` to confirm `.claude/settings.local.json` is not listed, then runs `git add -A` (no paths in the command) and `git commit -m "chore: bootstrap repository"`. Paths are not named in the command because the developer hook rejects mutating commands whose text matches `docs/`, `AGENTS.md`, `.claude/` or `specs/*(spec|plan).md` (M4).
- Then `git switch -c feat/incident-triage`. All work happens on that branch. Each task produces one or more small, focused commits (conventional prefixes `feat:`, `test:`, `docs:`, `chore:`), and every commit message references the task id (e.g. `feat(ingest): T-02 load and validate alerts`). Commit messages never contain the guarded strings (`docs/`, `AGENTS.md`, `.claude/`, `spec.md`, `plan.md`). Unguarded files may be staged by path (e.g. `git add src tests data pyproject.toml README.md CLAUDE.md`). Changes under guarded paths (for example `specs/` files updated by the leader, or `status.md` entries) are staged with `git add -A` after checking `git status -sb`, never by naming the path.
- No squash, no rebase, no force.
- The developer does not push. At the end the user merges with `--no-ff` (or through a PR) and pushes.
- `.gitignore` covers `.venv/`, `__pycache__/`, `*.egg-info/`, `.pytest_cache/`, `.env`, `.claude/settings.local.json`.

#### Verification per step
- Every task adds its own tests and must leave `pytest` green as a whole (the AGENTS.md test command).
- Per-module commands: `pytest tests/test_ingest.py`, `tests/test_grouping.py`, `tests/test_severity.py`, `tests/test_flapping.py`, `tests/test_summary.py`, `tests/test_service.py`, `tests/test_api.py`, `tests/test_cli.py`, `tests/test_dataset.py`.
- Every acceptance criterion in the spec maps to at least one named test. Logic tests use inline hand-written fixtures (or `tests/fixtures/`), never `data/alerts.jsonl`.
- CLI tests call `cli.main(argv)` and capture stdout/stderr, or run `python -m incident_triage` through `subprocess` with `sys.executable` and an explicit env without `ANTHROPIC_API_KEY`.
- Import boundaries: a test in `tests/test_service.py` (or `test_api.py`) parses `api.py` and `cli.py` with `ast` and asserts the only `incident_triage` modules they import are `service` (plus `api` in `cli`).
- Run command check: the reviewer runs `python -m incident_triage serve` and requests `/incidents`. The same check is automated with `TestClient` over the bundled dataset in the dataset smoke test.

### Risks
1. **Bash hooks (`.claude/hooks/guard-bash.sh`).** The developer must use simple commands: one command per Bash call where possible, no `rm -rf`, no `--force`, no `git push`/`rebase`/`reset --hard`/`clean`, no redirection outside the project, and status.md only through the exact echo form. Files are written with the editor tools, not shell redirections.
2. **Hook blocks git commands that name guarded paths (M4).** The developer-profile hook rejects mutating commands (including `git add` and `git commit`) whose text matches `docs/`, `AGENTS.md`, `.claude/` or `specs/*(spec|plan).md`. Mitigation: `.gitignore` first, then `git add -A` / `git add .` with no paths, after checking `git status -sb`; commit messages avoid those strings (root commit message `chore: bootstrap repository`). The bootstrap files are untracked today and the developer commits them in T-01.
3. **Dependency install is blocked for the developer by the hook** (`pip install` is in the denylist). T-01 therefore needs the user (through the orchestrator) to run the setup command `python -m venv .venv && . .venv/bin/activate && pip install -e '.[dev]'` once `pyproject.toml` exists. The developer raises `QUESTION -> leader` at that point instead of working around the hook. Network access is needed for that install only.
4. **Reviewer-profile command limits (M3).** Reviewers cannot run `git branch --show-current`; acceptance checks use `git rev-parse --abbrev-ref HEAD` or `git status -sb`.
5. **Flapping/grouping interaction.** Removing flapping-session events before grouping can split a burst that would otherwise be one incident. This is intended by REQ-08 and covered by its 4th criterion. Cycle detection runs on deduplicated events, so exact duplicate opens do not create cycles.
6. **Import cycles (M1).** `UniqueAlert` lives in `ingest`, so `flapping` never imports `grouping`. The `ast` boundary test guards api/cli; a plain `import incident_triage.<module>` per module in tests surfaces any cycle.
7. **LLM mode latency on `GET /incidents`.** With a key set, the first list request summarizes every listed incident sequentially, up to 10 s each in the worst case. Mitigations: lazy cache, `max_retries=0`, template fallback, and `INCIDENT_TRIAGE_SUMMARY=template` documented as the way to force fast mode. The run command in the README works without a key (template mode).
8. **Prompt injection / untrusted LLM output.** Alert text is JSON-quoted inside a delimited data block. Output is length-checked and newline-stripped, with template fallback. The key is never logged. security-reviewer reviews the summary, service and api/cli tasks.
9. **Determinism of the dataset.** The generator must not depend on the wall clock, dict ordering of sets, or platform line endings. The byte-identical test guards this. Python's `random` sequences are stable for a given seed within supported versions.
10. **Model id availability.** If `claude-haiku-5-5` is unavailable for the user's key, the LLM call fails and the template fallback applies. The user can override with `INCIDENT_TRIAGE_MODEL`.
11. **Timebox (4h, hard cap 5h).** Cut order, per spec: LLM-mode polish first, then CLI table formatting. Grouping, severity and flapping tests are never cut.

## Approvers
<!-- Executable only with all three boxes ticked. Replace <timestamp> when ticking.
     spec-reviewer: its approval is recorded as APPROVED in status.md; the leader ticks its box citing that entry.
     user: only after the user's explicit approval.
     If spec, plan or tasks change afterwards, all boxes are unticked. -->
- [x] spec-reviewer - 2026-12-03 15:08
- [x] leader - 2026-12-03 15:08
- [x] user - 2026-12-03 15:18
