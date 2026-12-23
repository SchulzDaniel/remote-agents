# remote-agents

Modular scripts and configuration for running autonomous coding agents triggered by a GitHub Project board.

## Current Scope

### Layer 1: Trigger (`scripts/poll-issues.sh`)

Polls a GitHub Project (v2) board for issues ready for agent execution:

- Filters for open **Issue** items with status `Ready` (optionally restricted to specific repositories via `GITHUB_REPOS`).
- Prioritizes items where the `Priority` field is set to `Priority`, then sorts by issue number ascending.
- Limits selection to `MAX_ISSUES_PER_RUN` items per run.
- Supports `DRY_RUN="true"` to verify selection without executing the wrapper.

### Layer 2: Wrapper (`scripts/run-issue.sh`)

Orchestrates a single issue from pickup to Draft PR:

- Moves the GitHub Project item to `In progress`.
- Maintains one base clone per repository (`$WORK_DIR/repos/<owner>/<repo>`) and creates an isolated `git worktree` per run (`$WORK_DIR/runs/...`) on branch `agent/issue-<number>`.
- Continues from `origin/agent/issue-<number>` if the branch already exists; otherwise branches from the repository's default branch.
- Runs the configured harness (`scripts/harnesses/<HARNESS>.sh`) with `timeout`.
- Commits changes, pushes the branch, creates a Draft PR (or reuses an existing open PR for that branch), and moves the item to `In review`.
- On any failure after locking, posts an error comment to the issue and moves the item to `Failed`.
- Cleans up the temporary worktree on exit when `CLEANUP_WORKTREE="true"`.

### Layer 5: Harnesses (`scripts/harnesses/`)

- `mock.sh`: Minimal test harness that writes `.agent-mock.txt` to verify the Git and GitHub Project flow without an LLM.

## Prerequisites

- `gh` (GitHub CLI) authenticated with `project` scope:
  ```bash
  gh auth login
  gh auth refresh -s project
  ```
- `jq`, `git`, `timeout`
- Git identity configured for commits:
  ```bash
  git config --global user.name "Your Name"
  git config --global user.email "you@example.com"
  ```

## GitHub Project Setup

The workflow expects a GitHub Project (v2) with:

- **Status** field options: `Backlog`, `Ready`, `In progress`, `In review`, `Done`, `Failed`
- **Priority** single-select field with option: `Priority`

Move an issue to `Ready` to make it eligible for polling.

## Configuration

Create a local config file from the template:

```bash
cp config/project.env.example config/project.env
```

| Variable | Description |
| --- | --- |
| `PROJECT_OWNER` | GitHub username or organization owning the project |
| `PROJECT_NUMBER` | Project number from the GitHub Project URL (`.../projects/<number>`) |
| `GITHUB_REPOS` | Optional space-separated `owner/repo` filter (empty = all repos in project) |
| `READY_STATUS` | Status value that triggers pickup (default: `Ready`) |
| `IN_PROGRESS_STATUS` | Status value set while running (default: `In progress`) |
| `IN_REVIEW_STATUS` | Status value set after Draft PR creation (default: `In review`) |
| `FAILED_STATUS` | Status value set on failure (default: `Failed`) |
| `PRIORITY_VALUE` | Value in the `Priority` field for preferred pickup (default: `Priority`) |
| `MAX_ISSUES_PER_RUN` | Maximum issues selected per run (default: `1`) |
| `DRY_RUN` | When `true`, logs selected issues without running the wrapper (default: `true`) |
| `WORK_DIR` | Base directory for repo clones and temporary worktrees (default: `$HOME/agent-work`) |
| `HARNESS` | Harness adapter name under `scripts/harnesses/` (default: `mock`) |
| `TIMEOUT_SECONDS` | Max runtime per harness invocation in seconds (default: `1800`) |
| `CLEANUP_WORKTREE` | Remove temporary worktree on exit when `true` (default: `true`) |

## Usage

Run a manual poll:

```bash
./scripts/poll-issues.sh
```

To use an alternate config file:

```bash
CONFIG_FILE=/path/to/custom.env ./scripts/poll-issues.sh
```
