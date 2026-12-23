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
- **`gh`** (GitHub CLI) authenticated with `project` scope (or `GH_TOKEN` in `config/github.env`):
  ```bash
  gh auth login
  gh auth refresh -s project
  ```
- **Git** with commit identity configured:
  ```bash
  git config --global user.name "Your Name"
  git config --global user.email "you@example.com"
  ```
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

Configuration is split into three files under `config/` (all `*.env` files are gitignored):

```bash
cp config/github.env.example config/github.env
cp config/runtime.env.example config/runtime.env
cp config/harnesses/agy.env.example config/harnesses/agy.env
```

- **`config/github.env`**: `GH_TOKEN` (optional), `PROJECT_OWNER`, `PROJECT_NUMBER`, `GITHUB_REPOS`, and Project status/priority names (`READY_STATUS`, `IN_PROGRESS_STATUS`, `IN_REVIEW_STATUS`, `BLOCKED_STATUS`, `FAILED_STATUS`, `PRIORITY_VALUE`).
- **`config/runtime.env`**: `POLL_INTERVAL_SECONDS` (default: `120`), `MAX_ISSUES_PER_RUN`, `DRY_RUN`, `WORK_DIR`, `HARNESS` (default: `agy`), `TIMEOUT_SECONDS`, `CLEANUP_WORKTREE`, `PROMPT_TEMPLATE`.
- **`config/harnesses/<harness>.env`**: Harness-specific settings passed only to the harness adapter (e.g., `AGY_MODEL`, `AGY_EFFORT` in `config/harnesses/agy.env`).

## Usage

Run a single poll:

```bash
./scripts/poll_issues.py
```

Run continuously in watch mode (polls every `POLL_INTERVAL_SECONDS` after each completed cycle):

```bash
./scripts/poll_issues.py --watch
./scripts/poll_issues.py --watch --interval 60
```

To use an alternate config directory:

```bash
CONFIG_DIR=/path/to/config ./scripts/poll_issues.py --watch
```

Run the unit tests:

```bash
python3 -m unittest discover -s tests -v
```
