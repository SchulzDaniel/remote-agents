#!/usr/bin/env bash
set -euo pipefail

# Minimal mock harness for testing the wrapper and GitHub workflow without an LLM
WORKDIR="${1:?WORKDIR is required}"
PROMPT_FILE="${2:?PROMPT_FILE is required}"

{
  echo "mock run: $(date -u +%Y-%m-%dT%H:%M:%SZ)"
  head -n 3 "$PROMPT_FILE"
} >"$WORKDIR/.agent-mock.txt"
