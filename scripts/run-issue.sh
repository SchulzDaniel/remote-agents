#!/usr/bin/env bash
set -euo pipefail

# Resolve repo paths and validate arguments
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
CONFIG_FILE="${CONFIG_FILE:-$REPO_ROOT/config/project.env}"

REPO="${1:?Usage: run-issue.sh <owner/repo> <issue_number> <project_item_id>}"
ISSUE_NUMBER="${2:?Usage: run-issue.sh <owner/repo> <issue_number> <project_item_id>}"
ITEM_ID="${3:?Usage: run-issue.sh <owner/repo> <issue_number> <project_item_id>}"

if [[ ! -f "$CONFIG_FILE" ]]; then
  echo "Error: config file not found: $CONFIG_FILE" >&2
  exit 1
fi

# Export config variables so harness adapters can read harness-specific settings
set -a
# shellcheck source=/dev/null
source "$CONFIG_FILE"
set +a

# Validate required settings and apply defaults
: "${PROJECT_OWNER:?PROJECT_OWNER must be set in $CONFIG_FILE}"
: "${PROJECT_NUMBER:?PROJECT_NUMBER must be set in $CONFIG_FILE}"
IN_PROGRESS_STATUS="${IN_PROGRESS_STATUS:-In progress}"
IN_REVIEW_STATUS="${IN_REVIEW_STATUS:-In review}"
FAILED_STATUS="${FAILED_STATUS:-Failed}"
WORK_DIR="${WORK_DIR:-$HOME/agent-work}"
HARNESS="${HARNESS:-mock}"
TIMEOUT_SECONDS="${TIMEOUT_SECONDS:-1800}"
CLEANUP_WORKTREE="${CLEANUP_WORKTREE:-true}"
PROMPT_TEMPLATE="${PROMPT_TEMPLATE:-$REPO_ROOT/prompts/issue-default.md}"

HARNESS_SCRIPT="$SCRIPT_DIR/harnesses/${HARNESS}.sh"
if [[ ! -x "$HARNESS_SCRIPT" ]]; then
  echo "Error: executable harness not found: $HARNESS_SCRIPT" >&2
  exit 1
fi

for cmd in gh jq git timeout; do
  if ! command -v "$cmd" >/dev/null 2>&1; then
    echo "Error: required command not found: $cmd" >&2
    exit 1
  fi
done

# State variables for cleanup and error handling
CURRENT_STEP="init"
STATUS_LOCKED="false"
PROJECT_ID=""
STATUS_FIELD_ID=""
STATUS_FIELD_JSON=""
BASE_REPO_DIR=""
WORKTREE_DIR=""
PROMPT_FILE="$(mktemp)"
LOG_FILE="$(mktemp)"

# Update the GitHub Project Status field for the current item
set_project_status() {
  local target_status="$1"
  local option_id

  option_id="$(
    jq -r --arg name "$target_status" \
      '.options[] | select(.name == $name) | .id' \
      <<<"$STATUS_FIELD_JSON"
  )"

  if [[ -z "$option_id" ]]; then
    echo "Error: status option '$target_status' not found in project #$PROJECT_NUMBER" >&2
    return 1
  fi

  gh project item-edit \
    --id "$ITEM_ID" \
    --project-id "$PROJECT_ID" \
    --field-id "$STATUS_FIELD_ID" \
    --single-select-option-id "$option_id" >/dev/null
}

# Remove temporary files and worktree on exit
cleanup() {
  rm -f "$PROMPT_FILE" "$LOG_FILE"
  if [[ "$CLEANUP_WORKTREE" == "true" && -n "$WORKTREE_DIR" && -d "$WORKTREE_DIR" && -d "$BASE_REPO_DIR/.git" ]]; then
    git -C "$BASE_REPO_DIR" worktree remove --force "$WORKTREE_DIR" >/dev/null 2>&1 || true
  fi
}

# Mark issue as Failed and post a short error comment on unexpected failure
on_error() {
  local exit_code=$?
  trap - ERR

  echo "[run] Failed at step '$CURRENT_STEP' (exit code: $exit_code)" >&2

  if [[ "$STATUS_LOCKED" == "true" ]]; then
    local log_tail comment_body
    log_tail="$(tail -n 20 "$LOG_FILE" 2>/dev/null || true)"
    comment_body="Agent run failed during step \`${CURRENT_STEP}\` (exit code ${exit_code})."
    if [[ -n "$log_tail" ]]; then
      comment_body+=$'\n\n```\n'"${log_tail}"$'\n```'
    fi

    gh issue comment "$ISSUE_NUMBER" --repo "$REPO" --body "$comment_body" >/dev/null 2>&1 || true
    set_project_status "$FAILED_STATUS" || true
  fi

  exit "$exit_code"
}

trap cleanup EXIT
trap on_error ERR

# Resolve GitHub Project ID and Status field metadata
CURRENT_STEP="load-project-metadata"
PROJECT_ID="$(
  gh project view "$PROJECT_NUMBER" \
    --owner "$PROJECT_OWNER" \
    --format json | jq -r '.id'
)"

STATUS_FIELD_JSON="$(
  gh project field-list "$PROJECT_NUMBER" \
    --owner "$PROJECT_OWNER" \
    --format json | jq '.fields[] | select(.name == "Status")'
)"

STATUS_FIELD_ID="$(jq -r '.id' <<<"$STATUS_FIELD_JSON")"

# Lock item by moving it to In progress
CURRENT_STEP="set-in-progress"
echo "[run] Moving $REPO#$ISSUE_NUMBER to '$IN_PROGRESS_STATUS'"
set_project_status "$IN_PROGRESS_STATUS"
STATUS_LOCKED="true"

# Fetch issue details
CURRENT_STEP="fetch-issue"
issue_json="$(gh issue view "$ISSUE_NUMBER" --repo "$REPO" --json title,body,url)"
issue_title="$(jq -r '.title' <<<"$issue_json")"
issue_body="$(jq -r '.body // ""' <<<"$issue_json")"

# Prepare base clone and isolated worktree
CURRENT_STEP="prepare-worktree"
BASE_REPO_DIR="$WORK_DIR/repos/$REPO"
repo_slug="${REPO//\//-}"
WORKTREE_DIR="$WORK_DIR/runs/${repo_slug}-issue-${ISSUE_NUMBER}"
branch_name="agent/issue-${ISSUE_NUMBER}"

mkdir -p "$(dirname "$BASE_REPO_DIR")" "$WORK_DIR/runs"

if [[ ! -d "$BASE_REPO_DIR/.git" ]]; then
  gh repo clone "$REPO" "$BASE_REPO_DIR" -- --quiet
else
  git -C "$BASE_REPO_DIR" fetch origin --prune --quiet
fi

default_branch="$(
  git -C "$BASE_REPO_DIR" symbolic-ref --short refs/remotes/origin/HEAD 2>/dev/null \
    | sed 's|^origin/||' || true
)"
default_branch="${default_branch:-main}"

if [[ -d "$WORKTREE_DIR" ]]; then
  git -C "$BASE_REPO_DIR" worktree remove --force "$WORKTREE_DIR" >/dev/null 2>&1 || true
fi
git -C "$BASE_REPO_DIR" worktree prune

if git -C "$BASE_REPO_DIR" show-ref --verify --quiet "refs/remotes/origin/$branch_name"; then
  base_ref="origin/$branch_name"
  echo "[run] Continuing existing branch '$branch_name'"
else
  base_ref="origin/$default_branch"
fi

git -C "$BASE_REPO_DIR" worktree add -B "$branch_name" "$WORKTREE_DIR" "$base_ref" --quiet

# Build prompt file and execute configured harness with timeout
CURRENT_STEP="run-harness"
{
  if [[ -f "$PROMPT_TEMPLATE" ]]; then
    cat "$PROMPT_TEMPLATE"
    printf '\n---\n\n'
  fi
  cat <<EOF
Repository: $REPO
Issue: #$ISSUE_NUMBER
Title: $issue_title

Description:
$issue_body
EOF
} >"$PROMPT_FILE"

echo "[run] Running harness '$HARNESS' for $REPO#$ISSUE_NUMBER (timeout: ${TIMEOUT_SECONDS}s)"
timeout "$TIMEOUT_SECONDS" "$HARNESS_SCRIPT" "$WORKTREE_DIR" "$PROMPT_FILE" >"$LOG_FILE" 2>&1

# Commit uncommitted changes and ensure at least one commit exists
CURRENT_STEP="commit-changes"
if [[ -n "$(git -C "$WORKTREE_DIR" status --porcelain)" ]]; then
  git -C "$WORKTREE_DIR" add -A
  git -C "$WORKTREE_DIR" commit -m "Implement #${ISSUE_NUMBER}: ${issue_title}" --quiet
fi

commit_count="$(git -C "$WORKTREE_DIR" rev-list --count "${base_ref}..HEAD")"
if [[ "$commit_count" -eq 0 ]]; then
  echo "Harness produced no changes" >>"$LOG_FILE"
  false
fi

# Push branch and create or reuse Draft PR
CURRENT_STEP="push-and-pr"
echo "[run] Pushing branch '$branch_name'"
git -C "$WORKTREE_DIR" push -u origin "$branch_name" --quiet

pr_url="$(
  gh pr list \
    --repo "$REPO" \
    --head "$branch_name" \
    --state open \
    --json url \
    --jq '.[0].url // ""'
)"

if [[ -n "$pr_url" ]]; then
  echo "[run] Reusing existing open PR ($pr_url)"
else
  pr_url="$(
    gh pr create \
      --repo "$REPO" \
      --head "$branch_name" \
      --base "$default_branch" \
      --draft \
      --title "$issue_title" \
      --body "Closes #${ISSUE_NUMBER}"
  )"
fi

# Move item to In review
CURRENT_STEP="set-in-review"
set_project_status "$IN_REVIEW_STATUS"
echo "[run] Done: Draft PR created ($pr_url) and moved to '$IN_REVIEW_STATUS'"
