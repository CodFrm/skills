#!/usr/bin/env python3
"""中断与续接的行为测试。全部走真实的命令行子进程 + 假 pi（不调模型）。

外部中断（有人给 pi / 包装进程发了信号）不是模型失败：不能换模型重跑，也不能记成终态 failed，
要记成 interrupted，由监督者检查后用 resume 在原会话里接着干。
"""
from __future__ import annotations

import importlib.util
import json
import os
import signal
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
_spec = importlib.util.spec_from_file_location("auto_pi_r", HERE / "auto-pi.py")
ap = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ap)

SID = "fake-session-1"

FAKE_PI = '''#!@PY@
# 假 pi：第一次调用按 FAKE_FIRST 行事，带 --session 的调用按 FAKE_RESUME 行事；每次调用把参数记进 FAKE_LOG。
import json, os, signal, sys, time
argv = sys.argv[1:]
def opt(name):
    return argv[argv.index(name) + 1] if name in argv else ""
with open(os.environ["FAKE_LOG"], "a") as f:
    f.write(json.dumps({"argv": argv, "cwd": os.getcwd()}) + "\\n")
def emit(**e):
    print(json.dumps(e), flush=True)
def msg(stop, text="", **kw):
    emit(type="message_end", message={"role": "assistant", "stopReason": stop,
         "content": [{"type": "text", "text": text}] if text else [], **kw})
resumed = opt("--session")
what = os.environ["FAKE_RESUME" if resumed else "FAKE_FIRST"]
if what == "m1-length":     # 只有第一个模型的回复被截断
    what = "length" if opt("--model") == "fake/one" else "ok"
emit(type="session", id="@SID@")
if not resumed:
    d = os.path.join(os.environ["PI_CODING_AGENT_SESSION_DIR"], "proj")
    os.makedirs(d, exist_ok=True)
    provider, model = opt("--model").split("/", 1)
    with open(os.path.join(d, "2026_@SID@.jsonl"), "w") as f:
        for e in ({"type": "session", "id": "@SID@", "cwd": os.getcwd()},
                  {"type": "model_change", "provider": provider, "modelId": model},
                  {"type": "thinking_level_change", "thinkingLevel": opt("--thinking")},
                  {"type": "message", "message": {"role": "user", "content": "do it"}}):
            f.write(json.dumps(e) + "\\n")
emit(type="agent_start")
emit(type="tool_execution_end", toolName="read", isError=False)
if what == "write-429":
    open("changed.txt", "w").write("x")
    emit(type="tool_execution_end", toolName="write", isError=False)
if what.endswith("429"):
    msg("error", errorMessage="429 rate limit")
    emit(type="agent_settled")
    sys.exit(1)
if what == "write-length":  # 改过文件、pi 自己重试过一次 429，最后回复撞上输出上限
    open("changed.txt", "w").write("x")
    emit(type="tool_execution_end", toolName="write", isError=False)
    msg("error", errorMessage="429 rate limit")
if what.endswith("length"):
    time.sleep(float(os.environ.get("FAKE_DELAY", "0")))
    msg("length", "half an answ")
    emit(type="agent_settled")
    sys.exit(0)
if what == "ok":
    time.sleep(float(os.environ.get("FAKE_DELAY", "0")))
    msg("stop", os.environ.get("FAKE_TEXT", "all done"))
    emit(type="agent_settled")
    sys.exit(0)
if what == "abort-exit0":   # 收到 SIGTERM 后记一条 aborted（带半截文字）再以 0 退出
    def onterm(*_):
        msg("aborted", "half an answ", errorMessage="Request aborted")
        sys.exit(0)
    signal.signal(signal.SIGTERM, onterm)
if what == "ignore-term":
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
emit(type="ready")
while True:
    time.sleep(0.1)
'''


def wait_for(cond, timeout: float = 15.0, what: str = "condition"):
    end = time.time() + timeout
    while time.time() < end:
        got = cond()
        if got:
            return got
        time.sleep(0.05)
    raise AssertionError(f"等待超时：{what}")


class Base(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name).resolve()
        self.repo = self.root / "repo"
        self.repo.mkdir()
        for args in (["init", "-q"], ["config", "user.email", "t@example.com"], ["config", "user.name", "t"],
                     ["commit", "-q", "--allow-empty", "-m", "init"]):
            subprocess.run(["git", *args], cwd=self.repo, check=True, capture_output=True)
        # 名册在 skill 目录之外：用 AUTO_PI_CONFIG_DIR 指到临时目录，不碰本机真实配置。
        self.script = self.root / "skill" / "scripts" / "auto-pi.py"
        self.script.parent.mkdir(parents=True)
        self.script.write_bytes((HERE / "auto-pi.py").read_bytes())
        self.config = self.root / "config"
        self.config.mkdir()
        (self.config / "models.json").write_text(json.dumps({
            "notes": ["only-for-this-machine"],
            "models": {"m1": {"model": "fake/one"}, "m2": {"model": "fake/two"}},
            "classes": {"implement": ["m1", "m2"], "research": ["m1", "m2"]},
        }))
        bindir = self.root / "bin"
        bindir.mkdir()
        pi = bindir / "pi"
        pi.write_text(FAKE_PI.replace("@PY@", sys.executable).replace("@SID@", SID))
        pi.chmod(pi.stat().st_mode | stat.S_IXUSR)
        (self.root / "prompt.md").write_text("do it\n")
        self.sessions = self.root / "sessions"
        self.log = self.root / "pi-calls.jsonl"
        self.run_dir = self.root / "run"
        self.env = {**os.environ, "PATH": f"{bindir}{os.pathsep}{os.environ['PATH']}", "FAKE_LOG": str(self.log),
                    "AUTO_PI_CONFIG_DIR": str(self.config),
                    "PI_CODING_AGENT_SESSION_DIR": str(self.sessions), "FAKE_FIRST": "hang", "FAKE_RESUME": "ok"}

    def tearDown(self) -> None:
        # 只清理本用例自己记录过的 pid，不按名字杀。
        for f in [*self.root.glob("run*/wrapper.pid"), *self.root.glob("run*/attempt-*/pi.pid")]:
            if f.exists() and ap.pid_alive(f):
                try:
                    os.kill(int(f.read_text()), signal.SIGKILL)
                except (ProcessLookupError, ValueError):
                    pass
        time.sleep(0.1)
        self.tmp.cleanup()

    # ---- 操作 ----
    def cli(self, *args: str, **env: str) -> subprocess.CompletedProcess:
        return subprocess.run([sys.executable, str(self.script), *args], env={**self.env, **env},
                              capture_output=True, text=True, timeout=60)

    def start(self, *extra: str, mode: str = "write", **env: str) -> None:
        cls = "implement" if mode == "write" else "research"
        p = self.cli("run", "--detach", "--class", cls, "--mode", mode, "--cwd", str(self.repo), "--prompt-file",
                     str(self.root / "prompt.md"), "--run-dir", str(self.run_dir), "--name", "t",
                     "--thinking", "high", *extra, **env)
        self.assertEqual(0, p.returncode, p.stderr)

    def attempts(self) -> list:
        return sorted(p.name for p in self.run_dir.glob("attempt-*"))

    def wait_ready(self, prefix: str = "attempt-1") -> Path:
        def ready():
            for d in self.run_dir.glob(prefix + "-*"):
                ev = d / "events.jsonl"
                if ev.exists() and '"ready"' in ev.read_text() and (d / "pi.pid").exists():
                    return d
            return None
        return wait_for(ready, what=f"{prefix} 的 pi 起来")

    def kill(self, pid_file: Path, sig: int = signal.SIGKILL) -> None:
        os.kill(int(pid_file.read_text()), sig)
        wait_for(lambda: not ap.pid_alive(pid_file), what=f"{pid_file.name} 退出")

    def kill_both(self, prefix: str = "attempt-1") -> Path:
        """包装进程和 pi 都没了，没有 result.json。"""
        adir = self.wait_ready(prefix)
        self.kill(self.run_dir / "wrapper.pid")
        self.kill(adir / "pi.pid")
        return adir

    def state(self) -> str:
        p = self.cli("status", str(self.run_dir))
        self.assertEqual(0, p.returncode, p.stderr)
        return p.stdout.split()[0]

    def result(self) -> dict:
        return json.loads((self.run_dir / "result.json").read_text())

    def calls(self) -> list:
        return [json.loads(x) for x in self.log.read_text().splitlines()]

    def resume_calls(self) -> list:
        return [c for c in self.calls() if "--session" in c["argv"]]

    def wait_result(self) -> dict:
        wait_for(lambda: (self.run_dir / "result.json").exists(), what="result.json")
        return self.result()

    def make_legacy(self, adir: Path) -> None:
        """改造成旧版脚本留下的记录：没有启动参数，补出的结果只有目录名形式的别名、没有模型。"""
        for name in ("start.json",):
            if (adir / name).exists():
                (adir / name).unlink()
        meta = {"class": "implement", "mode": "write", "cwd": str(self.repo), "name": "t",
                "prompt_file": str(self.root / "prompt.md"), "chain": ["fake/one"],
                "started_at": "2026-01-01T00:00:00+00:00"}
        (self.run_dir / "run.json").write_text(json.dumps(meta))
        (self.run_dir / "result.json").write_text(json.dumps({
            **meta, "finished_at": "2026-01-01T01:00:00+00:00", "ok": False, "used": "fake_one", "model": None,
            "session": SID, "recovered": True,
            "attempts": [{"alias": "fake_one", "rc": None, "timeout": False, "seconds": None, "session": SID,
                          "tools_ok": {"bash": 1}, "tools_err": {}, "usage": {}, "cost_usd": 0, "error": "",
                          "last_stop": "toolUse", "degenerate": "", "settled": False, "ok": False,
                          "mutated": True}]}))


class InterruptedStateTest(Base):
    def test_both_processes_killed_is_interrupted_and_keeps_what_resume_needs(self) -> None:
        self.start("--timeout", "77")
        adir = self.kill_both()
        self.assertEqual("interrupted", self.state())
        # 再查一次也不能崩（补出的尝试没有耗时）
        self.assertEqual("interrupted", self.state())
        r = self.result()
        self.assertEqual(("interrupted", False, "m1", "fake/one", SID),
                         (r["status"], r["ok"], r["used"], r["model"], r["session"]))
        start = json.loads((adir / "start.json").read_text())
        self.assertEqual(("fake/one", "high", 77), (start["model"], start["thinking"], start["timeout"]))

    def test_legacy_recovered_result_reads_as_interrupted(self) -> None:
        self.start()
        self.make_legacy(self.kill_both())
        self.assertEqual("interrupted", self.state())

    def test_pi_terminated_externally_does_not_switch_model(self) -> None:
        # Given 只读任务（平时失败就换模型），When 有人只停掉了 pi，Then 不换模型重跑，记成 interrupted
        for first in ("hang", "abort-exit0"):
            with self.subTest(first=first):
                self.run_dir = self.root / f"run-{first}"
                self.start(mode="research", FAKE_FIRST=first)
                adir = self.wait_ready()
                self.kill(adir / "pi.pid", signal.SIGTERM)
                r = self.wait_result()
                self.assertEqual(["attempt-1-m1"], self.attempts())
                self.assertEqual(("interrupted", False), (r.get("status"), r["ok"]))

    def test_half_written_reply_is_not_recovered_as_success(self) -> None:
        # Given 包装进程已死，When pi 写到一半被停（aborted，带半截文字），Then 不能补成 ok
        self.start(FAKE_FIRST="abort-exit0")
        adir = self.wait_ready()
        self.kill(self.run_dir / "wrapper.pid")
        self.kill(adir / "pi.pid", signal.SIGTERM)
        self.assertEqual("interrupted", self.state())

    def test_finished_pi_without_wrapper_is_still_recovered_as_ok(self) -> None:
        self.start(FAKE_FIRST="ok", FAKE_DELAY="1.5")
        wait_for(lambda: list(self.run_dir.glob("attempt-1-*/pi.pid")), what="pi.pid")
        self.kill(self.run_dir / "wrapper.pid")
        wait_for(lambda: self.state() == "ok", what="补出 ok")
        self.assertEqual("ok", self.state())

    def test_own_timeout_is_failed_and_cannot_be_resumed(self) -> None:
        self.start("--timeout", "1", "--no-fallback")
        r = self.wait_result()
        self.assertEqual("failed", r.get("status"))
        p = self.cli("resume", str(self.run_dir))
        self.assertNotEqual(0, p.returncode)
        self.assertIn("failed", p.stderr)
        self.assertEqual([], self.resume_calls())


class OrphanTimeoutTest(Base):
    def test_status_enforces_timeout_after_wrapper_died(self) -> None:
        # Given 包装进程（连同它的计时器）已死，When pi 超过超时，Then status 停掉它并记成超时失败，不是 interrupted
        for first in ("hang", "ignore-term"):
            with self.subTest(first=first):
                self.run_dir = self.root / f"run-{first}"
                self.start("--timeout", "3", FAKE_FIRST=first)
                adir = self.wait_ready()
                self.kill(self.run_dir / "wrapper.pid")
                self.assertEqual("orphan-running", self.state())
                wait_for(lambda: self.state() == "failed", timeout=25, what="超时后收尾")
                self.assertFalse(ap.pid_alive(adir / "pi.pid"))
                self.assertTrue(self.result()["attempts"][-1]["timeout"])


class OrphanTimeoutSafetyTest(unittest.TestCase):
    def test_never_signals_a_process_that_reused_the_pid(self) -> None:
        # Given 早就超时的尝试，pid 已被别的程序复用，When 代管超时，Then 不给它发信号
        other = subprocess.Popen(["sleep", "30"], start_new_session=True)
        try:
            with tempfile.TemporaryDirectory() as d:
                adir = Path(d)
                (adir / "start.json").write_text(json.dumps({"timeout": 1, "started_at": time.time() - 86400}))
                (adir / "pi.pid").write_text(str(other.pid))
                os.utime(adir / "pi.pid", (time.time() - 86400,) * 2)
                ap.enforce_orphan_timeout(adir)
                time.sleep(0.5)
                self.assertIsNone(other.poll())
        finally:
            other.kill()
            other.wait()


class ResumeTest(Base):
    def test_resume_continues_same_session_and_keeps_history(self) -> None:
        self.start("--timeout", "77", "--no-context-files")
        self.kill_both()
        self.assertEqual("interrupted", self.state())
        p = self.cli("resume", str(self.run_dir))
        self.assertEqual(0, p.returncode, p.stdout + p.stderr)
        call, = self.resume_calls()
        argv = call["argv"]
        self.assertEqual((SID, "fake/one", "high", str(self.repo)),
                         (argv[argv.index("--session") + 1], argv[argv.index("--model") + 1],
                          argv[argv.index("--thinking") + 1], os.path.realpath(call["cwd"])))
        self.assertIn("--no-context-files", argv)
        self.assertIn("git status", argv[-1])
        r = self.result()
        self.assertEqual(("ok", True, 2), (r["status"], r["ok"], len(r["attempts"])))
        self.assertEqual(["attempt-1-m1", "attempt-2-m1-resume"], self.attempts())
        self.assertEqual(77, json.loads((self.run_dir / "attempt-2-m1-resume" / "start.json").read_text())["timeout"])
        self.assertEqual(1, len(list(self.run_dir.glob("result-before-resume-*.json"))))
        # 已完成的不能再续
        p = self.cli("resume", str(self.run_dir))
        self.assertNotEqual(0, p.returncode)
        self.assertEqual(1, len(self.resume_calls()))

    def test_resume_works_without_calling_status_first(self) -> None:
        self.start()
        self.kill_both()
        p = self.cli("resume", str(self.run_dir))
        self.assertEqual(0, p.returncode, p.stdout + p.stderr)
        self.assertEqual("ok", self.result()["status"])

    def test_detached_resume_then_wait_sees_new_result(self) -> None:
        # Given 旧的 interrupted 结果还在，When resume --detach 后立刻 wait，Then 等到的是新结果
        self.start()
        self.kill_both()
        self.assertEqual("interrupted", self.state())
        p = self.cli("resume", "--detach", str(self.run_dir), FAKE_DELAY="1")
        self.assertEqual((0, str(self.run_dir)), (p.returncode, p.stdout.strip()), p.stderr)
        w = self.cli("wait", str(self.run_dir), "--poll", "0.1", "--timeout", "20")
        self.assertEqual(0, w.returncode, w.stdout + w.stderr)
        self.assertEqual("ok", self.result()["status"])

    def test_interrupted_resume_can_be_resumed_again(self) -> None:
        self.start()
        self.kill_both()
        self.assertEqual(0, self.cli("resume", "--detach", str(self.run_dir), FAKE_RESUME="hang").returncode)
        self.kill_both("attempt-2")
        self.assertEqual("interrupted", self.state())
        self.assertEqual(0, self.cli("resume", str(self.run_dir)).returncode)
        self.assertEqual(("ok", 3), (self.result()["status"], len(self.result()["attempts"])))

    def test_concurrent_resumes_start_pi_once(self) -> None:
        self.start()
        self.kill_both()
        cmd = [sys.executable, str(self.script), "resume", "--detach", str(self.run_dir)]
        env = {**self.env, "FAKE_DELAY": "3"}
        ps = [subprocess.Popen(cmd, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE) for _ in range(4)]
        for p in ps:
            p.communicate(timeout=30)
        self.assertEqual(1, sum(p.returncode == 0 for p in ps))
        self.assertEqual("running", self.state())
        self.assertEqual(0, self.cli("wait", str(self.run_dir), "--poll", "0.1", "--timeout", "20").returncode)
        self.assertEqual(1, len(self.resume_calls()))

    def test_resume_refuses_while_pi_is_alive(self) -> None:
        self.start()
        self.wait_ready()
        self.assertNotEqual(0, self.cli("resume", str(self.run_dir)).returncode)  # 包装进程还在
        self.kill(self.run_dir / "wrapper.pid")
        p = self.cli("resume", str(self.run_dir))                                # 只剩 pi
        self.assertNotEqual(0, p.returncode)
        self.assertIn("orphan-running", p.stderr)
        self.assertEqual([], self.resume_calls())

    def test_resume_refuses_when_session_or_cwd_is_gone(self) -> None:
        self.start()
        self.kill_both()
        f, = self.sessions.rglob("*.jsonl")
        moved = f.with_suffix(".bak")
        f.rename(moved)
        p = self.cli("resume", str(self.run_dir))
        self.assertNotEqual(0, p.returncode)
        self.assertIn("会话", p.stderr)
        moved.rename(f)
        self.repo.rename(self.root / "repo-gone")
        p = self.cli("resume", str(self.run_dir))
        self.assertNotEqual(0, p.returncode)
        self.assertIn("cwd", p.stderr)
        self.assertEqual([], self.resume_calls())
        # 拒绝不应破坏状态
        self.assertEqual("interrupted", self.state())

    def test_legacy_run_requires_only_what_cannot_be_recovered(self) -> None:
        # Given 旧记录，Then 模型和思考档位从会话文件补；超时和是否读上下文文件补不出来，必须手动给
        self.start()
        self.make_legacy(self.kill_both())
        p = self.cli("resume", str(self.run_dir))
        self.assertNotEqual(0, p.returncode)
        self.assertIn("--timeout", p.stderr)
        self.assertIn("--context-files", p.stderr)
        self.assertNotIn("--model", p.stderr)
        self.assertEqual([], self.resume_calls())
        p = self.cli("resume", str(self.run_dir), "--timeout", "60", "--context-files")
        self.assertEqual(0, p.returncode, p.stdout + p.stderr)
        argv = self.resume_calls()[0]["argv"]
        self.assertEqual(("fake/one", "high"),
                         (argv[argv.index("--model") + 1], argv[argv.index("--thinking") + 1]))
        self.assertNotIn("--no-context-files", argv)

    def test_resume_refuses_to_change_model(self) -> None:
        self.start()
        self.kill_both()
        p = self.cli("resume", str(self.run_dir), "--model", "m2")
        self.assertNotEqual(0, p.returncode)
        self.assertEqual([], self.resume_calls())


class TransientResumeTest(Base):
    def test_second_auto_resume_still_happens_when_first_made_no_change(self) -> None:
        # Given 写任务改过文件后遇到 429，When 第一次续接立刻又 429（这次没改文件），Then 仍按上限再续一次
        self.start("--resume-backoff", "0", "--max-resumes", "2", FAKE_FIRST="write-429", FAKE_RESUME="429")
        self.wait_result()
        self.assertEqual(["attempt-1-m1", "attempt-2-m1-resume", "attempt-3-m1-resume"], self.attempts())

    def test_socket_closed_is_transient(self) -> None:
        self.assertTrue(ap.is_transient({"error": "Connection error.: other side closed (UND_ERR_SOCKET)"}))


class RosterTest(Base):
    def test_models_prints_private_notes(self) -> None:
        p = self.cli("models")
        self.assertEqual(0, p.returncode, p.stderr)
        self.assertIn("only-for-this-machine", p.stdout)
        self.assertIn("fake/one", p.stdout)

    def test_missing_roster_fails_before_detaching(self) -> None:
        # Given 还没配名册，When 派发，Then 当场报错并说明怎么配，不返回一个后台会失败的 run_dir
        (self.config / "models.json").unlink()
        p = self.cli("run", "--detach", "--class", "implement", "--mode", "write", "--cwd", str(self.repo),
                     "--prompt-file", str(self.root / "prompt.md"), "--run-dir", str(self.run_dir))
        self.assertNotEqual(0, p.returncode)
        self.assertEqual("", p.stdout)
        self.assertIn(str(self.config / "models.json"), p.stderr)
        self.assertIn("models.example.json", p.stderr)
        self.assertFalse(self.run_dir.exists())

    def test_status_works_without_roster(self) -> None:
        self.start(FAKE_FIRST="ok")
        self.wait_result()
        (self.config / "models.json").unlink()
        self.assertEqual("ok", self.state())

    def test_example_roster_is_usable(self) -> None:
        (self.config / "models.json").write_bytes((HERE.parent / "models.example.json").read_bytes())
        for cls in ("research", "implement", "bugfix", "hard", "review", "bulk"):
            p = self.cli("pick", cls)
            self.assertEqual(0, p.returncode, p.stdout + p.stderr)


class ForegroundBase(Base):
    def run_fg(self, mode: str = "research", *extra: str, **env: str) -> subprocess.CompletedProcess:
        return self.cli("run", "--class", "implement" if mode == "write" else "research", "--mode", mode,
                        "--cwd", str(self.repo), "--prompt-file", str(self.root / "prompt.md"),
                        "--run-dir", str(self.run_dir), "--name", "t", *extra, **env)

    def progress(self) -> str:
        return (self.run_dir / "progress.log").read_text(encoding="utf-8")


class OutputTest(ForegroundBase):
    """命令的 stdout 会整段进监督者的上下文：只给结论，长度有上限，也不把它引向事件文件。"""

    def test_unfinished_summary_points_to_bounded_progress(self) -> None:
        self.start()
        self.wait_ready()
        out = self.cli("summary", str(self.run_dir)).stdout
        self.assertNotIn("events.jsonl", out)
        self.assertIn(f"status {self.run_dir}", out)
        self.assertIn(f"tail -n 20 {self.run_dir / 'progress.log'}", out)

    def test_unfinished_summary_does_not_point_to_a_missing_progress_log(self) -> None:
        # 旧版前台运行没有 progress.log
        self.run_dir.mkdir()
        out = self.cli("summary", str(self.run_dir)).stdout
        self.assertIn(f"status {self.run_dir}", out)
        self.assertNotIn("progress.log", out)
        self.assertNotIn("events.jsonl", out)

    def test_long_reply_is_clipped_everywhere_but_kept_in_full(self) -> None:
        text = "HEAD" + "甲" * 9000 + "TAIL"
        outs = {"run": self.run_fg(FAKE_FIRST="ok", FAKE_TEXT=text).stdout}
        final = next(self.run_dir.glob("attempt-1-*/final.md"))
        for cmd in ("summary", "wait"):
            outs[cmd] = self.cli(cmd, str(self.run_dir)).stdout
        for cmd, out in outs.items():
            with self.subTest(cmd=cmd):
                self.assertIn("HEAD甲", out)
                self.assertIn("甲TAIL", out)
                self.assertEqual(8000 - len("HEADTAIL"), out.count("甲"))
                self.assertIn(str(final), out)
                self.assertIn(str(len(text)), out)
        self.assertEqual(text, final.read_text(encoding="utf-8"))

    def test_reply_at_the_limit_is_printed_whole(self) -> None:
        text = "甲" * 8000
        out = self.run_fg(FAKE_FIRST="ok", FAKE_TEXT=text).stdout
        self.assertIn(text, out)
        self.assertNotIn("final.md", out)

    def test_foreground_run_keeps_per_event_log_out_of_stdout(self) -> None:
        out = self.run_fg(FAKE_FIRST="ok").stdout
        self.assertNotIn("tool read", out)
        self.assertEqual(1, out.count("all done"))
        self.assertIn("start alias=m1", out)
        self.assertIn("end alias=m1", out)
        for line in ("start alias=m1", "tool read ok", "end alias=m1"):
            self.assertEqual(1, self.progress().count(line), line)

    def test_foreground_resume_keeps_per_event_log_out_of_stdout(self) -> None:
        self.start()
        self.kill_both()
        # 包装进程被杀前不一定来得及记下中断前的事件，所以只看续接新增的部分。
        before = self.progress()
        p = self.cli("resume", str(self.run_dir))
        self.assertEqual(0, p.returncode, p.stdout + p.stderr)
        self.assertNotIn("tool read", p.stdout)
        after = self.progress()
        self.assertTrue(after.startswith(before))
        self.assertEqual(1, after[len(before):].count("tool read ok"))

    def test_detached_progress_is_not_written_twice(self) -> None:
        self.start(FAKE_FIRST="ok")
        self.wait_result()
        for line in ("start alias=m1", "tool read ok", "end alias=m1"):
            self.assertEqual(1, self.progress().count(line), line)


class TruncatedReplyTest(ForegroundBase):
    """stopReason=length：回复撞上输出上限，只有半截，不能当最终结果。"""

    def test_falls_back_when_workspace_is_unchanged(self) -> None:
        for mode in ("research", "write"):
            with self.subTest(mode=mode):
                self.run_dir = self.root / f"run-{mode}"
                p = self.run_fg(mode, FAKE_FIRST="m1-length")
                r = self.result()
                self.assertEqual([("m1", False), ("m2", True)], [(x["alias"], x["ok"]) for x in r["attempts"]])
                self.assertEqual((0, "ok"), (p.returncode, r["status"]))
                self.assertEqual(1, p.stdout.count("输出被截断"))

    def test_changed_workspace_stops_even_after_an_earlier_429(self) -> None:
        # Given 写任务改过文件、早先重试过 429，When 最后是截断，Then 不换模型，也不当临时故障自动续接
        p = self.run_fg("write", "--resume-backoff", "0", FAKE_FIRST="write-length")
        r = self.result()
        self.assertEqual((1, "failed"), (p.returncode, r["status"]))
        self.assertEqual(["m1"], [x["alias"] for x in r["attempts"]])
        self.assertEqual([], self.resume_calls())
        self.assertIn("输出被截断", p.stdout)

    def test_is_not_recovered_as_success_without_wrapper(self) -> None:
        self.start(FAKE_FIRST="write-length", FAKE_DELAY="1.5")
        wait_for(lambda: list(self.run_dir.glob("attempt-1-*/pi.pid")), what="pi.pid")
        self.kill(self.run_dir / "wrapper.pid")
        wait_for(lambda: self.state() not in ("running", "orphan-running"), what="补出结果")
        self.assertEqual("failed", self.state())


class HelpersTest(unittest.TestCase):
    def test_tenth_attempt_is_the_last_one(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            for n in (1, 2, 10):
                (Path(d) / f"attempt-{n}-m1").mkdir()
            self.assertEqual("attempt-10-m1", ap.attempt_dirs(Path(d))[-1].name)

    def test_reused_pid_is_not_alive(self) -> None:
        # Given pid 文件写于很久以前，When 同号进程是后来才启动的，Then 它不是我们的进程
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / "pi.pid"
            f.write_text(str(os.getpid()))
            self.assertTrue(ap.pid_alive(f))
            os.utime(f, (time.time() - 86400 * 30,) * 2)
            self.assertFalse(ap.pid_alive(f))


if __name__ == "__main__":
    unittest.main()
