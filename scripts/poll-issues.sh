#!/usr/bin/env bash
set -euo pipefail

# Resolve repo paths and load configuration
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
CONFIG_FILE="${CONFIG_FILE:-$REPO_ROOT/config/project.env}"

if [[ ! -f "$CONFIG_FILE" ]]; then
  echo "Error: config file not found: $CONFIG_FILE" >&2
  exit 1
fi

# shellcheck source=/dev/null
source "$CONFIG_FILE"

# Validate required settings and apply defaults
: "${PROJECT_OWNER:?PROJECT_OWNER must be set in $CONFIG_FILE}"
: "${PROJECT_NUMBER:?PROJECT_NUMBER must be set in $CONFIG_FILE}"
GITHUB_REPOS="${GITHUB_REPOS:-}"
READY_STATUS="${READY_STATUS:-Ready}"
PRIORITY_VALUE="${PRIORITY_VALUE:-Priority}"
MAX_ISSUES_PER_RUN="${MAX_ISSUES_PER_RUN:-1}"
DRY_RUN="${DRY_RUN:-true}"

# Verify required CLI tools and GitHub authentication
for cmd in gh jq; do
  if ! command -v "$cmd" >/dev/null 2>&1; then
    echo "Error: required command not found: $cmd" >&2
    exit 1
  fi
done

if ! gh auth status >/dev/null 2>&1; then
  echo "Error: gh is not authenticated" >&2
  exit 1
fi

# Fetch items from the configured GitHub Project
echo "[poll] Checking GitHub Project #$PROJECT_NUMBER (owner: $PROJECT_OWNER, status: '$READY_STATUS')"

items_json="$(
  gh project item-list "$PROJECT_NUMBER" \
    --owner "$PROJECT_OWNER" \
    --limit 200 \
    --format json
)"

# Filter for Ready issues (optionally restricted by repo), prefer PRIORITY_VALUE, then sort by issue number
candidates_json="$(
  jq \
    --arg ready "$READY_STATUS" \
    --arg prio "$PRIORITY_VALUE" \
    --arg repos "$GITHUB_REPOS" \
    --argjson limit "$MAX_ISSUES_PER_RUN" \
    '
    ($repos | split(" ") | map(select(length > 0))) as $allowed_repos
    | (.items // [])
    | map(
        select(.content.type == "Issue")
        | select((.status // .Status // "") == $ready)
        | .content.repository as $repo
        | select(
            ($allowed_repos | length) == 0
            or ($allowed_repos | index($repo)) != null
          )
      )
    | sort_by(
        (if (.priority // .Priority // "") == $prio then 0 else 1 end),
        .content.number
      )
    | .[:$limit]
    ' <<<"$items_json"
)"

# Exit early if no matching issues are available
count="$(jq 'length' <<<"$candidates_json")"
if [[ "$count" -eq 0 ]]; then
  echo "[poll] Done: no ready issues found"
  exit 0
fi

# Dispatch selected issues to the wrapper script (or log in dry-run mode)
while IFS=$'\x1f' read -r item_id repo number priority title url; do
  prio_tag=""
  if [[ "$priority" == "$PRIORITY_VALUE" ]]; then
    prio_tag=" [PRIORITY]"
  fi

  echo "[poll] Selected${prio_tag}: $repo#$number - $title ($url)"

  if [[ "$DRY_RUN" == "true" ]]; then
    echo "[poll] DRY_RUN=true, skipping execution for $repo#$number (item: $item_id)"
  elif [[ -x "$SCRIPT_DIR/run-issue.sh" ]]; then
    "$SCRIPT_DIR/run-issue.sh" "$repo" "$number" "$item_id"
  else
    echo "[poll] Wrapper not found: $SCRIPT_DIR/run-issue.sh" >&2
  fi
done < <(
  jq -r '.[] | [.id, .content.repository, (.content.number | tostring), (.priority // .Priority // ""), .content.title, .content.url] | join("\u001f")' \
    <<<"$candidates_json"
)
