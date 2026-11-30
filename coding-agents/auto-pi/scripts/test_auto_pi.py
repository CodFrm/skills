#!/usr/bin/env python3
"""auto-pi.py 的行为测试：python3 -m unittest discover -s ~/.agents/skills/auto-pi/scripts -v

写任务是否「改过工作区」决定失败后能不能换模型。它必须按工作区的实际变化判断，而不是按 pi 调用过哪些工具：
只读的 bash（git status、go test）不能算改动，否则只读空转到超时的写任务会直接停下、不换模型。
"""
from __future__ import annotations

import contextlib
import importlib.util
import json
import os
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
_spec = importlib.util.spec_from_file_location("auto_pi", HERE / "auto-pi.py")
ap = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ap)


def git(cwd: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True)


def make_repo(root: Path) -> Path:
    repo = root / "repo"
    repo.mkdir()
    git(repo, "init", "-q")
    git(repo, "config", "user.email", "t@example.com")
    git(repo, "config", "user.name", "t")
    (repo / "tracked.txt").write_text("v1\n")
    git(repo, "add", ".")
    git(repo, "commit", "-qm", "init")
    return repo


def tally_with(*tools: str) -> "ap.Tally":
    t = ap.Tally()
    for name in tools:
        t.feed({"type": "tool_execution_end", "toolName": name, "isError": False})
    return t


class WorkspaceFingerprintTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.repo = make_repo(self.root)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_unchanged_repo_keeps_fingerprint(self) -> None:
        # Given 一个 git 仓库，When 只做只读操作，Then 指纹不变
        before = ap.workspace_fingerprint(str(self.repo))
        subprocess.run(["git", "status", "--short"], cwd=self.repo, check=True, capture_output=True)
        self.assertIsNotNone(before)
        self.assertEqual(before, ap.workspace_fingerprint(str(self.repo)))

    def test_tracked_edit_changes_fingerprint(self) -> None:
        before = ap.workspace_fingerprint(str(self.repo))
        (self.repo / "tracked.txt").write_text("v2\n")
        self.assertNotEqual(before, ap.workspace_fingerprint(str(self.repo)))

    def test_new_untracked_file_changes_fingerprint(self) -> None:
        before = ap.workspace_fingerprint(str(self.repo))
        (self.repo / "new.txt").write_text("x\n")
        self.assertNotEqual(before, ap.workspace_fingerprint(str(self.repo)))

    def test_editing_already_dirty_files_changes_fingerprint(self) -> None:
        # Given 开跑前就有未提交改动和未跟踪文件，When 继续改它们的内容，Then 指纹也要变
        (self.repo / "tracked.txt").write_text("dirty\n")
        (self.repo / "untracked.txt").write_text("a\n")
        before = ap.workspace_fingerprint(str(self.repo))
        (self.repo / "untracked.txt").write_text("b\n")
        mid = ap.workspace_fingerprint(str(self.repo))
        self.assertNotEqual(before, mid)
        (self.repo / "tracked.txt").write_text("dirtier\n")
        self.assertNotEqual(mid, ap.workspace_fingerprint(str(self.repo)))

    def test_staged_change_changes_fingerprint(self) -> None:
        (self.repo / "tracked.txt").write_text("v2\n")
        before = ap.workspace_fingerprint(str(self.repo))
        git(self.repo, "add", "tracked.txt")
        (self.repo / "tracked.txt").write_text("v3\n")
        self.assertNotEqual(before, ap.workspace_fingerprint(str(self.repo)))

    def test_commit_changes_fingerprint(self) -> None:
        # Given 干净的仓库，When 改文件并提交（工作区又回到干净），Then 指纹也要变：HEAD 动了就是改过
        before = ap.workspace_fingerprint(str(self.repo))
        (self.repo / "tracked.txt").write_text("v2\n")
        git(self.repo, "commit", "-qam", "change")
        self.assertNotEqual(before, ap.workspace_fingerprint(str(self.repo)))

    def test_non_git_dir_has_no_fingerprint(self) -> None:
        plain = self.root / "plain"
        plain.mkdir()
        self.assertIsNone(ap.workspace_fingerprint(str(plain)))


class AttemptMutatedTest(unittest.TestCase):
    def test_read_only_bash_with_unchanged_workspace_is_not_mutation(self) -> None:
        # 回归：只跑了只读 bash、工作区没变，不能算改过
        self.assertFalse(ap.attempt_mutated("fp", "fp", tally_with("bash", "read")))

    def test_edit_then_revert_is_not_mutation(self) -> None:
        self.assertFalse(ap.attempt_mutated("fp", "fp", tally_with("edit")))

    def test_changed_workspace_is_mutation(self) -> None:
        self.assertTrue(ap.attempt_mutated("fp1", "fp2", tally_with("read")))

    def test_without_fingerprint_falls_back_to_tools(self) -> None:
        # 不在 git 仓库里看不到实际变化，保守地按工具调用判断
        self.assertTrue(ap.attempt_mutated(None, None, tally_with("bash")))
        self.assertFalse(ap.attempt_mutated(None, None, tally_with("read", "grep")))


FAKE_PI = """#!/bin/sh
# 假 pi：报告一次成功的 bash 调用；FAKE_PI_WRITE=1 时真的改一个已跟踪文件；然后挂住直到被超时杀掉。
echo '{"type":"session","id":"fake-session"}'
echo '{"type":"tool_execution_end","toolName":"bash","isError":false}'
if [ "$FAKE_PI_WRITE" = "1" ]; then echo changed >> tracked.txt; fi
exec sleep 30
"""


class WriteTaskTimeoutFallbackTest(unittest.TestCase):
    """端到端：写任务超时后，是否换下一个模型取决于工作区有没有真的变。"""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.repo = make_repo(self.root)
        bindir = self.root / "bin"
        bindir.mkdir()
        pi = bindir / "pi"
        pi.write_text(FAKE_PI)
        pi.chmod(pi.stat().st_mode | stat.S_IXUSR)
        roster = self.root / "models.json"
        roster.write_text(json.dumps({
            "models": {"m1": {"model": "fake/one"}, "m2": {"model": "fake/two"}},
            "classes": {"implement": ["m1", "m2"]},
        }))
        (self.root / "prompt.md").write_text("do it\n")
        self.env = mock.patch.dict(os.environ, {"PATH": f"{bindir}{os.pathsep}{os.environ['PATH']}"})
        self.env.start()
        self.roster = mock.patch.object(ap, "ROSTER_FILE", roster)
        self.roster.start()

    def tearDown(self) -> None:
        self.roster.stop()
        self.env.stop()
        self.tmp.cleanup()

    def run_task(self) -> dict:
        run_dir = self.root / "run"
        argv = ["auto-pi.py", "run", "--class", "implement", "--mode", "write", "--cwd", str(self.repo),
                "--prompt-file", str(self.root / "prompt.md"), "--run-dir", str(run_dir), "--timeout", "2",
                "--max-attempts", "2", "--name", "t"]
        with open(os.devnull, "w") as devnull, mock.patch.object(sys, "argv", argv), \
                contextlib.redirect_stdout(devnull):
            ap.main()
        return json.loads((run_dir / "result.json").read_text())

    def test_read_only_timeout_falls_back_to_next_model(self) -> None:
        # Given 写任务，pi 只跑了只读 bash 就超时，When 工作区没变，Then 换下一个模型
        res = self.run_task()
        self.assertEqual(["m1", "m2"], [a["alias"] for a in res["attempts"]])
        self.assertFalse(res["attempts"][0]["mutated"])

    def test_timeout_after_real_change_does_not_switch_model(self) -> None:
        # Given 写任务，pi 真的改了文件后超时，Then 不换模型（新模型看不到前一个的思路）
        os.environ["FAKE_PI_WRITE"] = "1"
        res = self.run_task()
        self.assertEqual(["m1"], [a["alias"] for a in res["attempts"]])
        self.assertTrue(res["attempts"][0]["mutated"])


if __name__ == "__main__":
    unittest.main()
