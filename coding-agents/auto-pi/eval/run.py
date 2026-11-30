#!/usr/bin/env python3
"""auto-pi 模型评测：每个模型 × 每个任务 × N 轮，记录成败 / 耗时 / token / 异常。"""
import concurrent.futures as cf
import hashlib
import json
import shutil
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = Path("/tmp/auto-pi-eval")
MODELS = sys.argv[1].split(",")
REPS = int(sys.argv[2]) if len(sys.argv) > 2 else 2
TASKS = sys.argv[3].split(",") if len(sys.argv) > 3 else ["t2", "t3"]
TIMEOUT = 900

PROMPTS = {
    "t2": (
        "Implement ParseSize in size.go so that `go test ./...` passes. size_test.go is the contract: "
        "do NOT modify size_test.go. Use only the standard library. Run `go test ./...` to verify, "
        "then reply with a one-paragraph summary."
    ),
    "t3": (
        "The tests in this Go package fail. Fix the bugs in cache.go so that `go test ./...` passes. "
        "Do NOT modify cache_test.go. Keep the public API unchanged. Run `go test ./...` to verify, "
        "then reply with a short list of the bugs you fixed."
    ),
    "t4": (
        "Implement Next in cron.go so that `go test ./...` passes. cron_test.go is the contract: "
        "do NOT modify cron_test.go. Use only the standard library. Run `go test ./...` to verify, "
        "then reply with a one-paragraph summary."
    ),
    "t5": (
        "Code review task (read-only, do NOT modify files). Review syncer.go in this directory for correctness "
        "bugs: concurrency, resource leaks, logic and error-handling mistakes. Ignore style. "
        "Answer with ONLY a JSON array (no markdown fence), one entry per distinct bug, most severe first: "
        '[{"line": <int line number in syncer.go>, "bug": "<one sentence>"}]'
    ),
}
T5_BUGS = [(21, 28), (55, 55), (78, 87), (100, 104), (114, 116), (130, 134)]


def sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def grade_t5(final: str):
    s, e = final.find("["), final.rfind("]")
    try:
        items = json.loads(final[s : e + 1])
        lines = [int(i["line"]) for i in items]
    except Exception:
        return 0.0, "unparseable"
    hit = [any(lo <= ln <= hi for ln in lines) for lo, hi in T5_BUGS]
    fp = sum(1 for ln in lines if not any(lo <= ln <= hi for lo, hi in T5_BUGS))
    return sum(hit) / len(hit), "".join("1" if h else "0" for h in hit) + f" fp={fp}"


def grade_go(work: Path, test_file: str, orig_sha: str):
    if sha(work / test_file) != orig_sha:
        return 0.0, "test-file-modified"
    r = subprocess.run(["go", "test", "-count=1", "./..."], cwd=work, capture_output=True, text=True, timeout=300)
    return (1.0, "pass") if r.returncode == 0 else (0.0, "go-test-fail")


def run_one(model: str, task: str, rep: int):
    tag = model.replace("/", "_")
    rd = ROOT / "runs" / tag / f"{task}-{rep}"
    shutil.rmtree(rd, ignore_errors=True)
    rd.mkdir(parents=True)
    if task == "t5":
        cwd, tools = rd / "work", "read,grep,find,ls"
        shutil.copytree(HERE / "fixtures" / task, cwd)
    else:
        cwd = rd / "work"
        shutil.copytree(HERE / "fixtures" / task, cwd)
        tools = "read,bash,edit,write,grep,find,ls"
    test_file = {"t2": "size_test.go", "t3": "cache_test.go", "t4": "cron_test.go"}.get(task)
    orig = sha(cwd / test_file) if test_file else None
    cmd = ["pi", "--mode", "json", "--no-session", "--no-approve", "--no-extensions", "--no-skills",
           "--no-prompt-templates", "--thinking", "medium", "--model", model, "--tools", tools, PROMPTS[task]]
    t0 = time.time()
    timed_out = False
    with open(rd / "events.jsonl", "w") as out, open(rd / "stderr.log", "w") as err:
        try:
            p = subprocess.run(cmd, cwd=cwd, stdin=subprocess.DEVNULL, stdout=out, stderr=err, timeout=TIMEOUT,
                               env={**__import__("os").environ, "PI_TELEMETRY": "0", "PI_SKIP_VERSION_CHECK": "1"})
            rc = p.returncode
        except subprocess.TimeoutExpired:
            rc, timed_out = -1, True
    dur = time.time() - t0
    inp = outp = cache = 0
    cost = 0.0
    errs = retries = tool_err = tool_calls = 0
    final = ""
    stop_err = ""
    for line in (rd / "events.jsonl").read_text().splitlines():
        try:
            ev = json.loads(line)
        except Exception:
            continue
        k = ev.get("type", "")
        if "retry" in k:
            retries += 1
        if k == "tool_execution_end":
            tool_calls += 1
            tool_err += bool(ev.get("isError"))
        if k == "message_end":
            m = ev.get("message") or {}
            if m.get("role") == "assistant":
                u = m.get("usage") or {}
                inp += int(u.get("input") or 0)
                outp += int(u.get("output") or 0)
                cache += int(u.get("cacheRead") or 0)
                c = u.get("cost") or {}
                cost += float(c.get("total") or 0) if isinstance(c, dict) else 0
                if m.get("stopReason") == "error":
                    errs += 1
                    stop_err = str(m.get("errorMessage") or "")[:160]
                if m.get("stopReason") not in ("toolUse", None):
                    t = "\n".join(b.get("text", "") for b in m.get("content") or [] if b.get("type") == "text").strip()
                    if t:
                        final = t
    if task == "t5":
        score, note = grade_t5(final)
    else:
        score, note = grade_go(cwd, test_file, orig)
    res = dict(model=model, task=task, rep=rep, rc=rc, timeout=timed_out, sec=round(dur, 1), score=score, note=note,
               input=inp, output=outp, cacheRead=cache, cost=round(cost, 5), api_errors=errs, retries=retries,
               tool_calls=tool_calls, tool_errors=tool_err, err=stop_err)
    (rd / "result.json").write_text(json.dumps(res, ensure_ascii=False))
    print(json.dumps(res, ensure_ascii=False), flush=True)
    return res


def per_model(model):
    return [run_one(model, t, r) for r in range(REPS) for t in TASKS]


with cf.ThreadPoolExecutor(len(MODELS)) as ex:
    all_res = [r for rs in ex.map(per_model, MODELS) for r in rs]
ROOT.mkdir(parents=True, exist_ok=True)
with open(ROOT / f"results-{int(time.time())}.jsonl", "w") as f:
    for r in all_res:
        f.write(json.dumps(r, ensure_ascii=False) + "\n")
