# AGENTS.md

Incident Triage Copilot: turns a raw alert stream (`data/alerts.jsonl`) into deduplicated, grouped incidents with SEV1-SEV4 severity, flapping detection and a short summary, via a FastAPI API and a CLI.

- Spec, plan and tasks: `specs/incident-triage/`. Architecture and boundaries: `docs/ARCHITECTURE.md`. Follow them; if in doubt, ask the leader, do not assume.
- Stack: Python >= 3.11, FastAPI, pytest. Layout under `src/incident_triage/`.

## Commands
- Setup: `python -m venv .venv && . .venv/bin/activate && pip install -e '.[dev]'`
- Run (starts the API on the bundled dataset, 127.0.0.1:8000): `python -m incident_triage serve`
- Test: `pytest`
- Regenerate dataset: `python data/generate_alerts.py` (seed 42, output must stay byte-identical)

## Rules
- Core modules (`ingest`, `flapping`, `grouping`, `severity`) are pure and deterministic. `api`/`cli` hold no business logic.
- Tests need no network and no `ANTHROPIC_API_KEY`. Logic tests use hand-written fixtures.
- Never log or return the API key. Small commits, no squash.

## SDD log
Append to `specs/incident-triage/status.md` only with `echo "YYYY-MM-DD HH:MM | agent | T-xx | EVENT | notes" >> specs/incident-triage/status.md`, as the only command in its Bash call (relative path, no `cd`, no chaining). Hooks in `.claude/hooks/` reject anything else.
