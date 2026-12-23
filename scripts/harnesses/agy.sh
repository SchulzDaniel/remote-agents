#!/usr/bin/env bash
set -euo pipefail

# Antigravity CLI (agy) harness adapter
WORKDIR="${1:?WORKDIR is required}"
PROMPT_FILE="${2:?PROMPT_FILE is required}"

if ! command -v agy >/dev/null 2>&1; then
  echo "Error: agy CLI is not installed" >&2
  exit 1
fi

# Ensure agy uses file-based token storage in headless runners (e.g., systemd)
export SSH_CONNECTION="${SSH_CONNECTION:-1}"

if ! agy login --status >/dev/null; then
  echo "Error: agy is not authenticated (run 'agy login --no-browser')" >&2
  exit 1
fi

prompt="$(cat "$PROMPT_FILE")"

# Build non-interactive agy invocation
args=(
  -p "$prompt"
  --sandbox
  --mode auto
)

if [[ -n "${AGY_MODEL:-}" ]]; then
  args+=(--model "$AGY_MODEL")
fi

if [[ -n "${AGY_EFFORT:-}" ]]; then
  args+=(--effort "$AGY_EFFORT")
fi

cd "$WORKDIR"
agy "${args[@]}"
