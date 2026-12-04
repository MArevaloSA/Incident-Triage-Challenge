# CLAUDE.md

Read `AGENTS.md` first: purpose, run/test commands, rules and the SDD log format.

How this project works:
- Built with Spec Driven Development. The flow is `/sdd incident-triage`, using the agents in `.claude/agents/` (leader, spec-reviewer, developer, reviewer, security-reviewer). Progress lives in `specs/incident-triage/status.md`.
- Do not start implementation unless `specs/incident-triage/plan.md#Approvers` has all three boxes ticked.
- Pipeline: `ingest -> flapping -> grouping -> severity -> summary -> service -> api/cli` (see `docs/ARCHITECTURE.md`). Business logic is pure and deterministic; only `summary` may use the network, with a template fallback. `api` and `cli` import only `service` (`cli` also `api`); an `ast` test enforces it.
- Update this file as you learn things about the project that are not obvious from the code.

Learnings (not obvious from the code):
- The README is checked by `tests/test_readme.py`: it reads constants from the modules and looks for exact phrases in `## ` sections (`G = 10 min`, `>= 3 cycles`, the severity table rows, the env var table, exactly one `python -m incident_triage serve` and one `pytest` line in code fences). Change a constant, a rule, an env var or a heading in code and README together.
- Env vars are read only in `cli.py` (`os.environ`) and passed down as a mapping; core modules never read the environment. Tests inject `env` dicts, never rely on the real environment.
- Hooks reject anything but simple Bash commands: one command per call, no `cd` or chaining, SDD log only through the exact `echo ... >> specs/incident-triage/status.md` form. Git commands whose text names guarded paths (`docs/`, `AGENTS.md`, `.claude/`, `spec.md`, `plan.md`) are rejected: use `git add -A` after `git status -sb`, and keep those strings out of commit messages.
- `pip install` is blocked for the developer agent. Dependency changes need the user to run the setup command.
- A hook flags literal bidi or control characters in written files. Describe or build them with numeric code points (for example `chr(0x2066)` or a regex range written with `\u` escapes in a raw string), as `summary.py` and `cli.py` do. Never paste the character itself, not even in docs or tests.
- Default alerts path is relative (`data/alerts.jsonl`): run from the repo root or pass `--file` / `INCIDENT_TRIAGE_ALERTS`.
- `data/alerts.jsonl` must stay byte-identical to `python data/generate_alerts.py`; only `tests/test_dataset.py` reads it. Logic tests use hand-written fixtures.
- Known LLM-mode limits are listed in the README (no overall prompt size cap, up to 10 s per incident on a failing API, one lock serializes summaries).
