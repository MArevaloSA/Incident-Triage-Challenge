# CLAUDE.md

Read `AGENTS.md` first: purpose, run/test commands, rules and the SDD log format.

How this project works:
- Built with Spec Driven Development. The flow is `/sdd incident-triage`, using the agents in `.claude/agents/` (leader, spec-reviewer, developer, reviewer, security-reviewer). Progress lives in `specs/incident-triage/status.md`.
- Do not start implementation unless `specs/incident-triage/plan.md#Approvers` has all three boxes ticked.
- Pipeline: `ingest -> grouping -> severity/flapping -> summary -> api/cli` (see `docs/ARCHITECTURE.md`). Business logic is pure and deterministic; only `summary` may use the network, with a template fallback.
- Update this file as you learn things about the project that are not obvious from the code.
