#!/usr/bin/env python3
"""Poll a GitHub Project board for Ready issues and dispatch them to run_issue.py."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CONFIG = REPO_ROOT / "config" / "project.env"


def load_env(path: Path | None = None) -> dict[str, str]:
    cfg_path = path or Path(os.environ.get("CONFIG_FILE", DEFAULT_CONFIG))
    if not cfg_path.is_file():
        raise FileNotFoundError(f"Config file not found: {cfg_path}")
    values: dict[str, str] = {}
    for raw in cfg_path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, val = line.split("=", 1)
        val = val.strip()
        if len(val) >= 2 and val[0] == val[-1] and val[0] in {"'", '"'}:
            val = val[1:-1]
        values[key.strip()] = os.path.expandvars(val)
    return values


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


def main() -> int:
    env = load_env()
    owner = env.get("PROJECT_OWNER", "").strip()
    number = env.get("PROJECT_NUMBER", "").strip()
    if not owner or not number:
        print("Error: PROJECT_OWNER and PROJECT_NUMBER must be set", file=sys.stderr)
        return 1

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


if __name__ == "__main__":
    raise SystemExit(main())
