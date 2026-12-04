<!-- Draft prepared from specs/incident-triage/status.md and the orchestration session. The owner should review it, adjust the wording and own the decisions before submitting. -->

# AI_LOG

Moments where Claude was wrong, or where the direction changed, and what was done about it. Times are local (America/Guayaquil), 2026-12-03, and come from `specs/incident-triage/status.md`.

## Timing

| | |
|---|---|
| Start | 14:53 (`specs/incident-triage/` created, SDD flow launched; first log entry 14:55) |
| Finish | 19:15 (T-10 `DONE`; two small bookkeeping commits after that) |
| Wall clock | about 4h20 |
| Gap | The developer agent for T-09 was cut off at 16:31 by an API rate limit (5-hour window, reset at 19:00) and resumed from its saved context at about 19:00. Almost all of the wall-clock time between 16:31 and 19:00 was waiting for the limit, not work. |

Workflow: Spec Driven Development with five subagents in `.claude/agents/` (leader, spec-reviewer, developer, reviewer, security-reviewer). The main session only routed work. Plan approvals were ticked in `specs/incident-triage/plan.md`, the third one only after an explicit answer from the owner ("Apruebo el plan", 15:18). Final state: 10 tasks, 601 tests, 4 fix cycles in total (T-02, T-03, T-06, T-10), none near the limit of 3.

## 1. The plan put shared logic in the wrong modules (15:01)

- **What went wrong:** the first plan, written by the leader agent, put the "build, sort, filter, find" helpers in `severity.py` and the JSON serializer in `summary.py`, so the API and CLI would not hold business logic. The architecture file (written earlier in the session) had no module for that. The spec-reviewer returned two blocking findings: the placement contradicted `docs/ARCHITECTURE.md` (and put a pure serializer in the one module allowed to touch the network), and the spec wrote the host count as `host(s)` while one criterion required the text `3 hosts`.
- **What was done:** a `service` module was added to the architecture (`ingest -> flapping -> grouping -> severity -> summary -> service -> api/cli`), which became its own task (T-07, so 10 tasks instead of 9). The spec got one pluralisation rule (`1 host` / `N hosts`, never the literal `host(s)`) and the exact reason and summary strings. The second review round approved.
- **Lesson:** the review caught a design flaw before any code existed. It was cheap to fix only because the review ran before the approvals.

## 2. "Parse with `fromisoformat`" was looser than the spec (15:37)

- **What went wrong:** the plan said to parse timestamps with `datetime.fromisoformat`. The developer agent tested it and found it also accepts fractional seconds, minute precision, a space separator, the basic format and offsets without a colon, and that Python 3.11 and 3.14 disagree on some of these. The spec says second precision with `Z` or an explicit offset.
- **What was done:** the leader decided on a strict `re.fullmatch` with ASCII classes first and `fromisoformat` only for range checks. This was treated as a clarification of a rule the spec already stated, so no approvals were reset. The developer then found one more hole on its own: `+02:60` was read as `+03:00`, and added a check for it.

## 3. Two reviewers said OK and the code still had a bug (15:41)

- **What went wrong:** ingest for T-02 had 138 passing tests and `REVIEW_OK` from both the reviewer and the security-reviewer. The security-reviewer's probe still found that a JSON line with a lone UTF-16 surrogate (`"message":"\ud800"`) was accepted as a valid alert. Encoding it to UTF-8 later raises an error, so the API would return 500 and the CLI would crash with a traceback, which breaks the requirement that invalid input is counted and never raised.
- **What was done:** the leader did not close the task on two approvals. It requested a fix cycle: reject any line whose string fields fail UTF-8 encoding, reject hour 24 (which `fromisoformat` silently turns into the next day), and add a test that fails if `fullmatch` is replaced by `match`. Reviewers then checked the fixes by undoing each one in memory and confirming a test fails.
- **Lesson:** an approval is not the same as correctness. Mutation checks and adversarial probes found problems that a green suite did not.

## 4. The summary module trusted too much (16:06)

- **What went wrong:** the T-06 implementation was correct against the spec and approved, but the security review found two medium problems. A single 200,000-character alert message produced a prompt of about 50k tokens, repeated for every incident. And terminal escapes, control characters and bidirectional overrides passed unchanged through both the LLM output and the template into the summary.
- **What was done:** a cap of 500 characters per prompt message, one cleaning step applied on both summary paths, and a stronger key-exposure test. That test could not pass until the injected environment was wrapped in a read-only `_RedactedEnv`, so the key stays out of `repr` and `vars()`. Both reviewers noted that this does not make the key secret (a pickle or `vars()` of the wrapper still shows it), and the README does not describe it as a protection. The CLI got its own sanitiser later (T-08), so that it does not rely on `summary.py` having cleaned alert fields.
- **Not done on purpose:** a prompt cap for `service`, `severity_reason` and the host lists, and a circuit breaker for a failing API. Both are listed as known limits in the README.

## 5. The README described behaviour the code does not have (19:12)

- **What went wrong:** Claude wrote in the README that a failed LLM call is retried on the next request. The code caches the template fallback per incident id until the process restarts. The reviewer proved it with a stub client (3 requests, 1 client call). The existing README tests did not catch it, because they only checked constants and commands.
- **What was done:** the sentence was rewritten ("restart the process to retry"), the note about up to 10 s per incident was made consistent with it, and a regression test now fails if the old claim returns.

## Process notes

- The leader agent can only write under `specs/`, so it could not create `docs/ARCHITECTURE.md`, `AGENTS.md` or `CLAUDE.md`. The main session wrote them from the approved spec before planning.
- The developer agent cannot run `pip install` (a hook blocks it), so the owner ran the setup command once before T-01 could be verified.
- Review rule that worked well: a medium-or-higher observation on an otherwise approved task goes back to the leader, who decides to close, request fixes or escalate. It was never decided by the orchestrator.
- Commit 7c0aad9 has one failing test (an import-boundary test that targets `cli.py`, which was still an empty stub until the next commit). HEAD is green and history is not squashed.
- Known limits accepted and documented rather than fixed: see the README section "Known limits and security notes".
