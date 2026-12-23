"""Unit tests for scripts/main.py."""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

from main import (
    BOT_MARKER,
    build_prompt,
    build_worker_cmd,
    dispatch_candidates,
    filter_comments,
    load_config,
    load_env,
    load_harness_env,
    load_state,
    save_state,
    select_candidates,
)


class TestWorkflow(unittest.TestCase):
    def test_load_env_parses_quotes_and_ignores_comments(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "github.env"
            p.write_text('# comment\nPROJECT_OWNER="alice"\nPROJECT_NUMBER=\'1\'\nDRY_RUN=false\n', encoding="utf-8")
            env = load_env(p)
            self.assertEqual(env["PROJECT_OWNER"], "alice")
            self.assertEqual(env["PROJECT_NUMBER"], "1")
            self.assertEqual(env["DRY_RUN"], "false")

    def test_load_config_and_harness_env_split(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Path(tmp)
            (cfg / "harnesses").mkdir()
            (cfg / "github.env").write_text('PROJECT_OWNER="alice"\nPROJECT_NUMBER="2"\n', encoding="utf-8")
            (cfg / "runtime.env").write_text('HARNESS="agy"\nPOLL_INTERVAL_SECONDS=60\n', encoding="utf-8")
            (cfg / "harnesses" / "agy.env").write_text('AGY_MODEL="model-x"\n', encoding="utf-8")

            merged = load_config(cfg)
            self.assertEqual(merged["PROJECT_OWNER"], "alice")
            self.assertEqual(merged["POLL_INTERVAL_SECONDS"], "60")
            self.assertNotIn("AGY_MODEL", merged)

            harness_env = load_harness_env("agy", cfg)
            self.assertEqual(harness_env["AGY_MODEL"], "model-x")
            self.assertEqual(load_harness_env("missing", cfg), {})

    def test_select_candidates_filters_and_prioritizes(self) -> None:
        items: list[dict[str, Any]] = [
            {"id": "1", "status": "Backlog", "priority": "Priority", "content": {"type": "Issue", "repository": "owner/demo", "number": 1, "title": "A", "url": "https://example.com/1"}},
            {"id": "2", "status": "Ready", "priority": "Priority", "content": {"type": "Issue", "repository": "owner/other", "number": 2, "title": "B", "url": "https://example.com/2"}},
            {"id": "3", "status": "Ready", "priority": "", "content": {"type": "Issue", "repository": "owner/demo", "number": 3, "title": "C", "url": "https://example.com/3"}},
            {"id": "4", "status": "Ready", "priority": "Priority", "content": {"type": "Issue", "repository": "owner/demo", "number": 4, "title": "D", "url": "https://example.com/4"}},
        ]
        env = {"GITHUB_REPOS": "owner/demo", "MAX_ISSUES_PER_RUN": "2"}
        selected = select_candidates(items, env)
        self.assertEqual([c["number"] for c in selected], [4, 3])

    def test_filter_comments_ignores_bot_and_old_entries(self) -> None:
        comments: list[dict[str, Any]] = [
            {"author": "alice", "ts": "2026-01-01T10:00:00Z", "body": "Old"},
            {"author": "bot", "ts": "2026-01-01T12:05:00Z", "body": f"{BOT_MARKER}\nAuto message"},
            {"author": "alice", "ts": "2026-01-01T12:10:00Z", "body": "Please fix X"},
        ]
        kept = filter_comments(comments, since="2026-01-01T12:00:00Z")
        self.assertEqual(len(kept), 1)
        self.assertEqual(kept[0]["body"], "Please fix X")

    def test_build_prompt_fresh_and_resume(self) -> None:
        fresh = build_prompt(
            repo="owner/demo",
            issue_number=1,
            title="Init",
            body="Create scaffold",
            issue_comments=[],
            pr_comments=[],
        )
        self.assertIn("Repository: owner/demo", fresh)
        self.assertIn("Create scaffold", fresh)

        resumed = build_prompt(
            repo="owner/demo",
            issue_number=1,
            title="Init",
            body="Create scaffold",
            issue_comments=[{"author": "alice", "ts": "2026-01-01T12:10:00Z", "body": "Use option B"}],
            pr_comments=[{"author": "alice", "ts": "2026-01-01T12:12:00Z", "body": "Rename var", "path": "app.py"}],
            session_id="conv-123",
        )
        self.assertIn("Resuming work on owner/demo#1", resumed)
        self.assertNotIn("Create scaffold", resumed)
        self.assertIn("Use option B", resumed)
        self.assertIn("on `app.py`", resumed)

    def test_state_roundtrip(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "owner-demo-issue-1.json"
            self.assertEqual(load_state(p), {"session_id": "", "last_run_at": ""})
            save_state(p, "conv-99", timestamp="2026-01-01T12:00:00Z")
            self.assertEqual(load_state(p), {"session_id": "conv-99", "last_run_at": "2026-01-01T12:00:00Z"})

    def test_build_worker_cmd_mounts_volumes_and_harness_env(self) -> None:
        cmd = build_worker_cmd(
            container_name="remote-agent-owner-demo-1-42",
            worker_image="remote-agents-worker:latest",
            work_volume="remote-agents-work",
            work_dir=Path("/work"),
            agy_auth_volume="remote-agents-agy-auth",
            worktree=Path("/work/runs/owner-demo-issue-1"),
            harness="agy",
            prompt_file=Path("/work/tmp/prompt-1"),
            session_id="conv-1",
            session_out=Path("/work/tmp/session-1"),
            response_out=Path("/work/tmp/response-1"),
            harness_env={"AGY_MODEL": "model-x"},
        )
        self.assertEqual(cmd[:3], ["docker", "run", "--rm"])
        self.assertIn("remote-agents-work:/work", cmd)
        self.assertIn("remote-agents-agy-auth:/root/.gemini", cmd)
        self.assertIn("AGY_MODEL=model-x", cmd)
        self.assertIn("SESSION_ID=conv-1", cmd)
        self.assertEqual(cmd[-3:], ["/app/scripts/harnesses/agy.py", "/work/runs/owner-demo-issue-1", "/work/tmp/prompt-1"])

    def test_dispatch_candidates_runs_in_parallel(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            marker_dir = Path(tmp)
            fake_runner = marker_dir / "fake_runner.py"
            fake_runner.write_text(
                "import sys\n"
                "from pathlib import Path\n"
                f"Path({str(marker_dir)!r}, f'done-{{sys.argv[3]}}').write_text(sys.argv[2])\n",
                encoding="utf-8",
            )
            candidates: list[dict[str, Any]] = [
                {"id": "PVTI_1", "repo": "owner/demo", "number": 1},
                {"id": "PVTI_2", "repo": "owner/demo", "number": 2},
            ]
            code = dispatch_candidates(candidates, fake_runner)
            self.assertEqual(code, 0)
            self.assertTrue((marker_dir / "done-1").is_file())
            self.assertTrue((marker_dir / "done-2").is_file())


if __name__ == "__main__":
    unittest.main()
