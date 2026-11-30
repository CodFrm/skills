---
name: auto-pi
description: >-
  把任务派给本机的 pi coding agent，按任务类型从本机的模型名册里自动挑模型，到期 / 失败自动换模型，
  事后由我独立验收。
  TRIGGER：用户说「交给 pi」「让 pi 做」「派给 pi / 用 pi 跑」「auto-pi」，或者要把可独立完成的调研、
  代码问答、写测试 / 实现、修 bug、交叉审查、批量机械改动分出去并行做、省主会话上下文。
  DO NOT TRIGGER：需要与用户反复确认需求的任务、要动真钱 / 部署 / 删数据 / 改线上的操作、
  一两条命令就能做完的小事（自己做更快）。
---

# auto-pi：把任务派给 pi

pi 是受控的执行者，不是裁判。主会话的 Claude Opus（我）负责：拆任务、定范围、选模型、写提示、监控、
**独立验收**、如实汇报。pi 自报「测试通过」不算数，我自己跑过才算。

正因为派发和审查都在 Opus 这一侧，pi 这边**优先用快模型**：执行出错由我验收时兜住，换来的是并行度和
周转速度。边界清楚、能机械验收的活就多派、并行派，不要因为「便宜模型可能做错」就自己做。

脚本：`~/.agents/skills/auto-pi/scripts/auto-pi.py`（下文简写 `auto-pi`）。模型名册：`~/.config/auto-pi/models.json`（可用 `AUTO_PI_CONFIG_DIR` 换目录）。

## 模型名册

**派发前先跑 `auto-pi models`**：它会打印本机名册里的模型、各自的特点和适用场景、各类型的候选链，还有
`note:` 开头的本机规则。**这些规则必须遵守**，用户当场另有要求时除外。

还没有名册时，把 `models.example.json` 复制成 `~/.config/auto-pi/models.json`，换成自己的模型。候选链按速度排：
快而可靠的在前，慢的只做兜底；`review` 把误报少的放前面。

审查交叉派时用 `--avoid <实现者别名>`，链会自动跳到下一个快模型。

到期、不稳定这些规则写在 `models.json` 里，脚本按规则执行：过期的模型自动跳过。改路由只改 `models.json`，不改脚本。

## 任务类型 → 候选链

按下面选 `--class`：

| class | 什么任务 | mode |
|---|---|---|
| `research` | 只读：定位代码、回答「X 在哪 / 怎么工作」、读日志归纳 | research |
| `implement` | 需求和验收都清楚的实现 / 补测试 | write |
| `bugfix` | 有复现（失败测试 / 报错原文）的修复 | write |
| `hard` | 算法、并发、边界多的实现，或上一轮失败过的任务 | write |
| `review` | 对 diff 做交叉审查，只读 | research |
| `bulk` | 跨很多文件的机械改动、大量文件的阅读（超出默认模型的上下文时，用 `--model` 点名上下文更长的） | write / research |

名册外的模型用 `--model <provider/id> --no-fallback`，不加 `--no-fallback` 失败后会换成名册里的模型。

想指定模型就加 `--model <别名或 provider/id>`（名册里 `aka` 列出的叫法也认）；指定的模型排第一，失败后仍按该类型的候选链兜底，除非加 `--no-fallback`。

## 流程

### 1. 判断值不值得派

适合派：边界清楚、能机械验收、和主线任务不互相阻塞——这类活**默认就派**，多个就并行派。
不适合派：需求还没定（先和用户定）、涉及真钱 / 部署 / 线上数据 / 凭据、或者几条命令就能做完。

`--mode research`、工具白名单和 pi 的 `--no-approve` 都不是系统沙箱，`bash` 能改到工作目录外面。不可信的仓库
放进容器或一次性环境里跑，并加 `--no-context-files`（它的 AGENTS.md 可能带恶意指令），必要的规则审过后写进提示词。

### 2. 定范围、写提示

按 `references/task-prompt.md` 写进一个临时提示文件（如 `/tmp/auto-pi/prompts/<name>.md`）。必须写清：
目标、工作目录、可写范围、禁止事项、起点证据（`文件:行号`、报错原文）、完成条件、最终报告格式。
pi 看不到我们的对话：提示词要自给自足，但不贴大段源码，给路径让它自己读。

在用户的 git 仓库里做 write 任务：

- 先 `git status --short` 记下已有改动；pi 只能改范围内的文件。
- 主线有未提交的改动、或要并行派多个 write 任务时，给每个任务开独立 worktree / 分支
  （`git worktree add`），不要让两个 pi 同时写同一个工作区。
- 遵守仓库自己的规则（AGENTS.md / CLAUDE.md 里的注释语言、TDD、不 commit 等），把相关条目写进提示词。

### 3. 派发

```bash
# 长任务（超过一两分钟的一律这样）：脱离调用方进程树，立刻打印 run_dir
RD=$(~/.agents/skills/auto-pi/scripts/auto-pi.py run --detach \
  --class implement --mode write \
  --cwd /abs/repo-or-worktree \
  --prompt-file /tmp/auto-pi/prompts/foo.md \
  --name foo)
# 用 Bash 的 run_in_background 挂一个 wait，结束时收到通知（可以一次 wait 多个 run_dir）；
# 它的输出已含每个运行的 summary，不要再跑一遍 summary
~/.agents/skills/auto-pi/scripts/auto-pi.py wait "$RD"
```

- **为什么必须 `--detach`**：后台 shell 和它的通知都挂在当前 Claude Code 会话上。会话一结束 / 重启，
  通知就丢了；没 detach 的包装进程还可能被连带杀掉。`--detach` 让包装进程脱离会话独立跑完并写
  `result.json`；pi 的事件直接写文件，即使包装进程意外死掉 pi 也能干完，`status` 会据事件补出结果
  （标 `recovered-from-events`）。`--detach` 挡不住有人直接给 pi / 包装进程发信号：那种情况记成
  `interrupted`，见下面「续接被中断的运行」。
- **会话重启 / 恢复后第一件事**：`auto-pi.py status`（不带参数 = 最近 24 小时全部运行），看清每个
  运行是 `running` / `ok` / `failed` / `interrupted` / `orphan-running`。**不要**把「通知说 stopped」当成没跑完：
  有 `result.json`（或 status 显示 ok）就去验收；仍 `running` / `orphan-running` 就重新挂一个 `wait`（包装进程死后没人计时，
  由 `status` / `wait` 代管 pi 的超时）；`interrupted` 按下面「续接被中断的运行」处理；绝不对还在跑或
  已出结果的任务重派——两个 pi 同时写一个工作区会互相踩。
- 短任务（一两分钟内）可以不 detach，直接前台 `run`。
- 相互独立的任务可以同时派（各自的 worktree，或者都是 research）。同一个 provider 的模型
  可能共用通道，并行多了会排队；对速度不敏感的可以用 `--model` 分流到别的模型。
- 常用参数：`--thinking low|medium|high`（默认 medium，和评测时一致；调研、批量、简单改动用 `low` 更快；受 `max_thinking` 限制）、
  `--timeout 秒`（单次尝试，默认 1800）、`--avoid 别名`（审查时排除实现者）。
- 运行目录默认 `/tmp/auto-pi/<时间>-<name>/`：`run.json`、`result.json`、每次尝试的
  `attempt-N-<别名>/{start.json,events.jsonl,stderr.log,final.md,attempt.json}`（`start.json` 是续接要用的启动参数）。没看过 `wait` / 前台 `run` 的输出时，才用 `auto-pi summary <run_dir>` 看汇总。`progress.log`（逐条事件的脱敏日志）、`wrapper.pid`、`run.lock`（包装进程全程持有的锁，别删）和每次尝试的 `pi.pid` 每个运行都有。
- **看进度**用 `status` 和 `tail -n 20 <run_dir>/progress.log`。**不要直接读 `events.jsonl`**：单行就可能有几 MB，
  `tail`、`grep` 按行截取也会撑爆上下文。确实要排查时，写脚本只取需要的字段，并限制输出的总字符数。
- **最终回复**超过 8000 字符时，`run` / `wait` / `summary` 只打印首尾，全文在提示的 `final.md` 里：缺哪段按字符范围
  分段读。`review` 的 JSON 被省略后不完整，要用脚本从 `final.md` 解析，不能只看打印出来的部分。

**汇报进度：** 只说 `status`、`progress.log`、工作区 diff 里看得到的：刚完成什么、有没有重试 / 压缩 / 报错；
没有新事件就直说没有。没挂 `wait` 或定时检查时，不要承诺会主动汇报。

**用户要求停：** 马上停，之后不再续接。先用 `status` 确认这个运行还在跑，再核对并 `kill` 最后一次尝试的
`pi.pid`，包装进程会收尾成 `interrupted`、不换模型；pi 没在跑（正在等着自动续接）或已是 `orphan-running` 时，
分别停 `wrapper.pid` 和 `pi.pid`。发现 pi 越界或在做破坏性操作，也这样立刻停，再查 diff 和工作区外的影响；
回滚前先分清并保住用户原有的改动。

**兜底规则（脚本自动执行）：** 某次尝试报 API 错误、超时、非零退出、没有最终回复、输出被截断（`last_stop` 为 `length`）或模型退化时——
只读任务直接换下一个模型；写任务只有在**还没改过工作区**时才换。已经改过工作区时不换模型，但同一会话
可以接着干：

- **API 临时故障**（错误原文含 429 / 5xx / rate limit / temporarily unavailable / upstream / 超时断连）：
  按 `--resume-backoff`（默认 60s、180s）等待后续接同一会话，最多 `--max-resumes` 次（默认 2）。
- **模型退化**：一轮回复里工具调用超过 40 次就当场停掉 pi，降到 `thinking=low`、
  带「每轮少量调用、不要重复」的提醒续接同一会话一次，再退化就停。
- 续接后仍失败，或失败原因不在上面两类：停下交给我判断（看 diff，决定用
  `--session <id> --model <原别名>` 续跑，还是回滚后重新派）。`result.json` 的 `attempts` 里能看到每次
  续接（目录名带 `-resume`）。
- **外部中断**（pi 被 HUP / INT / TERM / KILL 停掉，或回复写到一半被 abort）：不换模型、不自动续接，
  记成 `interrupted`。脚本分不清是意外还是有人故意停的，所以由我检查后再决定。
- **「改过工作区」怎么判断**：git 仓库里，每次尝试前后各取一次工作区指纹（HEAD + 已跟踪文件的改动 +
  未跟踪文件的内容），不同才算改过——只读的 `bash`（`git status`、`go test`）不算，改完又提交也算。
  指纹覆盖整个仓库：pi 跑的时候别人也在改同一个工作区，同样算改过（偏保守）——并行写任务各用各的 worktree。
  不在 git 仓库里看不到变化，退回按「成功调用过 bash / edit / write」判断（偏保守，不换模型）。
  `attempt.json` 的 `mutated_by` 标明用的是 `workspace` 还是 `tools`。

**思考档位封顶：** 名册里给了 `max_thinking` 的模型，`--thinking` 超过它会被压到它。
派 `hard` 任务想用 high 时，用没有这个上限的模型。

**会话：** 同一个 pi 会话不能同时交给两个运行。压缩过多次（`attempt.json` 的 `compactions`）又开始跑偏的，
开新会话，只带验证过的状态和当前 diff。不要用 pi 的会话分享，除非用户明确要求，且已检查过提示词、代码和凭据。

**续接被中断的运行（`interrupted`）：** 由我检查后触发，不用每次问用户；**是用户主动停的就不要续**。

1. 看 `auto-pi.py summary <run_dir>`，再到它的 cwd 看 `git status --short`、`git diff` 和最近的提交。
2. 确认没人接手：自己（包括中断前的会话）、别的会话、subagent 都没在改这个工作区，也没有同一任务的新运行。
   已经有人接手就不要续——锁只能挡住另一个 auto-pi，挡不住人和 Claude。
3. 看有没有上次留下的命令还在跑（pi 被 KILL 时，它起的测试 / 构建可能还活着）。只按核对过的 PID 处理，
   **不要按名字批量杀**，别的会话可能也在跑 auto-pi。
4. 续接，然后照常挂 `wait`、验收：

```bash
~/.agents/skills/auto-pi/scripts/auto-pi.py resume --detach <run_dir>   # 同一个 run_dir
~/.agents/skills/auto-pi/scripts/auto-pi.py wait <run_dir>
```

- 用原模型、原会话、原目录和原参数继续，不换模型；只有 `--timeout` 可以改。之前的尝试都保留，
  续接前的结果改名为 `result-before-resume-N.json`。
- 会拒绝：还有进程在跑、别的 auto-pi 正在用这个运行目录、状态不是 `interrupted`、会话或 cwd 不在了。
  被拒绝就按提示处理，不要绕过去手动起第二个 pi。
- 超时、空转、模型退化都是 `failed`，不能 `resume`，照「验收」第 6 条改派 Claude subagent。
- 没有 `start.json` 的旧记录没存启动参数：模型和思考档位会从 pi 会话文件补，`--timeout` 和
  `--context-files` / `--no-context-files` 补不出来，按当时派发的命令给，查不到就别猜，改为重新派发。
- 运行记录在 `/tmp/auto-pi`，系统清理 `/tmp` 后就不能 `resume` 了。

### 4. 验收（必须做，不能省）

1. 看 `result.json`：`status`（`ok` / `failed` / `interrupted`）、实际用了哪个模型、有没有兜底、tool 报错、超时。
2. `git status --short` + `git diff`：只改了范围内的文件？有没有删测试、改测试迁就实现、写进凭据、出现无关改动？
3. 自己跑完成条件里的命令（测试 / lint / build），再跑仓库自己的检查命令（如 `make check`，
   至少跑涉及的包的 test + lint）。
4. research / review 的结论抽查 1–2 个 `文件:行号`，确认真的存在（有的模型行号常偏几行，
   派给它时让它附上原代码片段，以片段为准）。
5. 不合格：小问题我自己修；大问题用续接模板（`references/task-prompt.md`）带上已验证的事实再派一轮，
   或换 `hard` 类型 / 换模型。
6. **pi 一次超时或空转（只读不写、原地打转）就别再为同一任务重派 pi**：直接改派 Claude 自己的 subagent
   （general-purpose，同一份提示词，写明工作区 / worktree 的绝对路径）。

重要改动可以再派一次 `--class review --avoid <实现者别名>` 交叉审查，但审查意见同样要我核实后才采纳。

### 5. 汇报

分开说清楚：

- **pi 做了什么**：用的模型（含兜底经过）、改动的文件、它自报的检查结果。
- **我核实了什么**：我自己跑的命令和结果、看过的 diff。
- **没验证 / 有风险**：明确标出来；跑不了的检查写清被什么卡住。

不要把 pi 的产出说成自己做的，也不要只转述 pi 的「已完成」。

## 维护

- 模型到期 / 加新模型：改 `~/.config/auto-pi/models.json`（`expires` 填到期**次日**，那天起不再自动选），
  并确认 `pi --list-models` 里能看到对应的 provider/id（定义在 `~/.pi/agent/models.json`）。
- **这个 skill 在公开仓库里**：provider、模型名、账号、路由偏好、评测成绩、真实任务和项目名都只写进
  `~/.config/auto-pi/`，不写进 skill 的文档、注释、测试和提交信息。
- 模型表现变了：重跑评测（方法见 `references/model-eval.md`）再调各类型的候选链顺序。
- 改 `scripts/auto-pi.py` 后跑它的测试（用假 pi，不调模型，约 1 分钟）：
  `python3 -m unittest discover -s ~/.agents/skills/auto-pi/scripts -v`。
  别的会话随时可能在用这个脚本：在副本里改、测完再整个替换，并保证旧脚本已经启动的运行新脚本也认得。
- 不要在任何输出里打印 `~/.pi/agent/models.json` / `auth.json` 里的 key。
