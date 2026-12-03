#!/usr/bin/env bash
# PreToolUse guard for the Bash tool. Usage: guard-bash.sh <profile>
#   append-only : only the status.md log line is allowed (leader, spec-reviewer)
#   verify      : log line OR non-mutating commands (reviewer, security-reviewer)
#   developer   : broad Bash with a denylist of dangerous commands
# Exit 2 = block (stderr is shown to the agent). Best-effort guard, not a sandbox.
set -u
profile="${1:-append-only}"
input="$(cat)"
cmd="$(jq -r '.tool_input.command // empty' <<<"$input")"
[ -z "$cmd" ] && exit 0

deny() { echo "BLOCKED by guard-bash ($profile): $1" >&2; exit 2; }

DATE_EXPR="\$(date '+%Y-%m-%d %H:%M')"
STATUS_RE='^echo "(.*)" >> specs/([A-Za-z0-9._-]+)/status\.md$'

# True only for: echo "<text>" >> specs/<name>/status.md
# <text> may contain the exact $(date '+%Y-%m-%d %H:%M') and nothing else that expands.
is_status_append() {
  local c="$1" msg name
  [[ "$c" =~ $STATUS_RE ]] || return 1
  msg="${BASH_REMATCH[1]}"
  name="${BASH_REMATCH[2]}"
  [[ "$name" != "." && "$name" != ".." ]] || return 1
  msg="${msg/"$DATE_EXPR"/}"
  [[ "$msg" != *'$'* && "$msg" != *'`'* && "$msg" != *'"'* && "$msg" != *'\'* ]] || return 1
  [[ "$msg" != *$'\n'* && "$msg" != *$'\r'* ]] || return 1
  return 0
}

# word-boundary match of a command name anywhere in a (possibly compound) command line
has_cmd() { [[ "$cmd" =~ (^|[\;\&\|\(\`[:space:]])$1([[:space:]]|$) ]]; }

# Redirections to files (ignoring harmless /dev/null and fd duplication)
has_redirect() {
  local c="$cmd"
  c="${c//2>&1/}"; c="${c//1>&2/}"; c="${c//>&2/}"
  c="${c//&>\/dev\/null/}"; c="${c//2>\/dev\/null/}"; c="${c//>\/dev\/null/}"
  [[ "$c" == *'>'* ]]
}

# Redirection whose target is outside the project (absolute, ~ or ../), ignoring /dev/null
redirects_outside() {
  local c="$cmd"
  c="${c//&>\/dev\/null/}"; c="${c//2>\/dev\/null/}"; c="${c//>\/dev\/null/}"
  [[ "$c" =~ \>\>?[[:space:]]*(/|~|\.\./) ]]
}

mutates() {
  has_redirect && return 0
  local w
  for w in rm mv cp tee dd chmod chown ln truncate sudo su mkfs eval; do has_cmd "$w" && return 0; done
  [[ "$cmd" =~ sed[[:space:]]+(-[a-zA-Z]*i|--in-place) ]] && return 0
  [[ "$cmd" =~ git[[:space:]]+(add|commit|push|pull|reset|checkout|switch|clean|restore|rebase|merge|stash|rm|mv|apply|cherry-pick|am|tag|branch) ]] && return 0
  [[ "$cmd" =~ audit[[:space:]]+fix ]] && return 0
  installs_deps && return 0
  pipes_to_shell && return 0
  return 1
}

installs_deps() {
  [[ "$cmd" =~ (^|[\;\&\|\(\`[:space:]])(npm|pnpm|yarn|pip|pip3|uv|poetry|cargo|gem|apt|apt-get|brew|go|composer|bundle)[[:space:]]+(install|add|i|get|remove|uninstall|update|upgrade)([[:space:]]|$) ]]
}

pipes_to_shell() {
  [[ "$cmd" =~ (curl|wget)[^\|]*\|[[:space:]]*(sudo[[:space:]]+)?(ba|z|da)?sh([[:space:]]|$) ]]
}

case "$profile" in
  append-only)
    is_status_append "$cmd" && exit 0
    deny "only this is allowed: echo \"\$(date '+%Y-%m-%d %H:%M') | <agent> | <T-xx> | <EVENT> | <notes>\" >> specs/<name>/status.md (no quotes, backticks, \$ or backslashes in the notes)."
    ;;
  verify)
    is_status_append "$cmd" && exit 0
    if [[ "$cmd" == *status.md* ]]; then
      deny "status.md can only be appended with the exact echo ... >> specs/<name>/status.md form."
    fi
    mutates && deny "this role is read/verify only: no file writes, redirections, installs, git mutations or destructive commands. Run tests/lint/build/audits, or log with the status.md echo form."
    exit 0
    ;;
  developer)
    is_status_append "$cmd" && exit 0
    if [[ "$cmd" == *status.md* ]]; then
      deny "status.md can only be appended with the exact echo ... >> specs/<name>/status.md form."
    fi
    [[ "$cmd" =~ (^|[\;\&\|\(\`[:space:]])rm[[:space:]]+(-[a-zA-Z]*[rRf]|--recursive|--force) ]] && deny "recursive/forced rm is not allowed."
    has_cmd sudo && deny "sudo is not allowed."
    has_cmd su && deny "su is not allowed."
    [[ "$cmd" =~ git[[:space:]]+push ]] && deny "git push is not allowed; the user pushes."
    [[ "$cmd" =~ git[[:space:]]+(reset[[:space:]]+--hard|clean|filter-branch|rebase|branch[[:space:]]+-D) ]] && deny "destructive git operation is not allowed."
    [[ "$cmd" == *--no-verify* ]] && deny "--no-verify is not allowed."
    [[ "$cmd" =~ --force ]] && deny "--force flags are not allowed."
    pipes_to_shell && deny "piping downloads to a shell is not allowed."
    redirects_outside && deny "redirecting output outside the project is not allowed."
    installs_deps && deny "installing/updating dependencies requires asking the leader first (QUESTION -> leader)."
    if [[ "$cmd" =~ (specs/[^[:space:]]*(spec|plan)\.md|docs/|AGENTS\.md|\.claude/) ]] && mutates; then
      deny "developer cannot modify spec.md, plan.md, docs/, AGENTS.md or .claude/. Ask the leader."
    fi
    exit 0
    ;;
  *)
    deny "unknown guard profile '$profile'."
    ;;
esac
