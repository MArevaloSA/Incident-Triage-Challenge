# ARCHITECTURE

Source of truth for structure and constraints: `specs/incident-triage/spec.md`. This file records the architecture decisions the plan, the developer and the reviewers follow.

## Overview
Incident Triage Copilot reads a raw alert stream (`alerts.jsonl`) and turns it into a short list of incidents for on-call engineers. Each incident has deduplicated and grouped alerts, a SEV1-SEV4 severity with a reason, a flapping flag and a short plain-English summary. It is exposed through an HTTP API (FastAPI) and a CLI. It is a local tool: no persistence, no auth.

## Components and boundaries
Package `src/incident_triage/`. Dependencies flow one way:

```
ingest -> flapping -> grouping -> severity -> summary -> service -> api / cli
```
(`grouping` calls `flapping`; `severity` and `summary` consume grouping's models. `service` is the only module the api and cli import.)

| module | responsibility | may depend on |
|---|---|---|
| `ingest` | read JSONL, validate against the schema, parse timestamps to UTC, skip and count invalid lines, sort | stdlib |
| `flapping` | split per-alert-key events into sessions, detect flapping sessions (REQ-08) | `ingest` models |
| `grouping` | exact dedup (REQ-02), per-service time-gap grouping (REQ-03), open/resolved status | `ingest`, `flapping` |
| `severity` | ordered rule table -> SEV + `severity_reason` (REQ-04) | `grouping` models |
| `summary` | LLM summary with deterministic template fallback, lazy cache (REQ-06) | `severity` models, `anthropic` (optional) |
| `service` | facade shared by api and cli: `build_incidents` (ingest -> flapping -> grouping -> severity), `sort_incidents`, `filter_incidents`, `find_incident`, `incident_to_dict` (JSON serializer), summary wiring | `ingest`, `flapping`, `grouping`, `severity`, `summary` |
| `api` | FastAPI routes `GET /incidents`, `GET /incidents/{id}` | `service` only |
| `cli` | `argparse` commands `list`, `show`, `serve` | `service` only (and `api` for `serve`) |

Rules:
- `api` and `cli` hold no business logic; they call the same `service` functions.
- `severity` only maps grouped incidents to SEV + reason; it does not build, sort or filter. `summary` does not serialize.
- `ingest`, `flapping`, `grouping`, `severity` are pure and deterministic: no wall clock, no network, no env reads. Constants (G = 10 min, F = 60 min, 3 cycles, 3 hosts) are named module-level constants.
- Only `summary` may touch the network, and only in LLM mode.

## Data
- Input alert: `timestamp` (ISO-8601 UTC `Z`), `service`, `host`, `check`, `severity` (`critical|error|warning|info|ok`), `message`. Alert key = `(service, host, check)`. `ok` closes, anything else opens.
- Output incident: `id` (`INC-0001`...), `service`, `hosts`, `checks`, `first_seen`, `last_seen`, `alert_count`, `unique_alert_count`, `duplicate_count`, `severity`, `severity_reason`, `status`, `flapping`, `summary`, `alerts` (show only).
- Storage: in memory, rebuilt from the file at startup. Models are frozen dataclasses (or pydantic models at the API boundary only).
- Sensitive data: the only secret is `ANTHROPIC_API_KEY`, read from the environment, never logged or returned. Only alert fields reach the external API.

## Interfaces and integrations
- HTTP: `GET /incidents?severity=SEVn&service=name`, `GET /incidents/{id}`. Invalid severity -> 422, unknown id -> 404 with JSON `detail`. Binds `127.0.0.1` by default.
- CLI: `python -m incident_triage {list|show|serve}`; options in spec REQ-05.
- External: Anthropic Messages API (optional). Env vars: `ANTHROPIC_API_KEY`, `INCIDENT_TRIAGE_SUMMARY` (`template` forces fallback), `INCIDENT_TRIAGE_MODEL`, `INCIDENT_TRIAGE_ALERTS`.

## Decisions and constraints
- Python >= 3.11, FastAPI + uvicorn, pytest + httpx, `anthropic` SDK optional at runtime. CLI uses stdlib `argparse`. No other runtime dependencies without justification in the plan.
- Grouping never crosses services; the window is a 10-minute gap (session window), not fixed buckets. Reason: deterministic, explainable, simple to test.
- Dedup means all six fields identical; near-duplicates are grouped, not deduplicated.
- LLM output is untrusted: length-checked (<= 400 chars, no newlines), 10 s timeout, template fallback on any failure. Alert text goes to the model as quoted data (prompt-injection aware).
- Tests need no network and no API key. Logic tests use hand-written fixtures, never the generated dataset.
- Performance: load + build incidents in template mode < 2 s.
- Out of scope: live mode, web UI, MCP server, summary eval set, DB, auth, cross-service correlation.

## Repository structure
```
src/incident_triage/   ingest.py flapping.py grouping.py severity.py summary.py service.py api.py cli.py __main__.py
tests/                 one test module per core module + api/cli tests; fixtures inline or in tests/fixtures/
data/                  alerts.jsonl (committed, seed 42) and generate_alerts.py
specs/incident-triage/ spec.md plan.md tasks.md status.md
docs/                  ARCHITECTURE.md
pyproject.toml  README.md  AGENTS.md  CLAUDE.md
```
