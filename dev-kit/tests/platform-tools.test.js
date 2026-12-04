'use strict'

const test = require('node:test')
const assert = require('node:assert/strict')
const fs = require('node:fs')
const path = require('node:path')

const ROOT = path.join(__dirname, '..', '..')
const USING_DEV_KIT = path.join(__dirname, '..', 'skills', 'using-dev-kit')

function read(relativePath) {
  return fs.readFileSync(path.join(USING_DEV_KIT, relativePath), 'utf8')
}

function readRoot(relativePath) {
  return fs.readFileSync(path.join(ROOT, relativePath), 'utf8')
}

function section(markdown, heading) {
  const marker = `## ${heading}`
  const start = markdown.indexOf(marker)
  assert.notEqual(start, -1, `missing ${marker}`)
  const bodyStart = start + marker.length
  const next = markdown.indexOf('\n## ', bodyStart)
  return markdown.slice(bodyStart, next === -1 ? undefined : next)
}

function assertPiSingleTaskMapping(mapping) {
  const dispatch = section(mapping, 'Optional dev-kit subagent')
  assert.match(dispatch, /Under `mode: subagent`, dispatch and wait through the exact tool name `subagent` rather than shell-launching Pi/)
  assert.match(dispatch, /Each `subagent` call starts one fresh child for one task\./)
  assert.match(dispatch, /only fields are required `task` and `profile`, plus optional `model`, `thinking`, `cwd`, and `resume`/)
  assert.match(dispatch, /`tasks`, `chain`, `tools`, and every other unknown field fail before launch without compatibility conversion/)
  assert.match(dispatch, /main session owns scheduling/)
  assert.match(dispatch, /safe implementation batch/)
  assert.doesNotMatch(dispatch, /parallel-is-proved-not-assumed|exact current HEAD|approves parallel dispatch|parallel_evidence/)
  assert.match(dispatch, /keeps no scheduler or queue/)
  assert.match(dispatch, /never writes `\.dev-kit\/plans\/\*\.yaml`/)

  const profiles = section(mapping, 'Profiles and tool resolution')
  assert.match(profiles, /`read-only` uses the fixed `read,bash,grep,find,ls` set/)
  assert.match(profiles, /prompt forbidding file, repository-state, and external-system changes/)
  assert.match(profiles, /bash is only for read-only inspection/)
  assert.match(profiles, /`write` uses the fixed `read,bash,edit,write,grep,find,ls` set for tasks that need no project-custom tools/)
  assert.match(profiles, /task prompt and project rules own the write boundary/)
  assert.match(profiles, /`general` inherits the parent Pi active tools, deduplicated while preserving first occurrence, and excludes the exact name `subagent`/)
  assert.match(profiles, /If filtering leaves no tools, the child starts with none instead of falling back to the base or registered sets/)
  assert.match(profiles, /does not expand from all registered tools/)
  assert.match(profiles, /unavailable inherited tool fails with Pi diagnostics rather than being silently removed or replaced/)
  assert.match(profiles, /It is not an OS sandbox/)

  const recursion = section(mapping, 'Recursion boundary')
  assert.match(recursion, /resolved child tool set excludes `subagent`/)
  assert.match(recursion, /child-registration marker prevents the extension from registering `subagent` in the child/)
  assert.match(recursion, /child system prompt says it executes one dispatched task/)
  assert.match(recursion, /must obey `using-dev-kit`'s `SUBAGENT-STOP`/)

  const runtime = section(mapping, 'Model, working directory and trust')
  assert.match(runtime, /Resolve `cheap`, `mid`, or `strong` plan tiers to a real `provider\/model` in the main session at dispatch/)
  assert.match(runtime, /package does not infer or persist that mapping/)
  assert.match(runtime, /Omitted or blank `model` and `thinking` inherit the parent values/)
  assert.match(runtime, /Omitted or blank `cwd` uses the parent cwd; a nonblank supplied path is resolved from it and must be a directory/)
  assert.match(runtime, /trusted in-tree cwd uses one-time approval; an untrusted or out-of-tree cwd uses one-time rejection/)
  assert.match(runtime, /independent Pi JSON\/print process/)
  assert.match(runtime, /session is persisted under a generated `subagent-<id>` session id/)
  assert.match(runtime, /can be continued with `resume` instead of being dispatched again from scratch/)
  assert.match(runtime, /JSONL progress continues to stream into the current call/)
  assert.match(runtime, /failure evidence retain the task, progress, final output, usage, model, exit code, stop reason, error, stderr, signal, abort details, and the session id and file path of the run/)
  assert.match(runtime, /an upstream error returned as if it were an answer.*is reported as a failure rather than passed on as the result/)
  assert.match(runtime, /A parent abort requests termination of only this call's child, then force-kills it after the timeout; it does not cancel or retry siblings/)
  assert.match(runtime, /main session owns mechanical evidence checks, plan state, and review boundaries/)
  assert.match(runtime, /child result is a report, not permission to change the plan/)
}

test('using-dev-kit routes platform-specific tool names to one owned reference each', () => {
  const skill = read('SKILL.md')
  for (const platform of ['codex', 'claude', 'pi']) {
    assert.match(skill, new RegExp(`references/${platform}-tools\\.md`))
  }
})

test('Codex mapping uses the collaboration tools exposed by the current harness', () => {
  const mapping = read('references/codex-tools.md')
  for (const tool of ['spawn_agent', 'wait_agent', 'send_message', 'followup_task', 'interrupt_agent', 'list_agents', 'update_plan']) {
    assert.match(mapping, new RegExp(`\\b${tool}\\b`))
  }
  assert.doesNotMatch(mapping, /\bclose_agent\b/)
  assert.match(mapping, /safe implementation batch before waiting/)
  assert.match(mapping, /wrap-up axes/)
  assert.doesNotMatch(mapping, /gate-approved parallel batch|concurrency gate|parallel-is-proved-not-assumed/)
})

test('Claude mapping keeps native subagents and task tracking distinct', () => {
  const mapping = read('references/claude-tools.md')
  assert.match(mapping, /`Task`/)
  assert.match(mapping, /`TodoWrite`/)
  assert.match(mapping, /safe implementation batch in the background before waiting/)
  assert.match(mapping, /wrap-up axes/)
  assert.doesNotMatch(mapping, /gate-approved parallel batch|concurrency gate|parallel-is-proved-not-assumed/)
})

test('Pi mapping translates the logical namespace and stays within the base tool set', () => {
  const mapping = read('references/pi-tools.md')
  assert.match(mapping, /`dev-kit:<name>`/)
  assert.match(mapping, /`<name>`/)
  assert.match(mapping, /`\/skill:<name>`/)
  assert.match(mapping, /Not available in the base tool set; use the optional mapping below only when loaded/)
  assert.match(mapping, /read,bash,edit,write,grep,find,ls/)
  assert.match(mapping, /Do not recursively launch another `pi` process/)
  assert.doesNotMatch(mapping, /verified against `@earendil-works\/pi-coding-agent` 0\.\d+/)
  assert.doesNotMatch(mapping, /`spawn_agent`|`Task` tool/)
})

test('Pi mapping asserts the single-task runtime contract rather than keyword coverage', () => {
  assertPiSingleTaskMapping(read('references/pi-tools.md'))
})

test('Pi mapping contract rejects legacy batch guidance even when current keywords are present', () => {
  const staleMapping = `
## Optional dev-kit subagent
Under \`mode: subagent\`, dispatch and wait through the exact tool name \`subagent\` rather than shell-launching Pi.
One task can be sent directly, or \`tasks\` can send a batch and \`chain\` can pass prior output. The main session owns serial work and may make multiple \`subagent\` calls. Invalid \`tasks\`, \`chain\`, and \`tools\` values reject. Fields include \`task\`, \`profile\`, \`model\`, \`thinking\`, and \`cwd\`.
## Profiles and tool resolution
Profiles are read-only, write, and general. Active tools are deduplicated. It is not an OS sandbox.
## Recursion boundary
Three layers prevent recursion.
## Model, working directory and trust
Model, cwd, trust, output, failure, and abort behavior are retained.
`
  assert.throws(() => assertPiSingleTaskMapping(staleMapping), /one fresh child/)
})

test('executing-plans closes both incomplete-return causes with one shared send-back', () => {
  const skill = readRoot('dev-kit/skills/executing-plans/SKILL.md')

  const loop = section(skill, 'The loop')
  assert.match(loop, /declares a goal part incomplete, or leaves one without that record/)
  assert.match(loop, /both causes draw on that single send-back/)

  const limits = section(skill, 'When to stop, and when not to')
  assert.match(limits, /\| Incomplete implementer return \| one send-back \| task `blocked` \|/)
  assert.doesNotMatch(limits, /Implementer-declared shortfall/)
})

test('mid-run plan changes are the main session\'s; only spec-changing decisions stop for the user', () => {
  const skill = readRoot('dev-kit/skills/executing-plans/SKILL.md')
  const amend = section(skill, 'Amending the plan')
  assert.match(amend, /without asking: widen `files`; change a not-`done` task's goal, deps, model or interfaces; add, split, merge or remove tasks/)
  assert.match(amend, /widens no security, money or permission boundary/)
  assert.match(amend, /Append one `changes` entry per amendment/)

  const limits = section(skill, 'When to stop, and when not to')
  assert.match(limits, /Stop for a decision that changes the spec:/)
  assert.doesNotMatch(limits, /task-shape/)
  assert.match(limits, /continue without a plan re-approval/)
  assert.match(limits, /\| `blocked` task \| one replacement:[^|]*a replacement is never replaced \| task `blocked` \|/)

  const writing = readRoot('dev-kit/skills/writing-plans/SKILL.md')
  assert.doesNotMatch(writing, /remain frozen until the user approves a recut|decomposes differently than approved/)
  assert.match(section(readRoot('dev-kit/skills/executing-plans/references/task-prompts.md'), 'Implementer'),
    /if the task needs another path, return\s+`missing context` naming each path and why/)
})

test('the loop names who implements in inline mode', () => {
  const loop = section(readRoot('dev-kit/skills/executing-plans/SKILL.md'), 'The loop')
  assert.match(loop, /In `inline` mode the main session is the implementer, against the same prompt and the same structured return\./)
})

test('an uninterrupted run is stated, not left implied by the stop list', () => {
  const limits = section(readRoot('dev-kit/skills/executing-plans/SKILL.md'), 'When to stop, and when not to')
  assert.match(limits, /Nothing else ends the turn: between tasks, batches and wrap-up axes neither mode reports progress and waits for a go-ahead/)
  assert.match(limits, /the only other user turn is \[the verification question and its acceptance\]\(#runtime-verification-the-main-session-drives-it\)/)
})

test('the done gate is absolute except for the resume path it names', () => {
  const loop = section(readRoot('dev-kit/skills/executing-plans/SKILL.md'), 'The loop')
  assert.match(loop, /leaves `doing` only after the main session records[^.]*for each part of the task goal; only a \[resumed\]\(#resume-state\) task leaves without it\./)
})

test('an incomplete return re-dispatches against a prompt scoped to the one gap', () => {
  const loop = section(readRoot('dev-kit/skills/executing-plans/SKILL.md'), 'The loop')
  assert.match(loop, /\(references\/task-prompts\.md#send-back\)/)

  const sendBack = section(readRoot('dev-kit/skills/executing-plans/references/task-prompts.md'), 'Send-back')
  assert.match(sendBack, /Close one gap in task <id> from <plan path>, already committed at <sha>\./)
  assert.match(sendBack, /Nothing else is open — do not revisit, refactor or re-commit the rest\./)
})

test('every formerly open-ended subagent return has one bounded follow-up', () => {
  const skill = readRoot('dev-kit/skills/executing-plans/SKILL.md')
  const limits = section(skill, 'When to stop, and when not to')

  assert.match(limits, /\| Resume commit scout \| one dispatch \| task `todo` \|/)
  assert.match(limits, /\| `missing context` or `stuck` \| one re-dispatch \| task `blocked` \|/)
  assert.match(limits, /\| Wrap-up axis \| one writable pass, and it is final \| review `stopped` \|/)
  assert.match(readRoot('dev-kit/skills/systematic-debugging/SKILL.md'), /an inconclusive return is not re-dispatched/)
})

test('implementation and wrap-up axes self-review, self-fix and return only blockers', () => {
  const taskPrompts = readRoot('dev-kit/skills/executing-plans/references/task-prompts.md')
  const sharedPrompts = readRoot('dev-kit/skills/executing-plans/references/prompts.md')
  const wrapUpPrompts = readRoot('dev-kit/skills/executing-plans/references/wrap-up-prompts.md')

  assert.match(taskPrompts, /fix every issue found\s+within the task/)
  assert.match(taskPrompts, /Do not return non-blocking review advice/)
  assert.match(taskPrompts, /do not delegate non-blocking cleanup to the orchestrator/)
  assert.match(sharedPrompts, /Fix all owned findings and non-blocking cleanup/)
  assert.match(sharedPrompts, /Make\s+no empty commit/)
  assert.match(sharedPrompts, /Initialize the ignored receipt as `running`/)
  for (const slot of ['<workspace>', '<range>', '<pre-head>', '<receipt>', '<full-suite>', '<commit convention>', '<write boundary>']) {
    assert.match(sharedPrompts, new RegExp(slot.replace(/[<>]/g, '\\$&')))
  }
  assert.doesNotMatch(wrapUpPrompts, /Read only|Do not modify the tree\/index\/HEAD/)
})

test('a wrap-up axis reviews its own fixes inside its single pass', () => {
  const skill = readRoot('dev-kit/skills/executing-plans/SKILL.md')
  const sharedPrompts = readRoot('dev-kit/skills/executing-plans/references/prompts.md')
  const wrapUpPrompts = readRoot('dev-kit/skills/executing-plans/references/wrap-up-prompts.md')

  assert.match(sharedPrompts, /each finding and the action taken/)
  assert.match(sharedPrompts, /This is the axis's only pass: review your own fixes here/)
  assert.match(skill, /Each axis gets exactly one writable pass.*reviews its own fixes/s)
  assert.match(skill, /Never dispatch the same axis again to re-check its own fixes/)
  assert.doesNotMatch(skill, /second pass|third pass|<axis>-2/)
  assert.doesNotMatch(wrapUpPrompts, /Same-axis confirmation|Do not change tracked files, the index or HEAD/)
})

test('a full suite is owed at gates, not after every task, and reused only on the main session\'s own green tree', () => {
  const skill = readRoot('dev-kit/skills/executing-plans/SKILL.md')
  const gates = section(skill, 'Full-suite gates')
  assert.match(gates, /\| after a task or batch, only when a return's affected tests are `unbounded` or missing \|/)
  assert.match(gates, /\| every task `done`, before the first wrap-up axis \|/)
  assert.match(gates, /\| both axes complete, before review `passed` \| review and plan `stopped` \|/)
  assert.match(gates, /Reuse plan `suite` instead of running only when `git rev-parse HEAD\^\{tree\}` equals its tree, the working tree is clean/)
  assert.match(gates, /Only the main session's own run sets `suite`/)
  assert.doesNotMatch(skill, /Run the full suite after a single task|rerun that suite/)

  const delivery = section(readRoot('dev-kit/skills/using-git-worktrees/SKILL.md'), 'Delivery and cleanup')
  assert.equal(delivery.match(/\(\.\.\/executing-plans\/SKILL\.md#full-suite-gates\)/g).length, 1)
  assert.doesNotMatch(delivery, /[Rr]un the full suite/)
})

test('affected tests run in the implementer for one task and after routing for a concurrent batch', () => {
  const loop = section(readRoot('dev-kit/skills/executing-plans/SKILL.md'), 'The loop')
  const taskPrompts = readRoot('dev-kit/skills/executing-plans/references/task-prompts.md')
  assert.match(loop, /once every member of a concurrent batch is routed, the main session runs their returned affected-test commands/)
  for (const heading of ['Implementer', 'Send-back']) {
    const prompt = section(taskPrompts, heading)
    assert.match(prompt, /<affected-test policy>/)
    assert.match(prompt, /- affected tests: /)
  }
  assert.doesNotMatch(taskPrompts, /focused tests only/)
})

test('an axis that changed a tracked file still runs the full suite inside its only pass', () => {
  const wrapUp = section(readRoot('dev-kit/skills/executing-plans/SKILL.md'), 'Wrap-up: two independent writable axes')
  const shared = readRoot('dev-kit/skills/executing-plans/references/prompts.md')
  assert.match(wrapUp, /runs the full suite if it changed a tracked file/)
  assert.match(wrapUp, /green full-suite evidence when final HEAD differs from `review\.head`/)
  assert.match(shared, /If you changed a tracked file, run `<full-suite>` after the last change/)
})

test('runtime verification runs only after one question that also covers real dependencies', () => {
  const skill = readRoot('dev-kit/skills/executing-plans/SKILL.md')
  const verification = section(skill, 'Runtime verification: the main session drives it')

  assert.match(skill, /then puts \[the verification question\]\(#runtime-verification-the-main-session-drives-it\) to the user/)
  assert.match(verification, /Once review is `passed`, run nothing until the user answers one message that asks both halves together/)
  assert.match(verification, /whether to run runtime verification on this branch now, or hand straight to delivery/)
  assert.match(verification, /whose real dependency `\.env` does not configure or whose effect is outside the authorization list/)
  assert.match(verification, /\| straight to delivery \| set verification `blocked` and plan `stopped`.*\[hand back\]\(#handing-it-back\)/)
  // The menu itself stays in using-git-worktrees; this question only routes to it.
  assert.doesNotMatch(verification, /open a PR|Merge into|Leave the branch/)
  assert.match(verification, /Never dispatch the run/)
  assert.match(readRoot('dev-kit/skills/executing-plans/references/runtime-verification.md'), /The question that started this run already carried both/)
  assert.match(readRoot('dev-kit/skills/using-git-worktrees/SKILL.md'), /runtime verification has run or the user declined it/)
})

test('blocked tasks stop before wrap-up and runtime findings await a user decision', () => {
  const skill = readRoot('dev-kit/skills/executing-plans/SKILL.md')
  assert.match(skill, /any `blocked` task sets plan `status: stopped`/)
  assert.match(skill, /Enter only when every task is `done`/)
  assert.match(skill, /Otherwise keep `reported`.*ask the user to choose/s)
  assert.match(skill, /Only explicit acceptance sets verification `accepted` and plan `done`/)
})

test('AGENTS.md and executing-plans allow only write-disjoint implementation batches to run concurrently', () => {
  const writing = readRoot('dev-kit/skills/writing-plans/SKILL.md')
  const executing = readRoot('dev-kit/skills/executing-plans/SKILL.md')
  const taskPrompt = readRoot('dev-kit/skills/executing-plans/references/task-prompts.md')

  assert.match(readRoot('AGENTS.md'), /只有 `subagent` 实现任务可在依赖满足且写路径互斥时成批并发/)
  assert.match(writing, /run one scheduling pass before the gate/)
  assert.match(writing, /compare every such pair's `files`/)
  assert.match(executing, /maximal ready batch whose declared `files` are pairwise disjoint/)
  assert.match(executing, /Launch every task in that batch before waiting for any return/)
  assert.match(executing, /concurrent implementers leave their owned changes uncommitted/)
  assert.match(taskPrompt, /leave all\s+changes uncommitted because this task is in a concurrent batch/)
  assert.match(executing, /all other dispatch, including retries and wrap-up axes, is serial/)
})

test('the user chooses the plan mode; nothing derives it from a tool list', () => {
  const writing = readRoot('dev-kit/skills/writing-plans/SKILL.md')
  const executing = readRoot('dev-kit/skills/executing-plans/SKILL.md')

  assert.match(writing, /Ask the user to choose `mode` before exploring/)
  assert.match(writing, /recommendation first with the evidence it rests on/)
  // Concurrency is one of four things `subagent` buys, so a plan with no concurrent batch is
  // still a live choice: the gate may not turn a missing batch into a recommendation of `inline`.
  assert.match(writing, /combined reading exceeds one context/)
  assert.match(writing, /a tier below the orchestrator's model/)
  assert.match(writing, /decide this change from returns rather than from source it wrote itself/)
  assert.match(writing, /under `subagent` each task's tier and the projected batches/)
  assert.match(writing, /projects no concurrent batch, say so with what it still buys here/)
  assert.doesNotMatch(writing, /no concurrent batch, say so and recommend `inline`/)
  assert.match(writing, /switching to `subagent` needs the scheduling pass before freeze/)
  assert.match(executing, /`mode: null` never had the concurrency scheduling pass, so it runs `inline`; never ask mid-run\./)

  const mappings = ['SKILL.md', 'references/claude-tools.md', 'references/codex-tools.md', 'references/pi-tools.md']
  for (const doc of [writing, ...mappings.map(read)]) {
    assert.doesNotMatch(doc, /`mode` is `inline`|makes the plan `mode: inline`|from the tool list/)
  }
})

test('a planning scout proposes the cut while the main session keeps the batching', () => {
  const writing = readRoot('dev-kit/skills/writing-plans/SKILL.md')
  const scout = readRoot('dev-kit/skills/writing-plans/references/planning-scout.md')

  assert.match(writing, /dispatch one read-only \[planning scout\]\(references\/planning-scout\.md\) at `strong`/)
  assert.match(writing, /every cited `file:line` resolves/)
  assert.match(scout, /read-only dispatch: do not write, create or modify any file/)
  assert.match(scout, /do not decide which tasks run concurrently/)
  // The scout may propose ordering, never the concurrency verdict: a wrong "disjoint" is silent.
  assert.match(writing, /The main session runs this pass itself/)
  assert.doesNotMatch(scout, /concurrent batch|pairwise disjoint|write conflict/)
})

test('the resume commit scout is dispatched at the cheapest tier', () => {
  const resume = section(readRoot('dev-kit/skills/executing-plans/SKILL.md'), 'Resume state')
  assert.match(resume, /dispatch one read-only scout at `cheap` that identifies the commit without judging it/)
})

test('Pi public guidance preserves single-call installation and keeps scheduling in the main session', () => {
  const catalog = readRoot('README.md')
  const packageReadme = readRoot('dev-kit/.pi/extensions/subagent/README.md')
  const notice = readRoot('dev-kit/.pi/extensions/subagent/NOTICE.md')

  assert.match(catalog, /可选 Pi 单任务派发集成.*每次调用启动一个独立子进程.*主会话可并发派发写路径互斥的实现任务.*基础 dev-kit 不带派发工具/)
  assert.doesNotMatch(catalog, /single、parallel 与 chain|获准的并行|并行批次/)

  assert.match(packageReadme, /基础 `dev-kit\/package\.json` 不引用本包/)
  assert.match(packageReadme, /pi install \/path\/to\/skills\/dev-kit\/\.pi\/extensions\/subagent/)
  assert.match(packageReadme, /执行 `\/reload` 后检查当前工具列表/)
  assert.match(packageReadme, /pi list\npi remove <pi list 中显示的本地 source>/)
  assert.match(packageReadme, /未安装、禁用、移除或尚未 reload 时它不在工具列表里/)

  const contract = section(packageReadme, '调用契约')
  assert.match(contract, /```ts\nsubagent\(\{\n  task: string,\n  profile: "read-only" \| "write" \| "general",\n  model\?: string,\n  thinking\?: string,\n  cwd\?: string,\n  resume\?: string\n\}\)\n```/)
  assert.match(contract, /`task` 和 `profile` 必填；每次成功调用对应一个新的子进程和一个任务结果/)
  assert.match(contract, /`tasks`、`chain`、`tools` 以及其他未知字段都会在启动前拒绝，不做兼容转换/)

  const orchestration = section(packageReadme, '编排边界')
  assert.match(orchestration, /主会话分析依赖与写路径.*先发出同一安全实现批次的所有独立调用再等待.*wrap-up 两轴保持串行/)
  assert.doesNotMatch(orchestration, /parallel-is-proved-not-assumed|当前精确 HEAD|批准并行派发/)
  assert.match(orchestration, /不保留 scheduler 或 queue.*不写 `\.dev-kit\/plans\/\*\.yaml`/)
  assert.match(orchestration, /有依赖的后续任务只在前序完成后形成新的完整 task.*不会机械传递前序输出或自行选择后续步骤/)

  const profiles = section(packageReadme, 'Profiles and tool resolution')
  assert.match(profiles, /`write`.*实现、退回补齐与 wrap-up 审查修复这类不需要项目自定义工具的落盘任务/)
  assert.match(profiles, /`general`.*父会话当前 active tools.*排除精确名称 `subagent`/)
  assert.match(profiles, /过滤后为空时以无工具模式启动/)
  assert.match(profiles, /不从 registered tools 扩大集合/)
  assert.match(profiles, /不是 OS sandbox/)
  assert.match(profiles, /父 active tool 在子进程中不可用.*返回 Pi 诊断.*不静默删除能力或 fallback/)

  const recursion = section(packageReadme, 'Recursion boundary')
  assert.match(recursion, /递归由三层共同阻断/)
  assert.match(recursion, /child registration marker/)
  assert.match(recursion, /system prompt/)

  const runtime = section(packageReadme, 'Model, working directory and trust')
  assert.match(runtime, /未提供或留空 `model`、`thinking` 时继承父会话当前值/)
  assert.match(runtime, /显式非空 model 不存在、未认证或不能启动时保留原始失败诊断，不静默 fallback/)
  assert.match(runtime, /未提供或留空 `cwd` 时使用父会话 cwd；提供非空路径时相对父 cwd 解析并在启动前确认是目录/)
  assert.match(runtime, /父项目已信任.*一次性 approval.*否则.*一次性拒绝/)
  assert.match(runtime, /独立的 Pi JSON\/print 子进程/)

  const sessions = section(packageReadme, '会话与续跑')
  assert.match(sessions, /`--session-id subagent-<12 位十六进制>`/)
  assert.match(sessions, /没写成.*重建一份同格式的会话文件/)
  assert.match(sessions, /Session: .*\nResume: pi --session /)
  assert.match(sessions, /成功时不往返回文本里塞路径/)

  const output = section(packageReadme, '输出与失败')
  assert.match(output, /JSONL 事件继续流式进入当前工具调用/)
  assert.match(output, /exit code、stop reason、错误消息、stderr、最后输出、signal、abort 证据，以及这次运行的 session id 与文件路径/)
  assert.match(output, /父调用 abort 只终止当前调用的子进程，超时后强制结束；不会取消或重试 sibling calls/)
  assert.match(output, /父会话负责机械证据检查、plan 状态和 review 边界/)
  assert.match(output, /子 agent 的结果是报告，不是状态转换许可/)

  assert.doesNotMatch(packageReadme, /parallel 与 chain 把|最多八项|同时最多四个进程|显式 `tools`|`tools` 可以/)
  assert.match(notice, /Source: https:\/\/github\.com\/earendil-works\/pi\/tree\/v0\.82\.1\/packages\/coding-agent\/examples\/extensions\/subagent/)
  assert.match(notice, /Author: Mario Zechner/)
  assert.match(notice, /License: MIT/)
  assert.match(notice, /one fresh child process per call/)
  assert.match(notice, /built-in `read-only`, `write`, and `general` profiles and runtime model selection/)
  assert.doesNotMatch(notice, /single\/parallel\/chain execution model|concurrency limits?|streaming result collection|output cap/i)
})
