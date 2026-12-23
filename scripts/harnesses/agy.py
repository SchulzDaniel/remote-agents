#!/usr/bin/env python3
"""Antigravity CLI (agy) harness adapter."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path


def main() -> int:
    if len(sys.argv) != 3:
        print("Usage: agy.py <workdir> <prompt_file>", file=sys.stderr)
        return 1

    workdir = Path(sys.argv[1])
    prompt_file = Path(sys.argv[2])

    if not shutil.which("agy"):
        print("Error: agy CLI is not installed", file=sys.stderr)
        return 1

    # Ensure agy uses file-based token storage in headless runners (e.g., systemd)
    env = os.environ.copy()
    env.setdefault("SSH_CONNECTION", "1")

    if subprocess.run(["agy", "login", "--status"], check=False, env=env, stdout=subprocess.DEVNULL).returncode != 0:
        print("Error: agy is not authenticated (run 'agy login --no-browser')", file=sys.stderr)
        return 1

    cmd = ["agy", "-p", prompt_file.read_text(encoding="utf-8"), "--output-format", "json", "--dangerously-skip-permissions"]
    if env.get("SESSION_ID"):
        cmd += ["--resume", env["SESSION_ID"]]
    if env.get("AGY_MODEL"):
        cmd += ["--model", env["AGY_MODEL"]]
    if env.get("AGY_EFFORT"):
        cmd += ["--effort", env["AGY_EFFORT"]]

    proc = subprocess.run(cmd, check=False, cwd=workdir, env=env, capture_output=True, text=True)
    if proc.stderr:
        print(proc.stderr, file=sys.stderr, end="")
    if proc.returncode != 0:
        if proc.stdout:
            print(proc.stdout, end="")
        return proc.returncode

    session_out = env.get("SESSION_OUT_FILE")
    response_out = env.get("RESPONSE_OUT_FILE")
    try:
        data = json.loads(proc.stdout)
        conv_id = data.get("conversation_id") or data.get("session_id") or ""
        response = data.get("response") or data.get("result") or ""
        if session_out and conv_id:
            Path(session_out).write_text(str(conv_id), encoding="utf-8")
        if response_out and response:
            Path(response_out).write_text(str(response), encoding="utf-8")
    except json.JSONDecodeError:
        if response_out and proc.stdout:
            Path(response_out).write_text(proc.stdout, encoding="utf-8")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
