

# Tasks <spec_name>

<!-- One section per task. Every requirement in spec.md must be covered by at least one task and every task must cover at least one requirement. -->

### T-01 <short title>
- Covers: REQ-01
- Acceptance: <verifiable criteria: tests, commands or observable behavior>
- Depends on: none
- Reviewers: reviewer, security-reviewer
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
