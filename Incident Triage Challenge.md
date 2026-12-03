### Challenge: Incident Triage Copilot

Our monitoring emits hundreds of alerts an hour, and on-call engineers lose time working out which ones are the same problem. Build a small service that turns a raw alert stream into a short list of incidents a human can act on.

**The rule of the challenge:** build it AI-native, with Claude Code as your primary tool. We care how you work as much as what you ship. Use any language and framework.

**Timebox:** about 4 hours of focused work, delivered within 72 hours of receiving this brief. Please do not go past 5 hours; we score scope relative to time.

### Core requirements

1. Ingest the sample file `alerts.jsonl` (each line has timestamp, service, host, check, severity, message).
2. Deduplicate repeats and group related alerts into incidents. Decide and document your grouping rules.
3. Assign each incident a severity (SEV1 to SEV4) with a stated reason.
4. Expose incidents through an HTTP API or a CLI: list, filter by severity or service, and show one incident's alerts.
5. Generate a short plain-English summary for each incident that an on-call engineer could paste into a channel. Using an LLM for this is welcome.
6. One command to run it and one command to run the tests, both in the README.

### Stretch goals, pick any

- Flapping detection: an alert that opens and closes repeatedly becomes one incident marked flapping. -> work on it first
- Live mode: accept alerts on an endpoint and update incidents as they arrive.
- A simple web view of open incidents.
- An MCP server so Claude can query your incidents.
- An evaluation set that checks the quality of your summaries.
- A custom Claude Code command, subagent or hook that you used to build this and that a teammate could reuse.

### Work this way

1. **Spec:** write SPEC.md first, with goals, non-goals, data model and acceptance criteria. Claude can help draft it; you own the decisions.
2. **Plan:** write PLAN.md with the build order and how each step will be verified.
3. **Build:** small commits. Keep a CLAUDE.md that tells Claude how this project works and update it as you learn.
4. **Verify:** tests for your grouping and severity logic at minimum. Read what Claude writes before you commit it.
5. **Ship:** open a pull request from a feature branch into main with a description a reviewer would want.

### What to submit

- A repository link or zip with full git history (please do not squash).
- SPEC.md, PLAN.md, CLAUDE.md and your .claude/ folder if you have one.
- Your Claude Code session transcripts in a `transcripts/` folder (run `/export` at the end of each session).
- AI_LOG.md: three to five moments where Claude was wrong, or where you changed direction, and what you did.
- Your start and finish times.

### How you will be assessed

Five dimensions: Claude Code proficiency, system design and architecture, development speed and scope, code quality and verification, and communication and reasoning. After you submit, we will book a short review session with you. Finishing every stretch goal is not expected.