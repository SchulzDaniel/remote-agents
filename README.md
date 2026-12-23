# remote-agents

Modular scripts and configuration for running autonomous coding agents triggered by a GitHub Project board.

## Current Scope

### Layer 1: Trigger (`scripts/poll-issues.sh`)

Polls a GitHub Project (v2) board for issues ready for agent execution:

- Filters for open **Issue** items with status `Ready` (optionally restricted to specific repositories via `GITHUB_REPOS`).
- Prioritizes items where the `Priority` field is set to `Priority`, then sorts by issue number ascending.
- Limits selection to `MAX_ISSUES_PER_RUN` items per run.
- Supports `DRY_RUN="true"` to verify selection without executing a wrapper.

## Prerequisites

- `gh` (GitHub CLI) authenticated with `project` scope:
  ```bash
  gh auth login
  gh auth refresh -s project
  ```
- `jq`

## GitHub Project Setup

The trigger expects a GitHub Project (v2) with:

- **Status** field options: `Backlog`, `Ready`, `In progress`, `In review`, `Done`
- **Priority** single-select field with option: `Priority`

Move an issue to `Ready` to make it eligible for polling.

## Configuration

Create a local config file from the template:

```bash
cp config/project.env.example config/project.env
```

Set at least:

| Variable | Description |
| --- | --- |
| `PROJECT_OWNER` | GitHub username or organization owning the project |
| `PROJECT_NUMBER` | Project number from the GitHub Project URL (`.../projects/<number>`) |
| `GITHUB_REPOS` | Optional space-separated `owner/repo` filter (empty = all repos in project) |
| `READY_STATUS` | Status value that triggers pickup (default: `Ready`) |
| `PRIORITY_VALUE` | Value in the `Priority` field for preferred pickup (default: `Priority`) |
| `MAX_ISSUES_PER_RUN` | Maximum issues selected per run (default: `1`) |
| `DRY_RUN` | When `true`, logs selected issues without running a wrapper (default: `true`) |

## Usage

Run a manual poll:

```bash
./scripts/poll-issues.sh
```

To use an alternate config file:

```bash
CONFIG_FILE=/path/to/custom.env ./scripts/poll-issues.sh
```
