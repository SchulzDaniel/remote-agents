# remote-agents

[![Tests](https://github.com/SchulzDaniel/remote-agents/actions/workflows/test.yml/badge.svg)](https://github.com/SchulzDaniel/remote-agents/actions/workflows/test.yml)
[![Linting](https://github.com/SchulzDaniel/remote-agents/actions/workflows/linting.yml/badge.svg)](https://github.com/SchulzDaniel/remote-agents/actions/workflows/linting.yml)
[![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue.svg)](https://www.python.org/downloads/)

Modular scripts and configuration for running autonomous coding agents triggered by a GitHub Project board.

## Workflow

```mermaid
flowchart LR
    Backlog --> Ready
    Ready -->|poll_issues.py| InProgress["In progress"]
    InProgress -->|Draft PR + Summary| InReview["In review"]
    InProgress -->|Question on Issue| Blocked
    InProgress -->|Error on Issue| Failed
    InReview -->|PR review comments -> move to Ready| Ready
    Blocked -->|Answer on Issue -> move to Ready| Ready
    Failed -->|Fix & retry -> move to Ready| Ready
    InReview -->|PR merged| Done
```

- **Pickup:** Move an issue to `Ready` (optional `Priority` field moves it to the front of the queue).
- **Execution:** `run_issue.py` locks the item in `In progress`, prepares an isolated `git worktree` on branch `agent/issue-<number>`, and runs the configured harness with a timeout.
- **Blocked / Questions:** If the agent writes `.agent-blocked.md`, the wrapper posts the question to the issue, moves the item to `Blocked`, and preserves the session and worktree for resuming.
- **Draft PR & Summary:** On completion, the wrapper commits, pushes, opens (or updates) a Draft PR including the agent's summary (`.agent-summary.md`), and moves the item to `In review`.
- **Resume & Review Loop:** Moving an issue from `Blocked`, `Failed`, or `In review` back to `Ready` collects new human comments from both the **Issue** and any open **PR** (including inline code review comments) and resumes the saved agent session (`--resume`). Closing the PR and deleting the remote branch triggers a clean restart.

## Components

### Trigger (`scripts/poll_issues.py`)

- Polls a GitHub Project (v2) board for open **Issue** items with status `Ready` (optionally filtered by `GITHUB_REPOS`).
- Prioritizes items where `Priority` is set to `Priority`, then sorts by issue number ascending.
- Dispatches up to `MAX_ISSUES_PER_RUN` items to `scripts/run_issue.py` (or logs only when `DRY_RUN="true"`).

### Wrapper (`scripts/run_issue.py`)

- Manages GitHub Project status transitions (`In progress`, `In review`, `Blocked`, `Failed`).
- Maintains one base clone per repository (`$WORK_DIR/repos/<owner>/<repo>`) and an isolated `git worktree` per run (`$WORK_DIR/runs/...`).
- Persists harness session IDs and last-run timestamps in `$WORK_DIR/state/` for `--resume` across `Blocked`, `Failed`, and PR review iterations.
- Collects new human comments from both the issue and the open PR (ignoring bot comments marked with `<!-- remote-agents -->`).

### Harnesses (`scripts/harnesses/`)

- `agy.py`: Antigravity CLI (`agy`) adapter running non-interactively (`-p --output-format json --sandbox --mode auto`), supporting `--resume`, `AGY_MODEL`, and `AGY_EFFORT`.

### Prompts (`prompts/`)

- `issue-default.md`: Harness-independent workflow instructions (including `.agent-summary.md` and `.agent-blocked.md` conventions). Repository-specific rules belong in `AGENTS.md` / `GEMINI.md` inside each target repository.

## Requirements

### Runtime
- **Python 3.11+** (standard library only, no third-party packages required)
- **GitHub CLI (`gh`)** authenticated with `project` scope:
  ```bash
  gh auth login
  gh auth refresh -s project
  ```
- **Git** with commit identity configured:
  ```bash
  git config --global user.name "Your Name"
  git config --global user.email "you@example.com"
  ```
- **`flock`** (from `util-linux`, used by the `systemd` service)
- **Antigravity CLI (`agy`)** for `HARNESS="agy"`:
  ```bash
  curl -fsSL https://antigravity.google/cli/install.sh | bash
  agy login --no-browser
  agy login --status
  ```

### Development / CI (optional)
- `ruff` and `mypy` for local linting and type checking:
  ```bash
  pip install ruff mypy
  ruff check .
  MYPYPATH=scripts mypy --explicit-package-bases scripts tests
  ```

## GitHub Project Setup

The workflow expects a GitHub Project (v2) with:

- **Status** field options: `Backlog`, `Ready`, `In progress`, `In review`, `Blocked`, `Failed`, `Done`
- **Priority** single-select field with option: `Priority`

Note: Disable conflicting built-in GitHub Project workflows that overwrite `Status` when a Draft PR is opened or linked.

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
| `IN_REVIEW_STATUS` | Status value set after Draft PR creation/update (default: `In review`) |
| `BLOCKED_STATUS` | Status value set when the agent needs human input (default: `Blocked`) |
| `FAILED_STATUS` | Status value set on failure (default: `Failed`) |
| `PRIORITY_VALUE` | Value in the `Priority` field for preferred pickup (default: `Priority`) |
| `MAX_ISSUES_PER_RUN` | Maximum issues selected per run (default: `1`) |
| `DRY_RUN` | When `true`, logs selected issues without running a wrapper (default: `true`) |
| `WORK_DIR` | Base directory for repo clones, worktrees, and session state (default: `$HOME/agent-work`) |
| `HARNESS` | Harness adapter name under `scripts/harnesses/` (default: `agy`) |
| `TIMEOUT_SECONDS` | Max runtime per harness invocation in seconds (default: `1800`) |
| `CLEANUP_WORKTREE` | Remove temporary worktree on completion when `true` (default: `true`; preserved on `Blocked`) |
| `PROMPT_TEMPLATE` | Optional path to a custom workflow prompt (default: `prompts/issue-default.md`) |
| `AGY_MODEL` | Optional `agy` model ID from `agy models` (empty = account default) |
| `AGY_EFFORT` | Optional `agy` effort level (`low`, `medium`, `high`, `xhigh`; leave empty if `AGY_MODEL` already specifies a tier) |

## Usage

Run a manual poll:

```bash
./scripts/poll_issues.py
```

To use an alternate config file:

```bash
CONFIG_FILE=/path/to/custom.env ./scripts/poll_issues.py
```

Run the unit tests:

```bash
python3 -m unittest discover -s tests -v
```

## Automated Operation (`systemd`)

Unit files in `systemd/` run `scripts/poll_issues.py` 1 minute after boot and 2 minutes after each completed run (`OnUnitInactiveSec=2min`), guarded by `flock` against overlapping runs.

Enable as a user timer (expects the repo at `~/repositories/remote-agents`):

```bash
mkdir -p ~/.config/systemd/user
ln -sf ~/repositories/remote-agents/systemd/remote-agents.service ~/.config/systemd/user/
ln -sf ~/repositories/remote-agents/systemd/remote-agents.timer ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now remote-agents.timer
sudo loginctl enable-linger "$USER"
```

Check timer status and logs:

```bash
systemctl --user list-timers remote-agents.timer
journalctl --user -u remote-agents.service -f
```
