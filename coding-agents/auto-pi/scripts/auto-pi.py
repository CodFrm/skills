#!/usr/bin/env python3
"""auto-pi：按任务类型从名册里挑模型，派给 pi 执行，记录事件，API 层失败时换下一个模型。

  auto-pi.py models
  auto-pi.py pick <class> [--avoid a,b]
  auto-pi.py run --class <class> --mode <research|write> --cwd DIR --prompt-file FILE [--detach] [选项]
  auto-pi.py status [RUN_DIR ...]        # 不给参数 = 最近 24 小时的全部运行
  auto-pi.py wait RUN_DIR [RUN_DIR ...]  # 阻塞到这些运行全部结束，再打印结果
  auto-pi.py summary RUN_DIR
  auto-pi.py resume RUN_DIR [--detach]   # 续接 interrupted 的运行：原模型、原会话、原目录

长任务一律用 --detach：包装进程脱离调用方的进程树，调用方（例如 Claude Code 会话）退出或重启都不会
杀掉它；pi 的事件直接写进文件而不是管道，所以即使包装进程意外死掉，pi 也能把活干完，status 会据事件
文件补出结果。

stdout 会进监督者的上下文，只打印关键节点和最终回复（过长时只留首尾）；逐条事件（工具名、成败）写进
progress.log。两处都不打印提示词、思考内容、工具参数与结果。
"""
from __future__ import annotations

import argparse
import calendar
import datetime as dt
import fcntl
import hashlib
import json
import os
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

SKILL_DIR = Path(__file__).resolve().parent.parent
# 名册是个人配置（用哪些 provider / 模型），放在 skill 目录之外，避免跟着 skill 一起公开。
CONFIG_DIR = Path(os.environ.get("AUTO_PI_CONFIG_DIR") or Path.home() / ".config" / "auto-pi").expanduser()
ROSTER_FILE = CONFIG_DIR / "models.json"
TOOLS = {
    "research": "read,grep,find,ls",
    "write": "read,bash,edit,write,grep,find,ls",
}
MUTATING_TOOLS = {"bash", "edit", "write"}
THINKING_LEVELS = ["off", "minimal", "low", "medium", "high", "xhigh", "max"]
# 一轮回复里的工具调用超过这个数就判定模型退化（有模型在高思考档位下一轮发了几千次
# 一模一样的 `echo sanity`，直到撞上 65536 输出上限）。正常的并行调用远到不了这个数。
DEGENERATE_TOOL_CALLS = 40
# API 的临时故障：出现在 API 错误原文里就算「可以稍后续接」。
TRANSIENT_MARKERS = ("429", "500", "502", "503", "504", "rate limit", "temporarily unavailable", "overloaded",
                     "upstream", "timed out", "timeout", "connection reset", "econnreset", "other side closed",
                     "und_err_socket")
# 外部中断：pi 被这些信号停掉（负数是直接死于信号，128+N 是它捕获后自己退出）。崩溃类信号（SEGV / ABRT）不算。
INTERRUPT_SIGNALS = (signal.SIGHUP, signal.SIGINT, signal.SIGKILL, signal.SIGTERM)
INTERRUPT_CODES = {-s for s in INTERRUPT_SIGNALS} | {128 + s for s in INTERRUPT_SIGNALS}
# 包装进程死后由 status / wait 代管超时：SIGTERM 后过这么多秒还没退出就 SIGKILL。
ORPHAN_KILL_GRACE = 5
# 汇总里每个运行最多打印这么多字符的最终回复，全文在 final.md。
FINAL_PRINT_LIMIT = 8000
LOCK_FD_ENV = "AUTO_PI_LOCK_FD"
CONTINUE_PROMPT = (
    "Continue the same task from where you stopped; the previous response was interrupted by {why}. "
    "Re-check the working tree (`git status --short`, `git diff`) to see what is already done, do not redo "
    "finished work, stay within the original scope, and finish with the final report the task asked for."
)
RESUME_PROMPT = (
    "Continue the same task from where you stopped; your process was terminated from outside in the middle of the "
    "work. Any command that was running then did not finish: do not trust its partial output, run it again if you "
    "still need it. {check}Do not redo finished work, stay within the original scope, and finish with the final "
    "report the task asked for."
)
RESUME_CHECK = {
    "write": "First re-check the working tree (`git status --short`, `git diff`): someone may have changed it "
             "since; keep changes you did not make. ",
    "research": "",
}
DEGENERATE_HINT = (
    " Your previous response degenerated into dozens of repeated tool calls in a single turn. Issue at most a few "
    "tool calls per turn, never repeat an identical call, and keep your reasoning short."
)


def load_roster() -> dict[str, Any]:
    if not ROSTER_FILE.exists():
        sys.exit(f"auto-pi: 没有模型名册 {ROSTER_FILE}；把 {SKILL_DIR / 'models.example.json'} 复制过去，"
                 "改成 `pi --list-models` 里有的模型")
    return json.loads(ROSTER_FILE.read_text(encoding="utf-8"))


def today() -> dt.date:
    return dt.datetime.now().astimezone().date()


def status_of(entry: dict[str, Any]) -> str:
    exp = entry.get("expires")
    if exp and today() >= dt.date.fromisoformat(exp):
        return "expired"
    return "active"


def resolve(roster: dict[str, Any], ref: str) -> tuple[str, dict[str, Any]]:
    """别名、pi 模型 id 或 aka 都能用；名册外的 provider/id 原样放行。"""
    models = roster["models"]
    if ref in models:
        return ref, models[ref]
    for alias, entry in models.items():
        if ref == entry["model"] or ref in entry.get("aka", []):
            return alias, entry
    if "/" in ref:
        return ref, {"model": ref, "note": "名册外模型"}
    sys.exit(f"auto-pi: 未知模型 {ref!r}；可用别名：{', '.join(models)}")


def candidates(roster: dict[str, Any], cls: str, avoid: set[str]) -> list[tuple[str, dict[str, Any]]]:
    if cls not in roster["classes"]:
        sys.exit(f"auto-pi: 未知任务类型 {cls!r}；可用：{', '.join(roster['classes'])}")
    out = []
    for alias in roster["classes"][cls]:
        entry = roster["models"][alias]
        if alias in avoid or entry["model"] in avoid:
            continue
        if status_of(entry) != "active":
            continue
        out.append((alias, entry))
    return out


def cmd_models(_: argparse.Namespace) -> int:
    roster = load_roster()
    print(f"today: {today()}\nroster: {ROSTER_FILE}")
    for note in roster.get("notes", []):
        print(f"note: {note}")
    for alias, e in roster["models"].items():
        flags = [status_of(e)]
        if e.get("expires"):
            flags.append(f"expires={e['expires']}")
        if e.get("unstable"):
            flags.append("unstable")
        print(f"{alias:8} {e['model']:26} {' '.join(flags)}\n         {e.get('note', '')}")
    print("\nclasses:")
    for cls, chain in roster["classes"].items():
        print(f"  {cls:10} {' > '.join(chain)}")
    return 0


def cmd_pick(a: argparse.Namespace) -> int:
    roster = load_roster()
    cs = candidates(roster, a.cls, set(filter(None, a.avoid.split(","))))
    if not cs:
        print("none")
        return 1
    print(" > ".join(f"{alias}({e['model']})" for alias, e in cs))
    return 0


# ---------- 事件 ----------

def text_of(message: dict[str, Any]) -> str:
    return "\n".join(
        b.get("text", "") for b in message.get("content") or [] if isinstance(b, dict) and b.get("type") == "text"
    ).strip()


def one_line(s: str, limit: int = 600) -> str:
    s = " ".join(s.split())
    return s if len(s) <= limit else s[: limit - 1] + "…"


class Tally:
    def __init__(self) -> None:
        self.session = ""
        self.tools_ok: dict[str, int] = {}
        self.tools_err: dict[str, int] = {}
        self.input = self.output = self.cache_read = 0
        self.cost = 0.0
        self.final = ""
        self.last_stop = ""
        self.error = ""
        self.retries = 0
        self.compactions = 0
        self.settled = False
        self.turn_tool_calls = 0
        self.degenerate = ""

    def feed(self, ev: dict[str, Any]) -> str | None:
        k = str(ev.get("type") or "")
        if k == "turn_start":
            self.turn_tool_calls = 0
            return None
        if k == "message_update":
            sub = (ev.get("assistantMessageEvent") or {}).get("type")
            if sub == "toolcall_start":
                self.turn_tool_calls += 1
                if self.turn_tool_calls > DEGENERATE_TOOL_CALLS and not self.degenerate:
                    self.degenerate = f"{self.turn_tool_calls} tool calls in one turn"
                    return f"degenerate {self.degenerate}"
            return None
        if k == "session":
            self.session = str(ev.get("id") or "")
            return f"session {self.session}"
        if k == "agent_start":
            self.settled = False
            return None
        if k == "agent_settled":
            self.settled = True
            return "settled"
        if k == "tool_execution_end":
            name = str(ev.get("toolName") or "?")
            bucket = self.tools_err if ev.get("isError") else self.tools_ok
            bucket[name] = bucket.get(name, 0) + 1
            return f"tool {name} {'ERR' if ev.get('isError') else 'ok'}"
        if "retry" in k:
            self.retries += 1
            return k
        if "compaction" in k:
            self.compactions += 1
            return k
        if k == "message_end":
            m = ev.get("message") or {}
            if m.get("role") != "assistant":
                return None
            u = m.get("usage") or {}
            self.input += int(u.get("input") or 0)
            self.output += int(u.get("output") or 0)
            self.cache_read += int(u.get("cacheRead") or 0)
            c = u.get("cost")
            if isinstance(c, dict):
                self.cost += float(c.get("total") or 0)
            self.last_stop = str(m.get("stopReason") or "")
            if self.last_stop == "error":
                self.error = one_line(str(m.get("errorMessage") or "unknown error"), 300)
                return f"api_error {self.error}"
            if self.last_stop == "aborted":
                return "aborted"  # 写到一半被停：带着的文字只是半截，不能当最终回复
            if self.last_stop == "length":
                self.final = text_of(m)  # 只有半截：留着供查看，但这次尝试算失败
                return f"truncated {one_line(self.final, 300)}"
            if self.last_stop not in ("toolUse", ""):
                t = text_of(m)
                if t:
                    self.final = t
                    return f"final {one_line(t, 300)}"
        return None

    def mutated(self) -> bool:
        return any(self.tools_ok.get(t) for t in MUTATING_TOOLS)

    def as_dict(self) -> dict[str, Any]:
        return {
            "session": self.session,
            "tools_ok": self.tools_ok,
            "tools_err": self.tools_err,
            "usage": {"input": self.input, "output": self.output, "cacheRead": self.cache_read},
            "cost_usd": round(self.cost, 5),
            "retries": self.retries,
            "compactions": self.compactions,
            "last_stop": self.last_stop,
            "error": self.error,
            "degenerate": self.degenerate,
            "settled": self.settled,
        }


def log(run_dir: Path, msg: str, echo: bool = True) -> None:
    """写进 progress.log；echo 时也打印到 stdout。--detach 时 stdout 就是 progress.log，只写一次。"""
    line = f"[{dt.datetime.now().strftime('%H:%M:%S')}] {msg}"
    with open(run_dir / "progress.log", "a", encoding="utf-8") as f:
        try:
            same = os.path.samestat(os.fstat(f.fileno()), os.fstat(sys.stdout.fileno()))
        except (OSError, ValueError):  # stdout 被换成了没有 fd 的对象
            same = False
        f.write(line + "\n")
    if echo and not same:
        print(line, flush=True)


def capped_thinking(entry: dict[str, Any], level: str) -> str:
    """名册里给了 max_thinking 的模型，思考档位不超过它。"""
    cap = entry.get("max_thinking")
    if level and cap and THINKING_LEVELS.index(level) > THINKING_LEVELS.index(cap):
        return cap
    return level


def is_transient(res: dict[str, Any]) -> bool:
    """API 临时故障（限流、5xx、断连）；我们自己的超时、模型退化、输出被截断与外部中断不算。"""
    # 截断要单独排除：error 里可能还留着 pi 自己重试成功过的 429。
    if res.get("timeout") or res.get("degenerate") or res.get("interrupted") or res.get("last_stop") == "length":
        return False
    err = str(res.get("error") or "").lower()
    return bool(err) and any(m in err for m in TRANSIENT_MARKERS)


def write_json(path: Path, obj: dict[str, Any]) -> None:
    """先写临时文件再替换：读的人不会看到半份，写到一半被杀也不会留下坏文件。"""
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def write_pid(path: Path, pid: int) -> None:
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_text(str(pid))
    os.replace(tmp, path)


def read_json(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}


def attempt_no(adir: Path) -> int:
    try:
        return int(adir.name.split("-")[1])
    except (IndexError, ValueError):
        return 0


def attempt_dirs(run_dir: Path) -> list[Path]:
    """按序号排（按名字排时 attempt-10 会跑到 attempt-2 前面）。"""
    return sorted(run_dir.glob("attempt-*"), key=attempt_no)


def lock_run(run_dir: Path, wait: float = 1.0) -> int | None:
    """运行目录的独占锁，拿不到返回 None。包装进程全程持有；进程一死内核就自动放开，不会留下死锁。"""
    fd = os.open(run_dir / "run.lock", os.O_RDWR | os.O_CREAT, 0o600)
    end = time.time() + wait
    while True:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return fd
        except BlockingIOError:
            if time.time() >= end:
                os.close(fd)
                return None
            time.sleep(0.05)


def own_run(run_dir: Path) -> int:
    """包装进程拿到本次运行的锁并登记自己的 pid。--detach 时锁由父进程拿好、经继承的 fd 交过来，中间没有空档。"""
    inherited = os.environ.pop(LOCK_FD_ENV, "")
    if inherited:
        fd = int(inherited)
        os.set_inheritable(fd, False)  # 不能再传给 pi，否则包装进程死了锁还被 pi 占着
    else:
        got = lock_run(run_dir)
        if got is None:
            sys.exit(f"auto-pi: {run_dir} 正被另一个 auto-pi 进程使用")
        fd = got
    write_pid(run_dir / "wrapper.pid", os.getpid())
    return fd


def _git(cwd: str, *args: str) -> bytes | None:
    try:
        p = subprocess.run(["git", *args], cwd=cwd, capture_output=True, timeout=120)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return p.stdout if p.returncode == 0 else None


def workspace_fingerprint(cwd: str) -> str | None:
    """git 工作区此刻的指纹：HEAD、已跟踪文件的改动（工作区 + 暂存区）和未跟踪文件的路径与内容。
    开跑前后各取一次，不同就说明 pi 真的改了工作区。不在 git 仓库里（或 git 出错）返回 None。"""
    top = _git(cwd, "rev-parse", "--show-toplevel")
    if top is None:
        return None
    root = top.decode().strip()
    h = hashlib.sha256()
    # HEAD 也算进去：pi 改完再提交，工作区又回到干净，只看改动会误判成没改过。还没有提交的新仓库没有 HEAD，记为空。
    h.update((_git(root, "rev-parse", "--verify", "-q", "HEAD") or b"") + b"\0\0")
    for args in (("status", "--porcelain=v1", "-z", "--untracked-files=all"),
                 ("diff", "--binary", "--no-ext-diff"),
                 ("diff", "--cached", "--binary", "--no-ext-diff")):
        out = _git(root, *args)
        if out is None:
            return None
        h.update(out + b"\0\0")
    untracked = _git(root, "ls-files", "--others", "--exclude-standard", "-z")
    if untracked is None:
        return None
    for rel in filter(None, untracked.split(b"\0")):
        h.update(rel + b"\0")
        try:
            h.update(hashlib.sha256((Path(root) / os.fsdecode(rel)).read_bytes()).digest())
        except OSError:
            h.update(b"<unreadable>")
    return h.hexdigest()


def attempt_mutated(before: str | None, after: str | None, tally: Tally) -> bool:
    """这次尝试有没有改过工作区。有指纹就按实际变化判断（只读的 bash 不算）；
    拿不到指纹（不在 git 仓库里）时看不到变化，保守地按有没有成功调用过 bash / edit / write 判断。"""
    if before is None or after is None:
        return tally.mutated()
    return before != after


def attempt(alias: str, entry: dict[str, Any], a: argparse.Namespace, prompt: str, adir: Path,
            session: str = "", thinking: str = "") -> dict[str, Any]:
    adir.mkdir(parents=True, exist_ok=True)
    thinking = capped_thinking(entry, thinking or a.thinking)
    cmd = ["pi", "--mode", "json", "--no-approve", "--no-extensions", "--no-skills", "--no-prompt-templates",
           "--model", entry["model"], "--tools", TOOLS[a.mode], "--name", a.name]
    if thinking:
        cmd += ["--thinking", thinking]
    if a.no_context_files:
        cmd.append("--no-context-files")
    session = session or a.session
    if session:
        cmd += ["--session", session]
    cmd.append(prompt)
    env = {**os.environ, "PI_TELEMETRY": "0", "PI_SKIP_VERSION_CHECK": "1"}
    tally = Tally()
    fp_before = workspace_fingerprint(a.cwd) if a.mode == "write" else None
    t0 = time.time()
    log(adir.parent, f"start alias={alias} model={entry['model']} mode={a.mode} thinking={thinking} cwd={a.cwd}"
        + (f" resume={session}" if session else ""))
    # 启动参数先落盘：包装进程随时可能被杀，续接和代管超时只能靠这份记录。
    write_json(adir / "start.json", {
        "alias": alias, "model": entry["model"], "thinking": thinking, "timeout": a.timeout, "session": session,
        "no_context_files": a.no_context_files, "max_resumes": a.max_resumes, "resume_backoff": a.resume_backoff,
        "started_at": t0})
    ev_path = adir / "events.jsonl"
    # pi 的 stdout 直接落文件、不走管道：包装进程被杀时管道一断，pi 下一次写就会因 SIGPIPE 死掉，
    # 活干到一半、也没有结果。落文件后包装进程只是「读者」，死了也不影响 pi。
    with open(ev_path, "w", encoding="utf-8") as ev_out, open(adir / "stderr.log", "w") as err_out:
        # stdin 必须接 /dev/null：stdin 不是终端时 pi 会读它拼进提示词，继承到一个不关闭的管道就会一直挂着。
        proc = subprocess.Popen(cmd, cwd=a.cwd, stdin=subprocess.DEVNULL, stdout=ev_out, stderr=err_out,
                                env=env, text=True, start_new_session=True)
    write_pid(adir / "pi.pid", proc.pid)
    timed_out = threading.Event()

    def stop() -> None:
        try:
            os.killpg(proc.pid, signal.SIGTERM)
        except ProcessLookupError:
            pass

    def kill() -> None:
        timed_out.set()
        stop()

    timer = threading.Timer(a.timeout, kill)
    timer.start()
    try:
        with open(ev_path, encoding="utf-8") as reader:
            buf = ""
            while True:
                chunk = reader.readline()
                if chunk:
                    buf += chunk
                    if not buf.endswith("\n"):
                        continue
                    raw, buf = buf, ""
                    try:
                        ev = json.loads(raw)
                    except json.JSONDecodeError:
                        continue
                    if isinstance(ev, dict):
                        line = tally.feed(ev)
                        if line:
                            log(adir.parent, line, echo=False)
                        if tally.degenerate and proc.poll() is None:
                            stop()  # 退化的回复会一直刷到输出上限，越早停越省
                    continue
                if proc.poll() is not None:
                    # 进程已退出：把最后残留的半行也吃掉再收尾。
                    rest = buf + reader.read()
                    for raw in rest.splitlines():
                        try:
                            ev = json.loads(raw)
                        except json.JSONDecodeError:
                            continue
                        if isinstance(ev, dict):
                            line = tally.feed(ev)
                            if line:
                                log(adir.parent, line, echo=False)
                    break
                time.sleep(0.2)
        rc = proc.wait()
    except KeyboardInterrupt:
        kill()
        proc.wait()
        raise
    finally:
        timer.cancel()
    res = {
        "alias": alias,
        "model": entry["model"],
        "rc": rc,
        "timeout": timed_out.is_set(),
        "seconds": round(time.time() - t0, 1),
        **tally.as_dict(),
    }
    res["session"] = tally.session or session
    failed = (rc != 0 or timed_out.is_set() or tally.last_stop in ("error", "aborted", "length") or not tally.final
              or bool(tally.degenerate))
    res["ok"] = not failed
    res["interrupted"] = (failed and not timed_out.is_set() and not tally.degenerate
                          and (rc in INTERRUPT_CODES or tally.last_stop == "aborted"))
    fp_after = workspace_fingerprint(a.cwd) if fp_before is not None else None
    res["mutated"] = attempt_mutated(fp_before, fp_after, tally)
    res["mutated_by"] = "workspace" if fp_after is not None else "tools"
    res["thinking"] = thinking
    (adir / "final.md").write_text(tally.final, encoding="utf-8")
    write_json(adir / "attempt.json", res)
    log(adir.parent, f"end alias={alias} ok={res['ok']} rc={rc} sec={res['seconds']} mutated={res['mutated']}"
        + (" timeout" if res["timeout"] else "") + (" interrupted" if res["interrupted"] else "") + (f" error={tally.error}" if tally.error else "")
        + (f" degenerate={tally.degenerate}" if tally.degenerate else "")
        + (" truncated" if tally.last_stop == "length" else ""))
    return res


def spawn_detached(run_dir: Path, argv: list[str], lock_fd: int) -> int:
    """把 argv 拉起成脱离调用方进程树的后台包装进程（锁一并交给它），打印 run_dir 后立刻返回。"""
    with open(run_dir / "progress.log", "a", encoding="utf-8") as out:
        # start_new_session = setsid：新会话、新进程组，调用方退出时发给它进程组的 SIGHUP/SIGTERM 到不了这里。
        proc = subprocess.Popen([sys.executable, str(Path(__file__).resolve()), *argv], stdin=subprocess.DEVNULL,
                                stdout=out, stderr=subprocess.STDOUT, start_new_session=True, close_fds=True,
                                pass_fds=(lock_fd,), env={**os.environ, LOCK_FD_ENV: str(lock_fd)})
    write_pid(run_dir / "wrapper.pid", proc.pid)
    print(run_dir)
    return 0


def detach(a: argparse.Namespace) -> int:
    """把 run 本身（去掉 --detach）重新拉起成后台进程。"""
    load_roster()  # 没配名册就当场报错，别等到后台才失败
    a.name = a.name or f"auto-pi-{a.cls}"
    stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    run_dir = Path(a.run_dir or f"/tmp/auto-pi/{stamp}-{a.name}").resolve()
    run_dir.mkdir(parents=True, exist_ok=True)
    os.chmod(run_dir, 0o700)
    lock_fd = lock_run(run_dir)
    if lock_fd is None:
        sys.exit(f"auto-pi: {run_dir} 正被另一个 auto-pi 进程使用")
    argv = [x for x in sys.argv[1:] if x != "--detach"]
    if "--run-dir" not in argv:
        argv += ["--run-dir", str(run_dir)]
    return spawn_detached(run_dir, argv, lock_fd)


def read_pid(pid_file: Path) -> int | None:
    try:
        return int(pid_file.read_text().strip())
    except (OSError, ValueError):
        return None


def pid_alive(pid_file: Path) -> bool:
    pid = read_pid(pid_file)
    if pid is None:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        pass
    # 僵尸进程 kill(0) 也成功；ps 的状态列以 Z 开头就算死了。
    out = subprocess.run(["ps", "-o", "stat=,lstart=", "-p", str(pid)], capture_output=True, text=True,
                         env={**os.environ, "LC_ALL": "C", "TZ": "UTC"}).stdout.split(None, 1)
    if not out or out[0].startswith("Z"):
        return False
    # 我们的进程一定早于它的 pid 文件；比文件还晚启动的，是 pid 被别的进程复用了（留几秒余量）。
    try:
        started = calendar.timegm(time.strptime(out[1].strip(), "%a %b %d %H:%M:%S %Y"))
        return started <= pid_file.stat().st_mtime + 5
    except (IndexError, ValueError, OSError):
        return True  # 看不出启动时间就当它还活着：宁可不续，也不能起第二个


def replay(adir: Path) -> Tally:
    t = Tally()
    ev = adir / "events.jsonl"
    if ev.exists():
        for raw in ev.read_text(encoding="utf-8", errors="replace").splitlines():
            try:
                e = json.loads(raw)
            except json.JSONDecodeError:
                continue
            if isinstance(e, dict):
                t.feed(e)
    return t


def recover_attempt(adir: Path) -> dict[str, Any]:
    """一次尝试的结果：包装进程写过 attempt.json 就用它，否则据启动参数和事件补。"""
    done = read_json(adir / "attempt.json")
    if done:
        return done
    start = read_json(adir / "start.json")
    t = replay(adir)
    timeout = (adir / "orphan-timeout").exists()
    # 没走到 settled 就是没跑完：之前哪怕有过一段回复，后面也可能还在干活，不能当成完成。
    ok = (t.settled and bool(t.final) and t.last_stop not in ("error", "aborted", "length") and not timeout
          and not t.degenerate)
    interrupted = not ok and not timeout and not t.degenerate and (not t.settled or t.last_stop == "aborted")
    return {"alias": start.get("alias") or adir.name.split("-", 2)[-1], "model": start.get("model"), "rc": None,
            "timeout": timeout, "seconds": None, **t.as_dict(), "session": t.session or start.get("session", ""),
            "ok": ok, "interrupted": interrupted, "mutated": t.mutated(), "mutated_by": "tools",
            "thinking": start.get("thinking", "")}


def result_status(r: dict[str, Any]) -> str:
    """result.json 的结论。旧版补出的结果没有 status：那时不区分中断，也可能把半截回复记成 ok，按事件统计重判。"""
    if r.get("status"):
        return str(r["status"])
    last = (r.get("attempts") or [{}])[-1]
    if r.get("recovered") and not last.get("settled") and not last.get("timeout") and not last.get("degenerate"):
        return "interrupted"
    return "ok" if r.get("ok") else "failed"


def derive_result(run_dir: Path) -> dict[str, Any] | None:
    """包装进程和 pi 都不在、又没有 result.json 时，据各次尝试推出结果（只推算，不写文件）。一次都没开始返回 None。"""
    adirs = attempt_dirs(run_dir)
    if not adirs:
        return None
    attempts = [recover_attempt(d) for d in adirs]
    last = attempts[-1]
    # 最后一次尝试已经收尾、是临时故障：包装进程是在等待续接时死的，同样能接着干。
    status = "ok" if last["ok"] else "interrupted" if last.get("interrupted") or is_transient(last) else "failed"
    return {**read_json(run_dir / "run.json"), "finished_at": dt.datetime.now().astimezone().isoformat(),
            "ok": status == "ok", "status": status, "used": last["alias"], "model": last.get("model"),
            "session": last["session"], "attempts": attempts, "recovered": True}


def enforce_orphan_timeout(adir: Path) -> None:
    """包装进程死后计时器也没了：pi 超过自己的超时就由查状态的人停掉。旧版记录里没有超时，不管。"""
    start = read_json(adir / "start.json")
    if not start.get("timeout") or time.time() - start["started_at"] <= start["timeout"]:
        return
    pid, marker = read_pid(adir / "pi.pid"), adir / "orphan-timeout"
    if pid is None or not pid_alive(adir / "pi.pid"):
        return  # 已经不在，或 pid 被别的程序复用：绝不能发信号
    if not marker.exists():
        marker.write_text("")  # 先记原因再停：收尾时据此判成超时失败，而不是外部中断
        sig = signal.SIGTERM
    elif time.time() - marker.stat().st_mtime > ORPHAN_KILL_GRACE:
        sig = signal.SIGKILL
    else:
        return
    try:
        os.killpg(pid, sig)
    except (ProcessLookupError, PermissionError):
        pass


def live_state(run_dir: Path) -> str | None:
    """还有进程在跑时返回 running / orphan-running，都不在返回 None。"""
    wrapper = run_dir / "wrapper.pid"
    if read_pid(wrapper) != os.getpid() and pid_alive(wrapper):
        return "running"
    if any(pid_alive(d / "pi.pid") for d in attempt_dirs(run_dir)):
        # 旧版前台运行不写 wrapper.pid，没法知道包装进程在不在，当作正常运行。
        return "orphan-running" if wrapper.exists() else "running"
    return None


def run_state(run_dir: Path) -> dict[str, Any]:
    """一次运行此刻的状态。包装进程死了但 pi 也不在时，据事件文件补写 result.json（标 recovered）。"""
    res_f = run_dir / "result.json"
    st: dict[str, Any] = {"run_dir": str(run_dir), "name": read_json(run_dir / "run.json").get("name", run_dir.name)}

    def finished() -> dict[str, Any]:
        r = read_json(res_f)
        st.update(state=result_status(r), used=r.get("used"), recovered=r.get("recovered", False),
                  seconds=sum(x.get("seconds") or 0 for x in r.get("attempts", [])))
        return st

    if res_f.exists():
        return finished()
    adirs = attempt_dirs(run_dir)
    last = adirs[-1] if adirs else None
    if last:
        st["used"] = read_json(last / "start.json").get("alias") or last.name.split("-", 2)[-1]
        if (last / "events.jsonl").exists():
            st["last_event_age_s"] = round(time.time() - (last / "events.jsonl").stat().st_mtime)
    st["state"] = live_state(run_dir)
    if st["state"] == "running":
        return st
    # 下面会停进程、写结果，都要拿着锁做：拿不到说明有包装进程刚接手（例如 resume 正在启动）。
    lock_fd = lock_run(run_dir)
    if lock_fd is None:
        st["state"] = "running"
        return st
    try:
        if res_f.exists():
            return finished()
        st["state"] = live_state(run_dir)
        if st["state"] == "orphan-running" and last:
            enforce_orphan_timeout(last)  # 跑完（或被停掉）后再查一次 status 会补出结果
        if st["state"]:
            return st
        out = derive_result(run_dir)
        if out is None:
            st["state"] = "dead"
            return st
        final = attempt_dirs(run_dir)[-1] / "final.md"
        if not final.exists():
            final.write_text(replay(final.parent).final, encoding="utf-8")
        write_json(res_f, out)
        return finished()
    finally:
        os.close(lock_fd)


def recent_runs(hours: float = 24) -> list[Path]:
    root = Path("/tmp/auto-pi")
    if not root.exists():
        return []
    cutoff = time.time() - hours * 3600
    return sorted(p for p in root.iterdir() if p.is_dir() and (p / "run.json").exists() and p.stat().st_mtime >= cutoff)


def format_state(st: dict[str, Any]) -> str:
    extra = []
    if st.get("used"):
        extra.append(f"used={st['used']}")
    if st.get("last_event_age_s") is not None:
        extra.append(f"last_event={st['last_event_age_s']}s ago")
    if st.get("recovered"):
        extra.append("recovered-from-events")
    return f"{st['state']:15} {st['name']:28} {' '.join(extra)}  {st['run_dir']}"


def cmd_status(a: argparse.Namespace) -> int:
    dirs = [Path(d).resolve() for d in a.run_dirs] or recent_runs()
    for d in dirs:
        print(format_state(run_state(d)))
    return 0


def cmd_wait(a: argparse.Namespace) -> int:
    dirs = [Path(d).resolve() for d in a.run_dirs]
    deadline = time.time() + a.timeout if a.timeout else None
    while True:
        states = [run_state(d) for d in dirs]
        if all(s["state"] not in ("running", "orphan-running") for s in states):
            break
        if deadline and time.time() > deadline:
            print("auto-pi wait: 超时，仍在运行：")
            for s in states:
                print(format_state(s))
            return 2
        time.sleep(a.poll)
    for s in states:
        print(format_state(s))
    for d in dirs:
        print_summary(d)
    return 0 if all(s["state"] == "ok" for s in states) else 1


def cmd_run(a: argparse.Namespace) -> int:
    if a.detach:
        return detach(a)
    roster = load_roster()
    a.cwd = str(Path(a.cwd).resolve())
    if not Path(a.cwd).is_dir():
        sys.exit(f"auto-pi: cwd 不是目录：{a.cwd}")
    if a.session and not a.model:
        sys.exit("auto-pi: --session 必须同时给 --model（用原会话的模型）")
    prompt = Path(a.prompt_file).read_text(encoding="utf-8")
    a.name = a.name or f"auto-pi-{a.cls}"
    stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    run_dir = Path(a.run_dir or f"/tmp/auto-pi/{stamp}-{a.name}").resolve()
    run_dir.mkdir(parents=True, exist_ok=True)
    os.chmod(run_dir, 0o700)
    own_run(run_dir)  # 锁随进程退出自动放开

    if a.model:
        chain = [resolve(roster, a.model)]
        if status_of(chain[0][1]) == "expired":
            log(run_dir, f"warning: {chain[0][0]} 已过期（{chain[0][1].get('expires')}），按指定仍尝试")
        if not a.no_fallback:
            chain += [c for c in candidates(roster, a.cls, set(filter(None, a.avoid.split(","))))
                      if c[0] != chain[0][0]]
    else:
        chain = candidates(roster, a.cls, set(filter(None, a.avoid.split(","))))
        if a.no_fallback:
            chain = chain[:1]
    chain = chain[: a.max_attempts]
    if not chain:
        sys.exit("auto-pi: 没有可用模型（全部过期 / 被排除）")
    if a.session and len(chain) > 1:
        chain = chain[:1]  # 续接会话只用原模型，不跨模型兜底

    meta = {"class": a.cls, "mode": a.mode, "cwd": a.cwd, "name": a.name, "prompt_file": str(Path(a.prompt_file).resolve()),
            "chain": [c[0] for c in chain], "started_at": dt.datetime.now().astimezone().isoformat()}
    (run_dir / "run.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    log(run_dir, f"run_dir={run_dir} chain={' > '.join(c[0] for c in chain)}")

    attempts: list[dict[str, Any]] = []
    for i, (alias, entry) in enumerate(chain, 1):
        attempts += attempt_with_resumes(alias, entry, a, prompt, run_dir, len(attempts) + 1)
        res = attempts[-1]
        if res["ok"]:
            break
        if res["interrupted"]:
            log(run_dir, "stop: pi 被外部中断，不换模型；由监督者检查后用 resume 续接")
            break
        if a.mode == "write" and any(x["mutated"] for x in attempts):
            log(run_dir, "stop: 已经改过工作区，不自动换模型；由监督者看 diff 决定续接（--session）还是回滚重派")
            break
        if i < len(chain):
            log(run_dir, f"fallback: {alias} 失败且未改动工作区，换 {chain[i][0]}")
    return finish(run_dir, meta, attempts)


def attempt_with_resumes(alias: str, entry: dict[str, Any], a: argparse.Namespace, prompt: str, run_dir: Path,
                         n: int, session: str = "", thinking: str = "") -> list[dict[str, Any]]:
    """用一个模型跑一次，需要时在同一会话里自动续接；n 是起始尝试序号。给了 session 就是在续接已有会话。

    改过工作区之后不能换模型（新模型看不到前一个的思路），但同一会话可以接着干：
    API 临时故障等一会儿续接；模型退化降低思考档位、带提醒续接一次。"""
    base = f"{alias.replace('/', '_')}"
    backoff = [int(x) for x in a.resume_backoff.split(",") if x.strip()]
    res = attempt(alias, entry, a, prompt, run_dir / f"attempt-{n}-{base}{'-resume' if session else ''}",
                  session=session, thinking=thinking)
    attempts = [res]
    resumes = degenerate_resumes = 0
    # 看这个会话里有没有改过，而不是只看最后一次：续接后立刻又 429 的那次什么都没改，但前面改过。
    while (not res["ok"] and res.get("session") and a.mode == "write"
           and (session or any(x["mutated"] for x in attempts))):
        if is_transient(res) and resumes < a.max_resumes:
            wait = backoff[min(resumes, len(backoff) - 1)] if backoff else 60
            resumes += 1
            log(run_dir, f"resume: API 临时故障（{res['error'][:80]}），{wait}s 后续接同一会话（第 {resumes}/{a.max_resumes} 次）")
            time.sleep(wait)
            why, level = "a transient API error", thinking
        elif res.get("degenerate") and degenerate_resumes < 1:
            degenerate_resumes += 1
            log(run_dir, f"resume: 模型退化（{res['degenerate']}），降到 thinking=low 续接同一会话一次")
            why, level = "a degenerate response", "low"
        else:
            break
        follow = CONTINUE_PROMPT.format(why=why) + (DEGENERATE_HINT if res.get("degenerate") else "")
        res = attempt(alias, entry, a, follow, run_dir / f"attempt-{n + len(attempts)}-{base}-resume",
                      session=res["session"], thinking=level)
        attempts.append(res)
    return attempts


def finish(run_dir: Path, meta: dict[str, Any], attempts: list[dict[str, Any]]) -> int:
    final = attempts[-1]
    status = "ok" if final["ok"] else "interrupted" if final.get("interrupted") else "failed"
    write_json(run_dir / "result.json", {
        **meta, "finished_at": dt.datetime.now().astimezone().isoformat(), "ok": final["ok"], "status": status,
        "used": final["alias"], "model": final["model"], "session": final["session"], "attempts": attempts})
    print_summary(run_dir)
    return 0 if final["ok"] else 1


# ---------- 续接被中断的运行 ----------

def session_info(session: str) -> dict[str, Any] | None:
    """在 pi 的会话目录里找这个会话，读出它最后用的模型和思考档位。找不到、或里面还没有任务提示时返回 None。"""
    agent_dir = Path(os.environ.get("PI_CODING_AGENT_DIR") or Path.home() / ".pi" / "agent").expanduser()
    roots = [os.environ.get("PI_CODING_AGENT_SESSION_DIR")]
    try:
        roots.append(read_json(agent_dir / "settings.json").get("sessionDir"))
    except json.JSONDecodeError:
        pass
    roots.append(str(agent_dir / "sessions"))
    for root in filter(None, roots):
        for f in Path(root).expanduser().rglob(f"*_{session}.jsonl"):
            info: dict[str, Any] = {}
            has_prompt = False
            for raw in f.read_text(encoding="utf-8", errors="replace").splitlines():
                try:
                    e = json.loads(raw)
                except json.JSONDecodeError:
                    continue
                if not isinstance(e, dict):
                    continue
                if e.get("type") == "model_change" and e.get("provider") and e.get("modelId"):
                    info["model"] = f"{e['provider']}/{e['modelId']}"
                elif e.get("type") == "thinking_level_change":
                    info["thinking"] = e.get("thinkingLevel")
                elif e.get("type") == "message" and (e.get("message") or {}).get("role") == "user":
                    has_prompt = True
            if has_prompt:
                return info
    return None


def plan_resume(a: argparse.Namespace, run_dir: Path) -> dict[str, Any]:
    """检查能不能续接，并凑齐参数。必须拿着锁调用；只读，拒绝时不留下任何改动。"""
    def refuse(why: str) -> None:
        sys.exit(f"auto-pi resume: 拒绝续接 {run_dir}：{why}")

    meta = read_json(run_dir / "run.json")
    if not meta:
        refuse("没有 run.json")
    live = live_state(run_dir)
    if live:
        refuse(f"还有进程在跑（{live}），用 wait 等它结束")
    prev = read_json(run_dir / "result.json") or derive_result(run_dir)
    if not prev:
        refuse("一次尝试都没开始，直接重新派发")
    status = result_status(prev)
    if status != "interrupted":
        refuse(f"状态是 {status}，只有 interrupted 能续接")
    if not Path(meta["cwd"]).is_dir():
        refuse(f"cwd 已不存在：{meta['cwd']}")
    if not prev.get("session"):
        refuse("没有记录到 pi 会话 ID，检查工作区后重新派发")
    info = session_info(prev["session"])
    if info is None:
        refuse(f"找不到 pi 会话 {prev['session']}（或里面还没有任务提示），检查工作区后重新派发")

    start = read_json(attempt_dirs(run_dir)[-1] / "start.json")
    roster = load_roster()
    known = {"model": start.get("model") or info.get("model"),
             "thinking": start.get("thinking") or info.get("thinking"),
             "no_context_files": start.get("no_context_files")}
    given = {"model": resolve(roster, a.model)[1]["model"] if a.model else None, "thinking": a.thinking,
             "no_context_files": a.no_context_files}
    flags = {"model": "--model", "thinking": "--thinking", "no_context_files": "--context-files / --no-context-files"}
    missing = []
    for key, flag in flags.items():
        if known[key] is None:
            known[key] = given[key]
        elif given[key] is not None and given[key] != known[key]:
            refuse(f"{flag} 与原来的不一致（原来是 {known[key]}）；续接只用原来的参数")
        if known[key] is None:
            missing.append(flag)
    timeout = a.timeout or start.get("timeout")  # 超时可以改：续接常常就是要多给点时间
    if not timeout:
        missing.append("--timeout")
    if missing:
        refuse(f"旧记录里缺这些参数，请按原来派发时的值手动给：{'、'.join(missing)}")
    alias, entry = resolve(roster, known["model"])
    return {"meta": meta, "prev": prev, "alias": alias, "entry": entry, "thinking": known["thinking"],
            "no_context_files": known["no_context_files"], "timeout": timeout,
            "max_resumes": start.get("max_resumes", 2), "resume_backoff": start.get("resume_backoff", "60,180")}


def cmd_resume(a: argparse.Namespace) -> int:
    run_dir = Path(a.run_dir).resolve()
    if not run_dir.is_dir():
        sys.exit(f"auto-pi resume: 运行目录不存在：{run_dir}")
    if a.detach:
        lock_fd = lock_run(run_dir)
        if lock_fd is None:
            sys.exit(f"auto-pi resume: {run_dir} 正被另一个 auto-pi 进程使用")
        plan_resume(a, run_dir)
        # 旧结果必须在返回前挪走：否则调用方紧接着的 wait 会把它当成这次续接的结果。
        archive_result(run_dir)
        return spawn_detached(run_dir, [x for x in sys.argv[1:] if x != "--detach"], lock_fd)
    if LOCK_FD_ENV not in os.environ:
        lock_fd = lock_run(run_dir)
        if lock_fd is None:
            sys.exit(f"auto-pi resume: {run_dir} 正被另一个 auto-pi 进程使用")
        plan = plan_resume(a, run_dir)
        os.environ[LOCK_FD_ENV] = str(lock_fd)
        own_run(run_dir)
    else:
        own_run(run_dir)
        plan = plan_resume(a, run_dir)
    archive_result(run_dir)
    meta, prev = plan["meta"], plan["prev"]
    args = argparse.Namespace(
        mode=meta["mode"], cwd=meta["cwd"], name=meta["name"], thinking=plan["thinking"], timeout=plan["timeout"],
        session="", no_context_files=plan["no_context_files"], max_resumes=plan["max_resumes"],
        resume_backoff=plan["resume_backoff"])
    log(run_dir, f"resume: run_dir={run_dir} session={prev['session']} model={plan['entry']['model']}")
    prompt = RESUME_PROMPT.format(check=RESUME_CHECK[meta["mode"]])
    n = attempt_no(attempt_dirs(run_dir)[-1]) + 1
    new = attempt_with_resumes(plan["alias"], plan["entry"], args, prompt, run_dir, n,
                               session=prev["session"], thinking=plan["thinking"])
    return finish(run_dir, meta, prev["attempts"] + new)


def archive_result(run_dir: Path) -> None:
    """把续接前的结果改名留档，不覆盖。"""
    res_f = run_dir / "result.json"
    if res_f.exists():
        k = len(list(run_dir.glob("result-before-resume-*.json"))) + 1
        os.replace(res_f, run_dir / f"result-before-resume-{k}.json")


def clip_final(text: str, path: Path) -> str:
    if len(text) <= FINAL_PRINT_LIMIT:
        return text
    half = FINAL_PRINT_LIMIT // 2
    return (f"{text[:half]}\n\n[... 回复共 {len(text)} 字符，此处省略中间 {len(text) - 2 * half} 字符；"
            f"全文：{path} ...]\n\n{text[-half:]}")


def print_summary(run_dir: Path) -> None:
    rf = run_dir / "result.json"
    if not rf.exists():
        progress = run_dir / "progress.log"
        print(f"auto-pi: {run_dir} 还没有 result.json；看状态：auto-pi.py status {run_dir}"
              + (f"；看进度：tail -n 20 {progress}" if progress.exists() else ""))
        return
    r = json.loads(rf.read_text(encoding="utf-8"))
    print("=" * 60)
    status = result_status(r)
    print(f"status: {status}  used: {r['used']} ({r['model']})  session: {r['session']}")
    print(f"run_dir: {run_dir}")
    for at in r["attempts"]:
        print(f"  - {at['alias']}: ok={at['ok']} rc={at['rc']} {at['seconds']}s tools_ok={at['tools_ok']} "
              f"tools_err={at['tools_err']} usage={at['usage']} cost=${at['cost_usd']}"
              + (f" error={at['error']}" if at['error'] else "") + (" TIMEOUT" if at['timeout'] else "")
              + (f" DEGENERATE({at['degenerate']})" if at.get('degenerate') else "")
              + (" 输出被截断" if at.get("last_stop") == "length" else ""))
    if status == "interrupted":
        print("被外部中断、没做完。先看 diff 和残留进程，确认没人接手后续接："
              f"auto-pi.py resume --detach {run_dir}")
    last = attempt_dirs(run_dir)[-1] / "final.md"
    print("-" * 60)
    text = last.read_text(encoding="utf-8") if last.exists() else ""
    print(clip_final(text, last) if text else "(no final message)")


def cmd_summary(a: argparse.Namespace) -> int:
    print_summary(Path(a.run_dir).resolve())
    return 0


def main() -> int:
    p = argparse.ArgumentParser(prog="auto-pi")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("models").set_defaults(fn=cmd_models)
    pk = sub.add_parser("pick")
    pk.add_argument("cls")
    pk.add_argument("--avoid", default="")
    pk.set_defaults(fn=cmd_pick)
    r = sub.add_parser("run")
    r.add_argument("--class", dest="cls", required=True)
    r.add_argument("--mode", choices=sorted(TOOLS), required=True)
    r.add_argument("--cwd", required=True)
    r.add_argument("--prompt-file", required=True)
    r.add_argument("--run-dir")
    r.add_argument("--name")
    r.add_argument("--model", help="别名或 provider/id；指定后它排第一，失败仍按类型兜底（除非 --no-fallback）")
    r.add_argument("--avoid", default="", help="排除的别名或模型，逗号分隔（例如审查时排除实现者）")
    r.add_argument("--no-fallback", action="store_true")
    r.add_argument("--max-attempts", type=int, default=3)
    r.add_argument("--thinking", default="medium", choices=["off", "minimal", "low", "medium", "high", "xhigh", "max"],
                   help="默认 medium（评测用的档位）；简单调研用 low，hard 可用 high")
    r.add_argument("--timeout", type=int, default=1800, help="单次尝试超时秒数")
    r.add_argument("--session", help="续接已有 pi 会话（只用指定模型，不兜底）")
    r.add_argument("--max-resumes", type=int, default=2,
                   help="写任务改过工作区后遇到 API 临时故障（429 / 5xx），自动续接同一会话的次数")
    r.add_argument("--resume-backoff", default="60,180", help="每次续接前等待的秒数，逗号分隔，用完沿用最后一个")
    r.add_argument("--no-context-files", action="store_true")
    r.add_argument("--detach", action="store_true",
                   help="脱离调用方进程树在后台跑，立刻打印 run_dir；之后用 status / wait 看结果")
    r.set_defaults(fn=cmd_run)
    stt = sub.add_parser("status")
    stt.add_argument("run_dirs", nargs="*")
    stt.set_defaults(fn=cmd_status)
    w = sub.add_parser("wait")
    w.add_argument("run_dirs", nargs="+")
    w.add_argument("--poll", type=float, default=10.0)
    w.add_argument("--timeout", type=float, default=0, help="最多等多少秒；0 = 一直等")
    w.set_defaults(fn=cmd_wait)
    rs = sub.add_parser("resume", help="续接 interrupted 的运行（原模型、原会话、原目录）")
    rs.add_argument("run_dir")
    rs.add_argument("--detach", action="store_true")
    rs.add_argument("--timeout", type=int, help="单次尝试超时秒数；默认沿用原来的，可以改")
    rs.add_argument("--model", help="只在旧记录里查不到时才需要；不能换成别的模型")
    rs.add_argument("--thinking", choices=THINKING_LEVELS, help="只在旧记录里查不到时才需要")
    ctx = rs.add_mutually_exclusive_group()
    ctx.add_argument("--no-context-files", dest="no_context_files", action="store_true", default=None,
                     help="旧记录没存这一项，按原来派发时的情况二选一")
    ctx.add_argument("--context-files", dest="no_context_files", action="store_false", default=None)
    rs.set_defaults(fn=cmd_resume)
    s = sub.add_parser("summary")
    s.add_argument("run_dir")
    s.set_defaults(fn=cmd_summary)
    a = p.parse_args()
    return a.fn(a)


if __name__ == "__main__":
    raise SystemExit(main())
