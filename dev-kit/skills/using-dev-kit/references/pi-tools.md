# Pi tool mapping

Pi registers package skills by their frontmatter names without the `dev-kit:` namespace. When an instruction says `dev-kit:<name>`, use the native skill `<name>`: load the `SKILL.md` path Pi exposes for it with `read`; a human can force the same load with `/skill:<name>`.

| dev-kit action | Pi tool |
|---|---|
| Invoke `dev-kit:<name>` | Native skill `<name>`; load its exposed `SKILL.md` with `read` |
| Read a file | `read` |
| Run a command | `bash` |
| Change an existing file | `edit` |
| Create or replace a file | `write` |
| Search and enumerate | `grep`, `find`, `ls` |
| Maintain execution state | The main session writes `.dev-kit/plans/*.yaml` |
| Dispatch or wait for a native subagent | Not available in the base tool set; use the optional mapping below only when loaded |

The base allowlist is `read,bash,edit,write,grep,find,ls`. Do not recursively launch another `pi` process and call it a subagent.

## Optional dev-kit subagent

Under `mode: subagent`, dispatch and wait through the exact tool name `subagent` rather than shell-launching Pi.

Each `subagent` call starts one fresh child for one task. Its only fields are required `task` and `profile`, plus optional `model`, `thinking`, `cwd`, and `resume`; `tasks`, `chain`, `tools`, and every other unknown field fail before launch without compatibility conversion. The returned result belongs only to that task.

The main session owns scheduling. For an `executing-plans` safe implementation batch, issue all independent calls before waiting when the running harness accepts concurrent tool calls; otherwise each call completes before the next. All other dispatch, including each wrap-up axis, is serial. The extension keeps no scheduler or queue and never writes `.dev-kit/plans/*.yaml`.

## Profiles and tool resolution

- `read-only` uses the fixed `read,bash,grep,find,ls` set and a prompt forbidding file, repository-state, and external-system changes; bash is only for read-only inspection. It is not an OS sandbox.
- `write` uses the fixed `read,bash,edit,write,grep,find,ls` set for tasks that need no project-custom tools; the task prompt and project rules own the write boundary.
- `general` inherits the parent Pi active tools, deduplicated while preserving first occurrence, and excludes the exact name `subagent`. If filtering leaves no tools, the child starts with none instead of falling back to the base or registered sets. It does not expand from all registered tools; an unavailable inherited tool fails with Pi diagnostics rather than being silently removed or replaced.

## Recursion boundary

Recursion is blocked at three layers: the resolved child tool set excludes `subagent`; a child-registration marker prevents the extension from registering `subagent` in the child; and the child system prompt says it executes one dispatched task, may not call or delegate `subagent`, ask the user questions, or take over the plan, and must obey `using-dev-kit`'s `SUBAGENT-STOP`. Even if the parent's active tools include `subagent`, the child has no recursive entry point.

## Model, working directory and trust

Resolve `cheap`, `mid`, or `strong` plan tiers to a real `provider/model` in the main session at dispatch; the package does not infer or persist that mapping. Omitted or blank `model` and `thinking` inherit the parent values. Omitted or blank `cwd` uses the parent cwd; a nonblank supplied path is resolved from it and must be a directory. A trusted in-tree cwd uses one-time approval; an untrusted or out-of-tree cwd uses one-time rejection. Each task uses an independent Pi JSON/print process. Its session is persisted under a generated `subagent-<id>` session id, so a failed, killed, or interrupted run can be continued with `resume` instead of being dispatched again from scratch. `resume` takes a session id or `.jsonl` path; a bare id is resolved to its file path first, because `pi --session <id>` stops to ask about forking when the session belongs to another directory.

JSONL progress continues to stream into the current call. Single-task output and failure evidence retain the task, progress, final output, usage, model, exit code, stop reason, error, stderr, signal, abort details, and the session id and file path of the run. A failure also reports `Session:` and `Resume: pi --session <path>`, and an upstream error returned as if it were an answer (exit code 0, stop reason `stop`, text like `⚠ NOT_FOUND (code 404): …`) is reported as a failure rather than passed on as the result. A parent abort requests termination of only this call's child, then force-kills it after the timeout; it does not cancel or retry siblings. The main session owns mechanical evidence checks, plan state, and review boundaries; a child result is a report, not permission to change the plan.
