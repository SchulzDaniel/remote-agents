#!/usr/bin/env python3
"""Poll a GitHub Project board for Ready issues and dispatch them to run_issue.py."""

from __future__ import annotations

import argparse
import json
import os
import shutil
import signal
import subprocess
import sys
import threading
from pathlib import Path
from types import FrameType
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CONFIG_DIR = REPO_ROOT / "config"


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


def select_candidates(items: list[dict[str, Any]], env: dict[str, str]) -> list[dict[str, Any]]:
    ready = env.get("READY_STATUS") or "Ready"
    prio = env.get("PRIORITY_VALUE") or "Priority"
    allowed = set(env.get("GITHUB_REPOS", "").split())
    limit = int(env.get("MAX_ISSUES_PER_RUN") or "1")

    candidates: list[dict[str, Any]] = []
    for item in items:
        content = item.get("content") or {}
        if content.get("type") != "Issue":
            continue
        status = item.get("status") or item.get("Status") or ""
        if status != ready:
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

    candidates.sort(key=lambda c: (0 if c["priority"] == prio else 1, c["number"]))
    return candidates[:limit]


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

    ready = env.get("READY_STATUS") or "Ready"
    prio = env.get("PRIORITY_VALUE") or "Priority"
    dry_run = (env.get("DRY_RUN") or "true").lower() == "true"

    print(f"[poll] Checking GitHub Project #{number} (owner: {owner}, status: '{ready}')")
    raw = subprocess.check_output(
        ["gh", "project", "item-list", number, "--owner", owner, "--limit", "200", "--format", "json"],
        text=True,
    )
    candidates = select_candidates(json.loads(raw).get("items") or [], env)
    if not candidates:
        print("[poll] Done: no ready issues found")
        return 0

    runner = Path(__file__).resolve().parent / "run_issue.py"
    for item in candidates:
        tag = " [PRIORITY]" if item["priority"] == prio else ""
        print(f"[poll] Selected{tag}: {item['repo']}#{item['number']} - {item['title']} ({item['url']})")
        if dry_run:
            print(f"[poll] DRY_RUN=true, skipping execution for {item['repo']}#{item['number']} (item: {item['id']})")
        else:
            subprocess.run(
                [sys.executable, str(runner), item["repo"], str(item["number"]), item["id"]],
                check=True,
            )
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Poll GitHub Project board for Ready issues.")
    parser.add_argument("--watch", action="store_true", help="Poll continuously until interrupted.")
    parser.add_argument("--interval", type=int, default=None, help="Seconds between polls in --watch mode.")
    args = parser.parse_args(argv)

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
