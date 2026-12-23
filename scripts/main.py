#!/usr/bin/env python3
"""GitHub Project poller and single-issue orchestrator for remote coding agents."""

from __future__ import annotations

import argparse
import fcntl
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from types import FrameType
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPT_DIR.parent
DEFAULT_CONFIG_DIR = REPO_ROOT / "config"

BOT_MARKER = "<!-- remote-agents -->"
READY_STATUS = "Ready"
IN_PROGRESS_STATUS = "In progress"
IN_REVIEW_STATUS = "In review"
BLOCKED_STATUS = "Blocked"
FAILED_STATUS = "Failed"
PRIORITY_VALUE = "Priority"


class HarnessError(RuntimeError):
    def __init__(self, message: str, log_output: str = "") -> None:
        super().__init__(message)
        self.log_output = log_output


def load_env(path: Path) -> dict[str, str]:
    """Parse a KEY=VALUE .env file without executing shell code."""
    if not path.is_file():
        raise FileNotFoundError(f"Config file not found: {path}")
    values: dict[str, str] = {}
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, val = line.split("=", 1)
        val = val.strip()
        if len(val) >= 2 and val[0] == val[-1] and val[0] in {"'", '"'}:
            val = val[1:-1]
        values[key.strip()] = os.path.expandvars(val)
    return values


def load_config(config_dir: Path | None = None) -> dict[str, str]:
    """Load github.env and runtime.env from the config directory."""
    base = config_dir or Path(os.environ.get("CONFIG_DIR", DEFAULT_CONFIG_DIR))
    merged = load_env(base / "github.env")
    runtime_path = base / "runtime.env"
    if runtime_path.is_file():
        merged.update(load_env(runtime_path))
    return merged


def load_harness_env(harness: str, config_dir: Path | None = None) -> dict[str, str]:
    """Load optional harness-specific settings from config/harnesses/<harness>.env."""
    base = config_dir or Path(os.environ.get("CONFIG_DIR", DEFAULT_CONFIG_DIR))
    harness_path = base / "harnesses" / f"{harness}.env"
    if not harness_path.is_file():
        return {}
    return load_env(harness_path)


def _run(
    cmd: list[str],
    *,
    check: bool = True,
    env: dict[str, str] | None = None,
    timeout: int | None = None,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(cmd, check=check, capture_output=True, text=True, env=env, timeout=timeout)


def _gh(*args: str) -> str:
    return _run(["gh", *args]).stdout


def _git(repo_dir: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    return _run(["git", "-C", str(repo_dir), *args], check=check)


@contextmanager
def _file_lock(lock_path: Path) -> Iterator[None]:
    """Serialize concurrent access to shared git state across parallel workers."""
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with lock_path.open("w", encoding="utf-8") as fh:
        fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(fh.fileno(), fcntl.LOCK_UN)


def select_candidates(items: list[dict[str, Any]], env: dict[str, str]) -> list[dict[str, Any]]:
    allowed = set(env.get("GITHUB_REPOS", "").split())
    limit = int(env.get("MAX_ISSUES_PER_RUN") or "1")

    candidates: list[dict[str, Any]] = []
    for item in items:
        content = item.get("content") or {}
        if content.get("type") != "Issue":
            continue
        status = item.get("status") or item.get("Status") or ""
        if status != READY_STATUS:
            continue
        repo = content.get("repository") or ""
        if allowed and repo not in allowed:
            continue
        candidates.append(
            {
                "id": item.get("id") or "",
                "repo": repo,
                "number": int(content["number"]),
                "title": content.get("title") or "",
                "url": content.get("url") or "",
                "priority": item.get("priority") or item.get("Priority") or "",
            }
        )

    candidates.sort(key=lambda c: (0 if c["priority"] == PRIORITY_VALUE else 1, c["number"]))
    return candidates[:limit]


def filter_comments(comments: list[dict[str, Any]], since: str = "") -> list[dict[str, Any]]:
    """Keep non-empty human comments created after `since`."""
    result = []
    for c in comments:
        body = (c.get("body") or "").strip()
        ts = c.get("ts") or ""
        if not body or BOT_MARKER in body:
            continue
        if since and ts <= since:
            continue
        result.append(c)
    return result


def format_comments(comments: list[dict[str, Any]]) -> str:
    lines = []
    for c in comments:
        loc = f" on `{c['path']}`" if c.get("path") else ""
        indented = c["body"].replace("\n", "\n  ")
        lines.append(f"- @{c['author']}{loc} ({c['ts']}):\n  {indented}")
    return "\n\n".join(lines)


def build_prompt(
    *,
    repo: str,
    issue_number: int,
    title: str,
    body: str,
    issue_comments: list[dict[str, Any]],
    pr_comments: list[dict[str, Any]],
    session_id: str = "",
    template_path: Path | None = None,
) -> str:
    fmt_issue = format_comments(issue_comments)
    fmt_pr = format_comments(pr_comments)

    if session_id:
        parts = [f"Resuming work on {repo}#{issue_number} ({title})."]
        if fmt_issue or fmt_pr:
            parts.append("New feedback since the previous run:")
            if fmt_issue:
                parts.append(f"### Issue comments\n{fmt_issue}")
            if fmt_pr:
                parts.append(f"### Pull Request comments & reviews\n{fmt_pr}")
        else:
            parts.append(
                "The issue was moved back to Ready without new comments. "
                "Please continue and complete the implementation."
            )
        parts.append(
            "Reminder:\n"
            "- If still blocked on a human decision, write your question(s) to `.agent-blocked.md` and stop.\n"
            "- When finished, write a concise summary of your changes to `.agent-summary.md`.\n"
            "- Do not run `git push` or open pull requests."
        )
        return "\n\n".join(parts) + "\n"

    parts = []
    if template_path and template_path.is_file():
        parts.append(template_path.read_text(encoding="utf-8").strip())
        parts.append("---")
    parts.append(f"Repository: {repo}\nIssue: #{issue_number}\nTitle: {title}\n\nDescription:\n{body}")
    if fmt_issue:
        parts.append(f"### Issue comments\n{fmt_issue}")
    if fmt_pr:
        parts.append(f"### Pull Request comments & reviews\n{fmt_pr}")
    return "\n\n".join(parts) + "\n"


def load_state(path: Path) -> dict[str, str]:
    if not path.is_file():
        return {"session_id": "", "last_run_at": ""}
    data = json.loads(path.read_text(encoding="utf-8"))
    return {"session_id": data.get("session_id") or "", "last_run_at": data.get("last_run_at") or ""}


def save_state(path: Path, session_id: str, timestamp: str | None = None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    ts = timestamp or datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    path.write_text(json.dumps({"session_id": session_id, "last_run_at": ts}, indent=2) + "\n", encoding="utf-8")


def build_worker_cmd(
    *,
    container_name: str,
    worker_image: str,
    work_volume: str,
    work_dir: Path,
    agy_auth_volume: str,
    worktree: Path,
    harness: str,
    prompt_file: Path,
    session_id: str,
    session_out: Path,
    response_out: Path,
    harness_env: dict[str, str],
) -> list[str]:
    """Build the docker run command for a disposable sibling worker container."""
    cmd = [
        "docker",
        "run",
        "--rm",
        "--name",
        container_name,
        "-v",
        f"{work_volume}:{work_dir}",
        "-v",
        f"{agy_auth_volume}:/root/.gemini",
        "-w",
        str(worktree),
        "-e",
        f"SESSION_ID={session_id}",
        "-e",
        f"SESSION_OUT_FILE={session_out}",
        "-e",
        f"RESPONSE_OUT_FILE={response_out}",
    ]
    for key, val in harness_env.items():
        cmd += ["-e", f"{key}={val}"]
    cmd += [
        worker_image,
        "python3",
        f"/app/scripts/harnesses/{harness}.py",
        str(worktree),
        str(prompt_file),
    ]
    return cmd


def _load_status_meta(owner: str, project_number: str) -> tuple[str, str, dict[str, str]]:
    project_id = json.loads(_gh("project", "view", project_number, "--owner", owner, "--format", "json"))["id"]
    fields = json.loads(_gh("project", "field-list", project_number, "--owner", owner, "--format", "json")).get("fields") or []
    status_field = next((f for f in fields if f.get("name") == "Status"), None)
    if not status_field:
        raise RuntimeError(f"Status field not found in project #{project_number}")
    options = {o["name"]: o["id"] for o in status_field.get("options") or []}
    return project_id, status_field["id"], options


def _set_status(project_id: str, field_id: str, options: dict[str, str], item_id: str, target: str) -> None:
    opt_id = options.get(target)
    if not opt_id:
        raise RuntimeError(f"Status option '{target}' not found in project")
    _gh("project", "item-edit", "--id", item_id, "--project-id", project_id, "--field-id", field_id, "--single-select-option-id", opt_id)


def _fetch_pr_comments(repo: str, pr_number: int) -> list[dict[str, Any]]:
    collected: list[dict[str, Any]] = []
    try:
        view = json.loads(_gh("pr", "view", str(pr_number), "--repo", repo, "--json", "comments,reviews"))
    except (subprocess.CalledProcessError, json.JSONDecodeError):
        view = {}
    for c in view.get("comments") or []:
        collected.append({"author": (c.get("author") or {}).get("login") or "unknown", "ts": c.get("createdAt") or "", "body": c.get("body") or ""})
    for r in view.get("reviews") or []:
        collected.append({"author": (r.get("author") or {}).get("login") or "unknown", "ts": r.get("submittedAt") or "", "body": r.get("body") or ""})
    try:
        inline = json.loads(_gh("api", f"repos/{repo}/pulls/{pr_number}/comments"))
    except (subprocess.CalledProcessError, json.JSONDecodeError):
        inline = []
    for ic in inline:
        collected.append({"author": (ic.get("user") or {}).get("login") or "unknown", "ts": ic.get("created_at") or "", "body": ic.get("body") or "", "path": ic.get("path") or ""})
    return collected


def _configure_git_identity(env: dict[str, str], lock_path: Path) -> None:
    with _file_lock(lock_path):
        if env.get("GH_TOKEN"):
            os.environ["GH_TOKEN"] = env["GH_TOKEN"]
            _run(["gh", "auth", "setup-git"], check=False)
        git_name = env.get("GIT_USER_NAME") or "Remote Agent"
        git_email = env.get("GIT_USER_EMAIL") or "agent@example.com"
        _run(["git", "config", "--global", "user.name", git_name], check=False)
        _run(["git", "config", "--global", "user.email", git_email], check=False)
        _run(["git", "config", "--global", "--add", "safe.directory", "*"], check=False)


def run_issue(repo: str, issue_number: int, item_id: str) -> str:
    env = load_config()
    owner = env["PROJECT_OWNER"]
    project_number = env["PROJECT_NUMBER"]
    work_dir = Path(os.environ.get("WORK_DIR") or env.get("WORK_DIR") or "/work").expanduser()
    _configure_git_identity(env, work_dir / "locks" / "gitconfig.lock")
    work_volume = os.environ.get("WORK_VOLUME") or "remote-agents-work"
    agy_auth_volume = os.environ.get("AGY_AUTH_VOLUME") or "remote-agents-agy-auth"
    worker_image = env.get("WORKER_IMAGE") or "remote-agents-worker:latest"
    harness = env.get("HARNESS") or "agy"
    harness_env = load_harness_env(harness)
    timeout_sec = int(env.get("TIMEOUT_SECONDS") or "1800")
    config_dir = Path(os.environ.get("CONFIG_DIR", REPO_ROOT / "config"))
    template = config_dir / "prompts" / "issue.md"
    if not template.is_file():
        template = config_dir / "prompts" / "issue.md.example"

    slug = repo.replace("/", "-")
    base_repo = work_dir / "repos" / repo
    worktree = work_dir / "runs" / f"{slug}-issue-{issue_number}"
    branch = f"agent/issue-{issue_number}"
    state_path = work_dir / "state" / f"{slug}-issue-{issue_number}.json"
    repo_lock = work_dir / "locks" / f"{slug}.lock"
    container_name = f"remote-agent-{slug}-{issue_number}-{os.getpid()}"

    step = "init"
    locked = False
    keep_wt = False
    meta: tuple[str, str, dict[str, str]] | None = None
    session_id = ""
    tmp_files: list[Path] = []

    try:
        step = "load-project-metadata"
        meta = _load_status_meta(owner, project_number)

        step = "set-in-progress"
        print(f"[run] Moving {repo}#{issue_number} to '{IN_PROGRESS_STATUS}'")
        _set_status(*meta, item_id, IN_PROGRESS_STATUS)
        locked = True

        step = "fetch-issue"
        issue_data = json.loads(_gh("issue", "view", str(issue_number), "--repo", repo, "--json", "title,body,comments"))
        title = issue_data.get("title") or ""
        body = issue_data.get("body") or ""
        raw_issue_comments = [
            {"author": (c.get("author") or {}).get("login") or "unknown", "ts": c.get("createdAt") or "", "body": c.get("body") or ""}
            for c in issue_data.get("comments") or []
        ]

        step = "prepare-worktree"
        with _file_lock(repo_lock):
            base_repo.parent.mkdir(parents=True, exist_ok=True)
            worktree.parent.mkdir(parents=True, exist_ok=True)
            if not (base_repo / ".git").is_dir():
                _gh("repo", "clone", repo, str(base_repo), "--", "--quiet")
            else:
                _git(base_repo, "fetch", "origin", "--prune", "--quiet")

            head_ref = _git(base_repo, "symbolic-ref", "--short", "refs/remotes/origin/HEAD", check=False)
            default_branch = head_ref.stdout.strip().removeprefix("origin/") if head_ref.returncode == 0 and head_ref.stdout.strip() else "main"

            state = load_state(state_path)
            local_wt = (worktree / ".git").exists()
            remote_br = _git(base_repo, "show-ref", "--verify", "--quiet", f"refs/remotes/origin/{branch}", check=False).returncode == 0

            # Reset session if both remote branch and local worktree are gone
            if not local_wt and not remote_br:
                state = {"session_id": "", "last_run_at": ""}
            session_id = state["session_id"]

            if local_wt:
                print(f"[run] Reusing existing worktree for '{branch}'")
            else:
                _git(base_repo, "worktree", "prune")
                base_ref = f"origin/{branch}" if remote_br else f"origin/{default_branch}"
                if remote_br:
                    print(f"[run] Continuing existing branch '{branch}'")
                _git(base_repo, "worktree", "add", "-B", branch, str(worktree), base_ref, "--quiet")

        start_head = _git(worktree, "rev-parse", "HEAD").stdout.strip()

        step = "collect-feedback"
        prs = json.loads(_gh("pr", "list", "--repo", repo, "--head", branch, "--state", "open", "--json", "number,url"))
        open_pr = prs[0] if prs else None
        issue_comments = filter_comments(raw_issue_comments, since=state["last_run_at"])
        pr_comments = filter_comments(_fetch_pr_comments(repo, int(open_pr["number"])), since=state["last_run_at"]) if open_pr else []

        step = "run-harness"
        if session_id:
            print(f"[run] Resuming session '{session_id}' for {repo}#{issue_number}")

        prompt_text = build_prompt(
            repo=repo,
            issue_number=issue_number,
            title=title,
            body=body,
            issue_comments=issue_comments,
            pr_comments=pr_comments,
            session_id=session_id,
            template_path=template,
        )
        tmp_dir = work_dir / "tmp"
        tmp_dir.mkdir(parents=True, exist_ok=True)
        fd1, p1 = tempfile.mkstemp(dir=tmp_dir, prefix="prompt-")
        fd2, p2 = tempfile.mkstemp(dir=tmp_dir, prefix="session-")
        fd3, p3 = tempfile.mkstemp(dir=tmp_dir, prefix="response-")
        os.close(fd1)
        os.close(fd2)
        os.close(fd3)
        prompt_file, session_out, response_out = Path(p1), Path(p2), Path(p3)
        tmp_files.extend([prompt_file, session_out, response_out])
        prompt_file.write_text(prompt_text, encoding="utf-8")

        blocked_file = worktree / ".agent-blocked.md"
        summary_file = worktree / ".agent-summary.md"
        blocked_file.unlink(missing_ok=True)
        summary_file.unlink(missing_ok=True)

        docker_cmd = build_worker_cmd(
            container_name=container_name,
            worker_image=worker_image,
            work_volume=work_volume,
            work_dir=work_dir,
            agy_auth_volume=agy_auth_volume,
            worktree=worktree,
            harness=harness,
            prompt_file=prompt_file,
            session_id=session_id,
            session_out=session_out,
            response_out=response_out,
            harness_env=harness_env,
        )

        print(f"[run] Running harness '{harness}' in '{worker_image}' for {repo}#{issue_number} (timeout: {timeout_sec}s)")
        try:
            proc = _run(docker_cmd, check=False, timeout=timeout_sec)
        except subprocess.TimeoutExpired:
            _run(["docker", "rm", "-f", container_name], check=False)
            raise

        new_sid = session_out.read_text(encoding="utf-8").strip()
        if new_sid:
            session_id = new_sid
        if proc.returncode != 0:
            raise HarnessError(
                f"Harness exited with code {proc.returncode}",
                log_output=(proc.stdout or "") + (proc.stderr or ""),
            )

        # Handle Blocked signal from harness
        if blocked_file.is_file() and blocked_file.read_text(encoding="utf-8").strip():
            step = "handle-blocked"
            msg = blocked_file.read_text(encoding="utf-8").strip()
            blocked_file.unlink(missing_ok=True)
            summary_file.unlink(missing_ok=True)
            _gh("issue", "comment", str(issue_number), "--repo", repo, "--body", f"{BOT_MARKER}\n**Agent blocked — input needed:**\n\n{msg}")
            _set_status(*meta, item_id, BLOCKED_STATUS)
            save_state(state_path, session_id)
            keep_wt = True
            print(f"[run] Blocked: posted question to {repo}#{issue_number} and moved to '{BLOCKED_STATUS}'")
            return "blocked"

        summary = (
            summary_file.read_text(encoding="utf-8").strip()
            if summary_file.is_file() and summary_file.read_text(encoding="utf-8").strip()
            else response_out.read_text(encoding="utf-8").strip()
        )
        blocked_file.unlink(missing_ok=True)
        summary_file.unlink(missing_ok=True)

        step = "commit-changes"
        if _git(worktree, "status", "--porcelain").stdout.strip():
            _git(worktree, "add", "-A")
            _git(worktree, "commit", "-m", f"Implement #{issue_number}: {title}", "--quiet")
        if int(_git(worktree, "rev-list", "--count", f"{start_head}..HEAD").stdout.strip() or "0") == 0:
            raise HarnessError(
                "Harness produced no changes",
                log_output=summary or (proc.stdout or "") + (proc.stderr or ""),
            )

        step = "push-and-pr"
        print(f"[run] Pushing branch '{branch}'")
        _git(worktree, "push", "-u", "origin", branch, "--quiet")

        if open_pr:
            pr_url = open_pr["url"]
            print(f"[run] Updated existing open PR ({pr_url})")
            if summary:
                _gh("pr", "comment", str(open_pr["number"]), "--repo", repo, "--body", f"{BOT_MARKER}\n**Agent update summary:**\n\n{summary}")
        else:
            pr_body = f"{summary}\n\nCloses #{issue_number}" if summary else f"Closes #{issue_number}"
            pr_url = _gh("pr", "create", "--repo", repo, "--head", branch, "--base", default_branch, "--draft", "--title", title, "--body", pr_body).strip()

        step = "set-in-review"
        save_state(state_path, session_id)
        _set_status(*meta, item_id, IN_REVIEW_STATUS)
        print(f"[run] Done: Draft PR ready ({pr_url}) and moved to '{IN_REVIEW_STATUS}'")
        return "in_review"

    except (OSError, RuntimeError, ValueError, KeyError, subprocess.SubprocessError) as exc:
        print(f"[run] Failed at step '{step}': {exc}", file=sys.stderr)
        if session_id:
            try:
                save_state(state_path, session_id)
            except OSError as save_err:
                print(f"[run] Warning: failed to save state: {save_err}", file=sys.stderr)
        if locked and meta:
            if isinstance(exc, HarnessError):
                log_output = exc.log_output
            elif isinstance(exc, subprocess.CalledProcessError):
                log_output = (exc.stdout or "") + (exc.stderr or "")
            else:
                log_output = ""
            log_tail = "\n".join(log_output.splitlines()[-20:]).strip()
            if log_tail:
                print(log_tail, file=sys.stderr)
            msg = f"{BOT_MARKER}\nAgent run failed during step `{step}`: {exc}"
            if log_tail:
                msg += f"\n\n```\n{log_tail}\n```"
            try:
                _gh("issue", "comment", str(issue_number), "--repo", repo, "--body", msg)
            except subprocess.SubprocessError as comment_err:
                print(f"[run] Warning: failed to post error comment: {comment_err}", file=sys.stderr)
            try:
                _set_status(*meta, item_id, FAILED_STATUS)
            except (RuntimeError, subprocess.SubprocessError) as status_err:
                print(f"[run] Warning: failed to set Failed status: {status_err}", file=sys.stderr)
        raise
    finally:
        for f in tmp_files:
            f.unlink(missing_ok=True)
        if not keep_wt and worktree.exists() and (base_repo / ".git").is_dir():
            with _file_lock(repo_lock):
                _git(base_repo, "worktree", "remove", "--force", str(worktree), check=False)


def dispatch_candidates(candidates: list[dict[str, Any]], entrypoint: Path) -> int:
    """Run all selected candidates in parallel subprocesses and wait for completion."""
    procs: list[tuple[dict[str, Any], subprocess.Popen[bytes]]] = []
    for item in candidates:
        proc = subprocess.Popen(
            [sys.executable, str(entrypoint), "--run", item["repo"], str(item["number"]), item["id"]]
        )
        procs.append((item, proc))

    failed = False
    for item, proc in procs:
        code = proc.wait()
        if code != 0:
            print(
                f"[poll] Worker failed for {item['repo']}#{item['number']} (exit code: {code})",
                file=sys.stderr,
            )
            failed = True
    return 1 if failed else 0


def poll_once(env: dict[str, str]) -> int:
    owner = env.get("PROJECT_OWNER", "").strip()
    number = env.get("PROJECT_NUMBER", "").strip()
    if not owner or not number:
        print("Error: PROJECT_OWNER and PROJECT_NUMBER must be set", file=sys.stderr)
        return 1

    if env.get("GH_TOKEN"):
        os.environ["GH_TOKEN"] = env["GH_TOKEN"]

    if not shutil.which("gh") or subprocess.run(["gh", "auth", "status"], check=False, capture_output=True).returncode != 0:
        print("Error: gh is not installed or not authenticated", file=sys.stderr)
        return 1

    dry_run = (env.get("DRY_RUN") or "true").lower() == "true"

    print(f"[poll] Checking GitHub Project #{number} (owner: {owner}, status: '{READY_STATUS}')")
    raw = subprocess.check_output(
        ["gh", "project", "item-list", number, "--owner", owner, "--limit", "200", "--format", "json"],
        text=True,
    )
    candidates = select_candidates(json.loads(raw).get("items") or [], env)
    if not candidates:
        print("[poll] Done: no ready issues found")
        return 0

    for item in candidates:
        tag = " [PRIORITY]" if item["priority"] == PRIORITY_VALUE else ""
        print(f"[poll] Selected{tag}: {item['repo']}#{item['number']} - {item['title']} ({item['url']})")
        if dry_run:
            print(f"[poll] DRY_RUN=true, skipping execution for {item['repo']}#{item['number']} (item: {item['id']})")

    if dry_run:
        return 0

    if len(candidates) > 1:
        print(f"[poll] Dispatching {len(candidates)} issues in parallel")
    return dispatch_candidates(candidates, Path(__file__).resolve())


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Poll GitHub Project board and orchestrate agent runs.")
    parser.add_argument("--watch", action="store_true", help="Poll continuously until interrupted.")
    parser.add_argument("--interval", type=int, default=None, help="Seconds between polls in --watch mode.")
    parser.add_argument(
        "--run",
        nargs=3,
        metavar=("REPO", "ISSUE_NUMBER", "ITEM_ID"),
        help="Run a single issue directly instead of polling.",
    )
    args = parser.parse_args(argv)

    if args.run:
        repo, issue_number_str, item_id = args.run
        try:
            run_issue(repo, int(issue_number_str), item_id)
            return 0
        except (OSError, RuntimeError, ValueError, KeyError, subprocess.SubprocessError) as exc:
            print(f"Error: {exc}", file=sys.stderr)
            return 1

    env = load_config()
    if not args.watch:
        return poll_once(env)

    interval = args.interval if args.interval is not None else int(env.get("POLL_INTERVAL_SECONDS") or "120")
    stop_event = threading.Event()

    def _handle_stop(signum: int, _frame: FrameType | None) -> None:
        print(f"[poll] Received signal {signum}, shutting down...")
        stop_event.set()

    signal.signal(signal.SIGINT, _handle_stop)
    signal.signal(signal.SIGTERM, _handle_stop)

    print(f"[poll] Starting watch mode (interval: {interval}s)")
    while not stop_event.is_set():
        try:
            poll_once(load_config())
        except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as exc:
            print(f"[poll] Error during poll cycle: {exc}", file=sys.stderr)
        stop_event.wait(interval)

    print("[poll] Stopped.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
