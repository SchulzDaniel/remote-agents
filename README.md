# remote-agents

[![Tests](https://github.com/SchulzDaniel/remote-agents/actions/workflows/test.yml/badge.svg)](https://github.com/SchulzDaniel/remote-agents/actions/workflows/test.yml)
[![Linting](https://github.com/SchulzDaniel/remote-agents/actions/workflows/linting.yml/badge.svg)](https://github.com/SchulzDaniel/remote-agents/actions/workflows/linting.yml)
[![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue.svg)](https://www.python.org/downloads/)

Autonomous coding agents triggered by a GitHub Project board, deployed with Docker using an orchestrator + disposable sibling-worker architecture.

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
- **Execution:** The orchestrator locks the item in `In progress`, prepares an isolated `git worktree` on branch `agent/issue-<number>`, and spawns a disposable sibling worker container (`docker run --rm`) to run the harness.
- **Blocked / Questions:** If the agent writes `.agent-blocked.md`, the orchestrator posts the question to the issue, moves the item to `Blocked`, and preserves the session and worktree for resuming.
- **Draft PR & Summary:** On completion, the orchestrator commits, pushes, opens (or updates) a Draft PR including the agent's summary (`.agent-summary.md`), cleans up the worktree, and moves the item to `In review`.
- **Resume & Review Loop:** Moving an issue from `Blocked`, `Failed`, or `In review` back to `Ready` collects new human comments from both the **Issue** and any open **PR** (including inline code review comments) and resumes the saved agent session (`--resume`). Closing the PR and deleting the remote branch triggers a clean restart.

## Architecture

- **Orchestrator container (`docker/orchestrator.Dockerfile`):** Lightweight Python + `git` + `gh` + `docker` CLI. Holds the GitHub token and `/var/run/docker.sock`, polls the Project board (`poll_issues.py --watch`), manages worktrees/branches/PRs, and never executes target-repo code.
- **Disposable Worker container (`docker/worker.Dockerfile`):** Spawned per ticket via `docker run --rm` with only the shared work volume (`remote-agents-work:/work`), the persistent `agy` auth volume (`remote-agents-agy-auth:/root/.gemini`), and harness-specific env vars. Has **no** `docker.sock` and **no** `GH_TOKEN`.
- **Harnesses (`scripts/harnesses/`):**
  - `agy.py`: Antigravity CLI (`agy`) adapter (`-p --output-format json --dangerously-skip-permissions` inside the isolated worker container) supporting `--resume`, `AGY_MODEL`, and `AGY_EFFORT`.
- **Prompts (`config/prompts/`):**
  - `issue.md` (created from `issue.md.example`, gitignored): Harness-independent workflow instructions. Repository-specific rules belong in `AGENTS.md` / `GEMINI.md` inside each target repository.

### Volumes & Mounts

No extra host directories are created outside the repository; runtime data is stored in Docker-managed named volumes:

| Mount / Volume | Source → Container Path | Accessible By | Purpose |
| --- | --- | --- | --- |
| Config | `./config` → `/app/config:ro` | Orchestrator only (read-only) | `github.env`, `runtime.env`, `harnesses/*.env`, `prompts/issue.md` |
| Docker socket | `/var/run/docker.sock` | Orchestrator only | Spawns and cleans up disposable sibling workers |
| `remote-agents-work` | Named volume → `/work` | Orchestrator + Worker | Base clones (`/work/repos`), temporary worktrees (`/work/runs`), session state (`/work/state`), and per-run temp files (`/work/tmp`) |
| `remote-agents-agy-auth` | Named volume → `/root/.gemini` | Worker only | Persistent `agy` OAuth login and conversations for `--resume` |

Use `docker compose down` to stop while keeping login and state, or `docker compose down -v` for a full reset.

## Requirements

### Runtime
- **Docker** with **Docker Compose v2** (`docker compose`)
- **GitHub Personal Access Token** (`GH_TOKEN` in `config/github.env`; for user-owned projects via Classic PAT, enable `repo`, `project`, and `read:org` scopes)

### Development / CI (optional)
- **Python 3.11+** (standard library only, no third-party runtime packages)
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

All configuration and prompt templates live under `config/` (local `*.env` and `config/prompts/*.md` files are gitignored):

```bash
cp config/github.env.example config/github.env
cp config/runtime.env.example config/runtime.env
cp config/harnesses/agy.env.example config/harnesses/agy.env
cp config/prompts/issue.md.example config/prompts/issue.md
```

- **`config/github.env`**: `GH_TOKEN`, `GIT_USER_NAME`, `GIT_USER_EMAIL`, `PROJECT_OWNER`, `PROJECT_NUMBER`, `GITHUB_REPOS`.
- **`config/runtime.env`**: `POLL_INTERVAL_SECONDS` (default: `120`), `MAX_ISSUES_PER_RUN` (when `> 1`, selected workers run in parallel), `DRY_RUN`, `HARNESS` (default: `agy`), `WORKER_IMAGE` (default: `remote-agents-worker:latest`), `TIMEOUT_SECONDS`.
- **`config/harnesses/<harness>.env`**: Harness-specific settings passed only to the worker container (e.g., `AGY_MODEL`, `AGY_EFFORT` in `config/harnesses/agy.env`).
- **`config/prompts/issue.md`**: Customizable workflow prompt prepended to every new issue run (falls back to `config/prompts/issue.md.example` if omitted).

## Quickstart (Docker)

1. Build both images (orchestrator + worker):
   ```bash
   docker compose --profile worker build
   ```
2. Sign in to `agy` once (stored in the persistent `remote-agents-agy-auth` volume):
   ```bash
   docker compose run --rm worker agy login --no-browser
   ```
3. Start the orchestrator in the background:
   ```bash
   docker compose up -d
   ```
4. Follow logs:
   ```bash
   docker compose logs -f orchestrator
   ```

## Tests

Run the unit tests locally:

```bash
python3 -m unittest discover -s tests -v
```
