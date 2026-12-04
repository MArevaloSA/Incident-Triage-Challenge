# Incident Triage Copilot

Reads a raw alert stream (`data/alerts.jsonl`) and turns it into a short list of incidents for on-call engineers. Each incident has deduplicated and grouped alerts, a SEV1-SEV4 severity with a stated reason, a flapping flag and a short plain-English summary. Incidents are available through an HTTP API (FastAPI) and a CLI.

Pipeline (one-way, one module per step under `src/incident_triage/`):

```
ingest -> flapping -> grouping -> severity -> summary -> service -> api / cli
```

Module responsibilities and boundaries are in [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md). All state is in memory and rebuilt from the file at startup (no database, no auth).

## Setup

Python >= 3.11. From the repository root:

```
python -m venv .venv && . .venv/bin/activate && pip install -e '.[dev]'
```

Fish users: `source .venv/bin/activate.fish` instead of `. .venv/bin/activate`.

Run every command below from the repository root: the default alerts path `data/alerts.jsonl` is relative to the working directory (use `--file` or `INCIDENT_TRIAGE_ALERTS` otherwise).

## Run command

```
python -m incident_triage serve
```

Starts the API on the bundled dataset at `127.0.0.1:8000`. It works without an API key (summaries use the template). Then `GET http://127.0.0.1:8000/incidents` returns 200 with a JSON array. Stop it with Ctrl+C.

## Test command

```
pytest
```

Needs no network and no `ANTHROPIC_API_KEY`.

## Input format

One JSON object per line, UTF-8:

| field | rules |
|---|---|
| `timestamp` | ISO-8601, second precision, `Z`, a `+HH:MM` or a `-HH:MM` offset (converted to UTC). No timezone means invalid |
| `service`, `host`, `check` | non-empty strings |
| `severity` | exactly one of `critical`, `error`, `warning`, `info`, `ok` (lowercase) |
| `message` | string, may be empty |

- Alert key = `(service, host, check)`. Any severity other than `ok` is an **open** event for its key. `ok` is the **close** event for that key.
- Extra fields are ignored. Invalid lines (bad JSON, missing or mistyped field, unknown severity, bad timestamp) are skipped and counted. Blank lines are ignored and not counted.
- Valid alerts are sorted by timestamp; ties keep file order.

## Grouping rules

Applied in this order to the deduplicated alerts that are not part of a flapping session (see Flapping):

1. **Exact dedup.** Two alerts are duplicates only when all six fields are identical. They collapse into one unique alert with `count = n` and still count toward `alert_count`. Alerts that differ only in `message`, or by 1 second, stay separate (they may still land in the same incident).
2. **Per service.** Alerts are only grouped with alerts of the same `service`. Grouping never crosses services.
3. **Time-gap window, G = 10 min.** Walk a service's open events in time order. An open event joins the service's current incident if `timestamp - last_seen <= G`, otherwise it starts a new incident. Two alerts exactly 10 minutes apart (10:00 and 10:10) join; 10:00 and 10:10:01 do not. The window is a gap between consecutive events, not a fixed bucket.
4. **`ok` events.** An `ok` attaches only to the service's current incident, and only when that incident already has an open event for the same alert key and the gap holds (`<= G` from `last_seen`). An attached `ok` **extends the window** (updates `last_seen`). Example, same key: open 10:00, `ok` 10:08, open 10:17 gives one incident (10:17 - 10:08 = 9 min <= G); without the `ok` the 10:17 open starts a new incident. An orphan `ok` (no matching open event in the current incident, or too late) is discarded: it creates no incident, belongs to none and changes nothing.
5. **Status.** `resolved` if the last event of every alert key in the incident is `ok`, otherwise `open`.
6. **Ids.** Incidents are sorted by `(first_seen, service, smallest alert key)` and numbered `INC-0001`, `INC-0002`, ... Ids are only stable for the same input file.

Counts: `alert_count` is the number of input lines in the incident (duplicates included), `unique_alert_count` is after dedup, `duplicate_count` is the difference.

## Severity rules

Computed from the incident's open events only (`ok` events are ignored). The first matching rule wins. "Distinct hosts" counts hosts that have at least one open event of the stated input severity, so repeated duplicates never add hosts. Multi-host means >= 3 distinct hosts.

| order | rule code | condition | result |
|---|---|---|---|
| 1 | `critical-multi-host` | `critical` on >= 3 distinct hosts | SEV1 |
| 2 | `critical` | any `critical` | SEV2 |
| 3 | `error-multi-host` | `error` on >= 3 distinct hosts | SEV2 |
| 4 | `error` | any `error` | SEV3 |
| 5 | `warning-multi-host` | `warning` on >= 3 distinct hosts | SEV3 |
| 6 | `low` | otherwise (only `warning` / `info`) | SEV4 |

`severity_reason` format:

```
<rule code>: <sev> alerts on <n> host|hosts of <service> (<host list>)
```

- `<sev>` is the input severity of the matched rule. For `low` it is `warning` if the incident has any `warning` open event, otherwise `info`.
- `<host list>` is the sorted distinct hosts with at least one open event of `<sev>`, joined with `, `; `<n>` is their number (`1 host`, `3 hosts`). The word `alerts` stays plural.
- Flapping incidents use the same table and the reason ends with ` (flapping)`.

Examples:

```
critical-multi-host: critical alerts on 3 hosts of web (web-1, web-2, web-3)
error: error alerts on 1 host of api (api-1)
low: warning alerts on 1 host of db (db-1) (flapping)
```

## Flapping

An alert that opens and closes repeatedly is reported as one incident with `flapping: true`.

- Per alert key (after exact dedup), take its events (open and `ok`) in time order and split them into **sessions**: consecutive events are at most F = 60 min apart (exactly 60 min stays in the session, 61 min splits it).
- A **cycle** is an open event immediately followed, for that key, by an `ok` event.
- A session with >= 3 cycles is flapping. It becomes **one** incident that contains all events of that session, `ok` included.
- Those events leave normal grouping. A concurrent same-service alert on another host forms its own, non-flapping incident.
- Severity follows the table above; the reason gets ` (flapping)` appended. Status follows the normal rule (`resolved` if the session ends with an `ok`, `open` if it ends with an open event).
- Sessions with fewer than 3 cycles, or 3 cycles split by a gap above 60 min, are not flapping and go through normal grouping.

## Summaries

Each incident has a `summary` of at most 400 characters and no newlines, generated lazily and cached per incident id for the life of the process.

**Template mode** (default, deterministic):

```
[<SEV>] <service>: <unique_alert_count> alert|alerts on <n> host|hosts (<checks>) from <HH:MM> to <HH:MM> UTC. Reason: <severity_reason>. Status: <status>.
```

` Flapping.` is appended when `flapping` is true; a text over 400 characters is cut to 397 characters plus `...`. Example (3 `critical` alerts on `http_5xx_rate`, hosts `web-1`, `web-2`, `web-3`, at 10:00, 10:02 and 10:04):

```
[SEV1] web: 3 alerts on 3 hosts (http_5xx_rate) from 10:00 to 10:04 UTC. Reason: critical-multi-host: critical alerts on 3 hosts of web (web-1, web-2, web-3). Status: open.
```

**LLM mode** is used only when `ANTHROPIC_API_KEY` is set and `INCIDENT_TRIAGE_SUMMARY` is not `template`, and the `anthropic` package is installed (the `dev` and `llm` extras install it).

- Default model `claude-haiku-5-5`, overridable with `INCIDENT_TRIAGE_MODEL`. Timeout 10 s per call, no retries.
- The prompt has the incident's structured fields and at most 10 unique alert messages, passed as JSON-quoted data in a delimited block that the model is told is untrusted.
- Output: control and text-direction characters are replaced by spaces and the text is trimmed. Empty text or text over 400 characters is rejected.
- On any failure (exception, timeout, missing SDK, rejected output) that incident gets the template summary. The process does not fail.

## Environment variables

| variable | default | effect |
|---|---|---|
| `INCIDENT_TRIAGE_ALERTS` | `data/alerts.jsonl` | alerts file; `--file` takes precedence over it |
| `ANTHROPIC_API_KEY` | unset | enables LLM summaries (unless `INCIDENT_TRIAGE_SUMMARY` is `template`); read only from the environment, never logged or returned |
| `INCIDENT_TRIAGE_SUMMARY` | unset | the value `template` forces template summaries even with a key |
| `INCIDENT_TRIAGE_MODEL` | `claude-haiku-5-5` | model used in LLM mode |

Empty values count as unset. Notes:

- `INCIDENT_TRIAGE_SUMMARY` matches only the lowercase value `template`. Any other value, such as `Template`, leaves LLM mode on when a key is set.
- With a key set, the first request that needs a summary calls the API once per incident. With a failing or slow API each incident can cost up to the 10 s timeout, so `GET /incidents` on the bundled dataset (56 incidents) can take minutes the first time, and that cost is paid once per incident for the life of the process. A failed call gives that incident the template summary, which is cached like any other summary until the process restarts, so the API is not called again for it (restart the process to retry). Set `INCIDENT_TRIAGE_SUMMARY=template` to stay fast.
- One lock serializes summary generation in the service, so LLM summaries are produced one at a time (this also keeps it to one API call per incident under concurrent requests).

## API

| request | response |
|---|---|
| `GET /incidents?severity=SEV1&service=web` | 200, JSON array of incidents without `alerts`. Both filters are optional, combine with AND; `service` is an exact match. An unknown service gives `[]` |
| `GET /incidents/{id}` | 200, one incident including `alerts` (sorted by timestamp, each with its six fields and `count`) |

- `severity` must be exactly `SEV1`, `SEV2`, `SEV3` or `SEV4`; anything else (`SEV9`, `sev1`) gives 422.
- An unknown id gives 404 with JSON `{"detail": "incident not found: <id>"}`.
- List order: severity ascending (SEV1 first), then `first_seen`, then `id`.
- Incident fields: `id`, `service`, `hosts`, `checks`, `first_seen`, `last_seen` (ISO-8601 UTC with `Z`), `alert_count`, `unique_alert_count`, `duplicate_count`, `severity`, `severity_reason`, `status`, `flapping`, `summary` (and `alerts` for one incident).

```
curl 'http://127.0.0.1:8000/incidents?severity=SEV1'
curl 'http://127.0.0.1:8000/incidents/INC-0014'
```

## CLI usage

These are extra examples, not the run command (see Run command above). The CLI is `python -m incident_triage {list|show|serve}`. Every command accepts `--file PATH` (default: `INCIDENT_TRIAGE_ALERTS`, then `data/alerts.jsonl`).

```
python -m incident_triage list
python -m incident_triage list --severity SEV1 --service web --json
python -m incident_triage list --file path/to/alerts.jsonl
python -m incident_triage show INC-0014
python -m incident_triage show INC-0014 --json --file path/to/alerts.jsonl
python -m incident_triage serve --file path/to/alerts.jsonl --host 127.0.0.1 --port 8080
```

| command | options |
|---|---|
| `list` | `--severity SEV1..SEV4`, `--service NAME`, `--json`, `--file PATH` |
| `show ID` | `--json`, `--file PATH` |
| `serve` | `--host` (default 127.0.0.1), `--port` (default 8000), `--file PATH` |

- `list` prints a table: one header line (`ID SEVERITY SERVICE HOSTS ALERTS STATUS FLAPPING FIRST_SEEN`), then one line per incident in list order. With no match, only the header is printed. With `--json` it prints the same JSON array the API returns (same file, template mode).
- `show` prints the incident and its alerts, or JSON with `--json`.
- The file is loaded before the server starts. If N > 0 lines are invalid, `skipped N invalid lines` is written to stderr and the command continues.

Exit codes:

| code | meaning |
|---|---|
| 0 | success (also when invalid lines were skipped, or `list` matched nothing) |
| 1 | `show`: incident not found (`incident not found: <id>` on stderr) |
| 2 | file error (one stderr line naming the path, no traceback; `serve` does not start) or an argparse usage error, for example `--severity SEV9` |

File errors print `alerts file not found: <path>` for a missing file, or `cannot read alerts file: <path> (<reason>)` for other problems (a directory, no permission, not a regular file such as a FIFO).

## Bundled dataset

`data/alerts.jsonl`: 274 lines spanning more than 4 hours, 8 services, generated with seed 42. Building it gives 56 incidents: two SEV1, two flapping (one open, one resolved), duplicates, related checks, isolated low-severity noise and discarded orphan `ok` events.

Regenerate it (output must stay byte-identical for the same seed):

```
python data/generate_alerts.py
```

Options: `--seed N` (default 42), `--output PATH`. The generator uses only the standard library and a fixed base time. Unit tests use hand-written fixtures; only `tests/test_dataset.py` reads the bundled file.

## Known limits and security notes

- **Local tool, no authentication.** The server binds to `127.0.0.1` by default. A non-loopback `--host` such as `0.0.0.0` exposes an API with no authentication to the network.
- `/docs`, `/redoc` and `/openapi.json` are exposed. Swagger UI and ReDoc load their assets from a public CDN when opened in a browser.
- The uvicorn access log records request lines including query strings (for example `?service=...`).
- LLM prompt size: alert messages (at most 10 unique) and host and check names are each cut to 500 characters, but the prompt is not size-capped overall. `service`, `severity_reason` and the number of hosts and checks listed are not capped.
- Alert text is untrusted. It reaches the model as quoted data and the output is cleaned and length-checked, but a model can still be influenced by it. Only alert fields are sent to the external API.
- The API key is read only from the environment and is never logged or returned. LLM failures are logged by exception type only.
- In memory only: no persistence. Restart to reload the file; there is no live or streaming mode.
- No grouping across services, no web UI.

## How this was built

Built with Spec Driven Development. The flow uses the agents in `.claude/agents/`: leader, spec-reviewer, developer, reviewer and security-reviewer. The specification, plan and tasks are in `specs/incident-triage/` (`spec.md`, `plan.md`, `tasks.md`) and the progress log is `specs/incident-triage/status.md`. Contributor rules are in `AGENTS.md`; `CLAUDE.md` points to it.

`AI_LOG.md` and `transcripts/` will live at the repository root (the repository owner adds them).
