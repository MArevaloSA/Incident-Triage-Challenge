#!/usr/bin/env bash
# PreToolUse guard for Write/Edit tools. Usage: guard-write.sh <profile>
#   leader    : may only write under specs/
#   developer : code + specs/*/tasks.md only (no spec.md, plan.md, docs/, AGENTS.md, .claude/)
# In every profile status.md is log-only: it can only be appended via the echo form (see guard-bash.sh).
# Exit 2 = block (stderr is shown to the agent). Best-effort guard, not a sandbox.
set -u
profile="${1:-developer}"
input="$(cat)"
fp="$(jq -r '.tool_input.file_path // .tool_input.notebook_path // empty' <<<"$input")"
[ -z "$fp" ] && exit 0

deny() { echo "BLOCKED by guard-write ($profile): $1" >&2; exit 2; }

root="${CLAUDE_PROJECT_DIR:-$PWD}"
root="$(realpath -m -- "$root")"
abs="$(realpath -m -- "$fp")"
case "$abs" in
  "$root"/*) rel="${abs#"$root"/}" ;;
  *) deny "path '$fp' is outside the project." ;;
esac

[[ "$rel" =~ ^specs/[^/]+/status\.md$ ]] && deny "status.md is log-only. Append with: echo \"\$(date '+%Y-%m-%d %H:%M') | <agent> | <T-xx> | <EVENT> | <notes>\" >> specs/<name>/status.md"

case "$profile" in
  leader)
    [[ "$rel" == specs/* ]] || deny "leader can only write under specs/ (tried '$rel')."
    ;;
  developer)
    [[ "$rel" =~ ^specs/[^/]+/tasks\.md$ ]] && exit 0
    [[ "$rel" == specs/* ]] && deny "developer may only edit specs/<name>/tasks.md (Status field). Ask the leader to change '$rel'."
    [[ "$rel" == docs/* || "$rel" == AGENTS.md || "$rel" == .claude/* ]] && deny "developer cannot modify '$rel'. Ask the leader."
    ;;
  *)
    deny "unknown guard profile '$profile'."
    ;;
esac
exit 0
