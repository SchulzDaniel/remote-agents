# remote-agents

[![Tests](https://github.com/SchulzDaniel/remote-agents/actions/workflows/test.yml/badge.svg)](https://github.com/SchulzDaniel/remote-agents/actions/workflows/test.yml)
[![Linting](https://github.com/SchulzDaniel/remote-agents/actions/workflows/linting.yml/badge.svg)](https://github.com/SchulzDaniel/remote-agents/actions/workflows/linting.yml)
[![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue.svg)](https://www.python.org/downloads/)

`remote-agents` turns a GitHub Project board into a control plane for autonomous coding agents. Move an issue to **Ready**, and a self-hosted orchestrator spawns an isolated Docker worker to implement the changes and open a Draft PR.

It is built for developers and solo/small-team project leads who want to delegate well-scoped backlog issues to coding agents while keeping **GitHub** (board, issues, and PR reviews) as the single place for tracking, decisions, and code review.

**Strengths**
- **GitHub-native workflow:** No separate dashboard or proprietary UI — issues, PRs, and board statuses are the source of truth.
- **Isolated execution:** Every ticket runs in a disposable Docker worker without access to your GitHub token or Docker socket.
- **Stateful iterations:** Agent sessions are persisted per ticket, so answering a question or leaving PR review comments resumes the existing context instead of starting from scratch.
- **Parallel & extensible:** Supports parallel workers (`MAX_ISSUES_PER_RUN > 1`) and swappable harness adapters.

**Current limitations**
- Uses a single shared worker image (`docker/worker.Dockerfile`) across repositories (no per-repo `.agent/Dockerfile` builds yet).
- Ships with the Antigravity CLI (`agy`) harness out of the box; other CLIs require adding an adapter under `scripts/harnesses/`.
- Designed for self-hosted Linux hosts with Docker (network isolation of the host itself is up to your firewall).

---

## Workflow

```mermaid
flowchart LR
    Backlog --> Ready
    Ready -->|Orchestrator picks up| InProgress["In progress"]
    InProgress -->|Draft PR + Summary| InReview["In review"]
    InProgress -->|Question on Issue| Blocked
    InProgress -->|Error on Issue| Failed
    InReview -->|Comment on PR -> move to Ready| Ready
    Blocked -->|Reply on Issue -> move to Ready| Ready
    Failed -->|Fix & move to Ready| Ready
    InReview -->|Merge PR| Done
```

How you interact with tickets day-to-day:

1. **Backlog → Ready:** Create issues in `Backlog`. When an issue is ready for an agent, move it to **`Ready`**. Set the optional **`Priority`** field to jump the queue.
2. **In progress:** The orchestrator picks up the ticket automatically and moves it to **`In progress`** so it cannot be picked up twice.
3. **In review (normal completion):** The agent opens a **Draft PR** linked to the issue and writes a short summary of what it built (on follow-up runs, it posts an update summary as a PR comment).
   - **If you are happy:** Review, mark ready, and merge the PR → **`Done`**.
   - **If you want changes:** Leave normal or inline code review comments on the **PR** (and/or comments on the issue) and move the ticket back to **`Ready`**. The agent resumes its session, reads all new comments since the last run, and pushes the fixes to the same PR.
4. **Blocked (agent needs input):** If requirements are unclear or a decision is needed, the agent stops, posts its question as a comment on the **Issue**, and moves the ticket to **`Blocked`**.
   - **How to respond:** Reply directly in the **Issue** comments and move the ticket back to **`Ready`**. The agent resumes with your answer and its existing worktree intact.
5. **Failed (error or timeout):** If a run fails or times out, the orchestrator posts a short error report with the last log lines on the **Issue** and moves the ticket to **`Failed`**.
   - **How to respond:** Inspect the error (or add clarification on the issue) and move the ticket back to **`Ready`** to retry.
6. **Clean restart:** To discard previous work and start fresh from the default branch with a new session, close the Draft PR and delete its `agent/issue-<number>` branch before moving the issue back to **`Ready`**.

---

## Architecture

`remote-agents` separates **orchestration** from **code execution** using an orchestrator container and disposable sibling worker containers (*Docker-out-of-Docker*):

```mermaid
flowchart TB
    GH["GitHub Project, Issues & PRs"] <-->|gh CLI + git push| Orch

    subgraph Host["Docker Host"]
        Orch["Orchestrator Container (scripts/main.py --watch)"]
        W1["Worker 1 (docker run --rm)"]
        W2["Worker 2 (docker run --rm)"]
        W3["Worker N (docker run --rm)"]
        VWork[("Volume: remote-agents-work (/work)")]
        VAuth[("Volume: remote-agents-agy-auth (/root/.gemini)")]

        Orch -->|spawns via docker.sock| W1
        Orch -->|spawns via docker.sock| W2
        Orch -->|spawns via docker.sock| W3
        Orch <--> VWork
        W1 <--> VWork
        W2 <--> VWork
        W3 <--> VWork
        W1 <--> VAuth
        W2 <--> VAuth
        W3 <--> VAuth
    end
```

- **Orchestrator (`docker/orchestrator.Dockerfile`):** Runs `scripts/main.py --watch`. Holds the GitHub token and `/var/run/docker.sock`, polls the Project board, manages git base clones, per-issue worktrees, commits, pushes, and PRs, and **never** executes target repository code.
- **Disposable Workers (`docker/worker.Dockerfile`):** Spawned per ticket via `docker run --rm` (in parallel when `MAX_ISSUES_PER_RUN > 1`). Receives only the shared `/work` volume, the persistent `agy` auth volume, and harness-specific env vars — **no** `docker.sock` and **no** `GH_TOKEN`. Removed automatically when the run ends.
- **Harnesses (`scripts/harnesses/`):** Thin adapters invoked inside the worker container (`agy.py` runs `agy -p --output-format json --dangerously-skip-permissions` with `--resume`).

---

## GitHub Project Setup

Create a **GitHub Project (v2)** linked to your target repositories with:

- **Status** field options (exact names):
  `Backlog`, `Ready`, `In progress`, `In review`, `Blocked`, `Failed`, `Done`
- **Priority** single-select field with option:
  `Priority`

> **Important:** Disable any built-in GitHub Project workflows that automatically change `Status` when a Draft PR is opened or linked — otherwise GitHub may overwrite `In review` back to `In progress`.

---

## Installation & Quickstart

### Prerequisites
- **Docker** with **Docker Compose v2** (`docker compose`)
- **GitHub Personal Access Token** (`GH_TOKEN`)
  - For user-owned GitHub Projects via **Classic PAT**, enable the scopes: `repo`, `project`, and `read:org`.

### Setup Steps

1. **Clone the repository:**
   ```bash
   git clone https://github.com/SchulzDaniel/remote-agents.git
   cd remote-agents
   ```
2. **Create your local configuration from the templates:**
   ```bash
   cp config/github.env.example config/github.env
   cp config/runtime.env.example config/runtime.env
   cp config/harnesses/agy.env.example config/harnesses/agy.env
   cp config/prompts/issue.md.example config/prompts/issue.md
   ```
   Edit `config/github.env` (set `GH_TOKEN`, `PROJECT_OWNER`, `PROJECT_NUMBER`, and optionally `GITHUB_REPOS`) and set `DRY_RUN="false"` in `config/runtime.env` once ready.
3. **Build both images and sign in to `agy` once:**
   ```bash
   docker compose --profile worker build
   docker compose run --rm worker agy login --no-browser
   ```
   The login is stored in the persistent `remote-agents-agy-auth` volume and reused by all future worker containers.
4. **Start the orchestrator and follow logs:**
   ```bash
   docker compose up -d
   docker compose logs -f orchestrator
   ```

---

## Configuration

All local `*.env` files and `config/prompts/*.md` are gitignored.

### `config/github.env` (GitHub & Git identity)

| Variable | Required | Description |
| --- | --- | --- |
| `GH_TOKEN` | Yes | Personal Access Token used by `gh` and `git push` |
| `PROJECT_OWNER` | Yes | GitHub username or organization owning the Project |
| `PROJECT_NUMBER` | Yes | Project number from the URL (`.../projects/<number>`) |
| `GITHUB_REPOS` | No | Space-separated `owner/repo` allowlist (empty = all repos in project) |
| `GIT_USER_NAME` | No | Commit author name (default: `Remote Agent`) |
| `GIT_USER_EMAIL` | No | Commit author email (default: `agent@example.com`) |

### `config/runtime.env` (Polling & worker runtime)

| Variable | Default | Description |
| --- | --- | --- |
| `POLL_INTERVAL_SECONDS` | `120` | Wait time between poll cycles in `--watch` mode |
| `MAX_ISSUES_PER_RUN` | `1` | Max tickets processed per cycle (`> 1` runs workers in parallel) |
| `DRY_RUN` | `true` | Log selected tickets without executing workers |
| `HARNESS` | `agy` | Adapter name under `scripts/harnesses/` |
| `WORKER_IMAGE` | `remote-agents-worker:latest` | Docker image used for disposable workers |
| `TIMEOUT_SECONDS` | `1800` | Max runtime per worker before force-stopping |

### `config/harnesses/agy.env` (Passed only to the worker)

| Variable | Default | Description |
| --- | --- | --- |
| `AGY_MODEL` | *(empty)* | Model ID from `agy models` (empty = account default) |
| `AGY_EFFORT` | *(empty)* | Reasoning effort (`low`, `medium`, `high`, `xhigh`; leave empty if encoded in `AGY_MODEL`) |

### `config/prompts/issue.md`
Customizable workflow instructions prepended to every fresh issue run (falls back to `config/prompts/issue.md.example` if omitted). Project-specific coding rules and build/test commands belong in `AGENTS.md` / `GEMINI.md` inside each target repository.

---

## Volumes & Mounts

No extra host directories are created outside this repository; runtime data lives in Docker-managed volumes:

| Mount / Volume | Mapping | Used By | Purpose |
| --- | --- | --- | --- |
| Config | `./config` → `/app/config:ro` | Orchestrator | Local `.env` files and workflow prompt (read-only) |
| Docker socket | `/var/run/docker.sock` | Orchestrator | Spawns and cleans up worker containers |
| `remote-agents-work` | Named volume → `/work` | Orchestrator + Worker | Git clones, per-issue worktrees, and session state |
| `remote-agents-agy-auth` | Named volume → `/root/.gemini` | Worker | Persistent `agy` login and `--resume` history |

Use `docker compose down` to stop while preserving login and session state, or `docker compose down -v` for a full reset.

---

## Development

Requires **Python 3.11+** (standard library only at runtime).

```bash
# Run unit tests
python3 -m unittest discover -s tests -v

# Linting & type checking (same checks as GitHub Actions CI)
pip install ruff mypy
ruff check .
MYPYPATH=scripts mypy --explicit-package-bases scripts tests
```

GitHub Actions runs [Tests](.github/workflows/test.yml) and [Linting](.github/workflows/linting.yml) automatically on pull requests and pushes to `main`.

---

## Security

- **Trusted repositories only:** Worker containers execute the agent unattended (`--dangerously-skip-permissions`). Only run `remote-agents` against repositories where issues and PR comments come from trusted collaborators — untrusted public issues or comments are a prompt-injection vector.
- **Host network isolation:** Isolate the Docker host (e.g., via VM firewall rules) so worker containers can reach the internet for dependencies and APIs without accessing your local/internal network.
