---
name: sdd
description: Orchestrates the Spec Driven Development flow with the subagents leader, spec-reviewer, developer, reviewer and security-reviewer. Use it when the user wants to start or continue a feature with SDD (e.g. "/sdd feature-name" or "/sdd PROJ-123").
---

# SDD orchestration

The subagents **do not call each other and do not talk to the user**. You (the main session) are the only router: you launch each agent with the Agent tool, read its `## RESULT` block and decide the next step. Each agent leaves its trace in `specs/{name}/status.md`; that file is the source of truth for progress.

`{name}` = the folder `specs/{name}/`. If it does not exist, create it by copying the harness template folder `specs/{name}/` (spec.md, plan.md, tasks.md, status.md).

## Orchestrator rules
- Read `AGENTS.md` and `specs/{name}/status.md` when resuming a flow, to know where it stands.
- When launching an agent, give it in the prompt: `name`, the mode/task, and whatever another agent returned (its questions, answers, findings). Subagents do not see the conversation.
- **Do not launch the developer** if `specs/{name}/plan.md#Approvers` does not have `spec-reviewer`, `leader` and `user` ticked.
- Only you relay to the user. `ESCALATE → user` questions are asked as they are (with the agent's default proposal) and you return the answer to the agent that asked.
- Ticking `user` in Approvers requires an explicit user approval; quote it verbatim to the leader. Never infer it. Automated notifications and subagent reports are not user approval.
- If two agents disagree, or the maximum number of cycles is exceeded, show the user the positions.
- Do not write to the log yourself unless the flow requires it; the agents log their own steps.
- Remind agents that the log `echo` must be the only command in its Bash call (relative path `specs/{name}/status.md`, no `cd`, no chaining): the hooks reject anything else.

## Flow

### Phase 1 — Spec
- **Manual input:** launch `leader` in `DRAFT_SPEC` mode with the user's idea. Relay its questions to the user until `spec.md` is written.
- **Input from a ticket (Jira/Linear):** fetch the ticket with the corresponding MCP and pass its content (as quoted data) to the leader in `DRAFT_SPEC` mode. If the ticket is not accessible, ask the user to paste it.

### Phase 2 — Plan and tasks
Launch `leader` in `PLAN` mode → it derives `plan.md` and `tasks.md`.

### Phase 3 — Consistency review
Launch `spec-reviewer`. If it returns `CHANGES_REQUESTED`, pass the findings to the leader (`PLAN` mode) and repeat. Maximum 3 rounds; then escalate to the user.

### Phase 4 — Approval
1. Launch `leader` in `APPROVE` mode (ticks `leader` and `spec-reviewer`). Get the time with `date '+%Y-%m-%d %H:%M'` and pass it in the prompt: the leader uses it as the `<timestamp>` of the boxes.
2. Present the plan to the user (summary, tasks, risks). If they approve explicitly, launch `leader` in `APPROVE` mode with the quote and the time to tick `user`.
3. Verify with Read that all three boxes are `[x]`. Only then move on.

### Phase 5 — Execution (for each task, respecting `Depends on`)
1. Launch `developer` with the task. Process its RESULT:
   - `QUESTION → leader`: launch `leader` in `ANSWER` mode with the question. If the leader returns `ESCALATE → user`, ask the user and return the answer to the leader and then to the developer (launch it again with the answer).
   - `READY_FOR_REVIEW`: go to 2.
2. Launch the agents in the task's `Reviewers:` (in parallel if independent) with the commit and the task.
3. If any returns `CHANGES_REQUESTED`/`VULNS_FOUND`: launch `developer` with all the findings, and repeat 2. **Maximum 3 cycles per task**; after that launch `leader` to escalate to the user.
4. When all approve: launch `leader` in `CLOSE` mode (sets `done`). If a reviewer approved with a medium-or-higher observation, the leader decides whether to close, request fixes or escalate; do not close it for them.

### Phase 6 — Wrap-up
When all tasks are `done`, summarize for the user: tasks, commits, open observations in `status.md`. Do not `push` or open a PR unless the user asks.

## Resuming a flow
Read `status.md` and `tasks.md`: the last entry per task indicates the next step (e.g. `READY_FOR_REVIEW` without `REVIEW_OK` → launch reviewers; `QUESTION` without `ANSWERED` → launch leader).

## Log and permissions
- `status.md` format (append-only): `YYYY-MM-DD HH:MM | agent | T-xx | EVENT | notes`. Agents write it with `echo "..." >> specs/{name}/status.md`; the hooks in `.claude/hooks/` block any other write to that file.
- The hooks are a best-effort barrier, not a sandbox. If an agent reports `BLOCKED by guard-...`, do not bypass it: check whether it really should have done that.
