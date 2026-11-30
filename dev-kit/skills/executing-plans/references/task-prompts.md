# Task-loop prompts

Read [shared dispatch rules](prompts.md#what-every-dispatch-shares) and fill every slot.

Fill `<affected-test policy>` by whether the task has a batch sibling not yet routed:

| Unrouted sibling | `<affected-test policy>` |
|---|---|
| no | run the target tests and every suite covering a consumer of what you changed; fix regressions you caused |
| yes | run the target tests only, even where TDD asks for affected suites, because siblings are writing this tree; return the command for every suite covering a consumer of what you changed, unrun |

## Implementer

```text
Implement task <id> from <plan path>.

Read the plan goal, context and task <id>. Do not read other task entries. Read from <spec path>
only the testing decisions and this task's served requirement: <requirement text>.

Context: <one sentence locating this slice; cross-task signatures belong in the plan's interfaces field>.

Use <test-driven-development | systematic-debugging then test-driven-development>. Show RED failing
for the missing behaviour, make the minimum GREEN change, then refactor while green.

Boundaries:
- Do only this task. Ignore unrelated non-blocking problems; report only a blocker that prevents this task.
- Owned paths: <files>. Do not write outside them; if the task needs another path, return
  `missing context` naming each path and why.
- Tests: <affected-test policy>. If you cannot enumerate the affected suites, as after a
  dependency, build-config, shared-fixture or schema change, return `unbounded` with the reason.
  Do not run the full suite; the orchestrator owns it.
- Commit policy: <commit once by explicit path using the project's message convention | leave all
  changes uncommitted because this task is in a concurrent batch>. Never use `git add -A` or `git add .`.
- Do not edit the plan or set status.

Decide internals from project precedent. Return before coding as `missing context` for an
observable behaviour the spec and plan leave open, or `stuck` for oversized exploration or an
approach you cannot justify. State what blocks you, what you tried and what would unblock you.

Before committing or returning uncommitted, inspect your diff for goal coverage, unrequested scope, correctness, edge/error paths,
project conventions and tests that would fail under a wrong implementation; fix every issue found
within the task. Do not return non-blocking review advice for the orchestrator to route.

Return at most 15 lines, no report file:
- status: complete | complete with concerns | stuck | missing context
- short commit SHA, or `uncommitted` for a concurrent batch
- the RED command, its exit code and the failure it showed
- per goal part: one command, its exit code and the deciding observation, or the exact clause still false
- affected tests: <command, exit code and deciding observation> | <command, unrun> |
  `none: <reason>` | `unbounded: <reason>`
- blocking concerns and any contradiction with plan context
```

## Send-back

```text
Close one gap in task <id> from <plan path>, already committed at <sha>.

Named gap: <the goal part declared incomplete, or the one left without a command, exit code and
deciding observation>. Nothing else is open — do not revisit, refactor or re-commit the rest.

If the gap needs code, use test-driven-development within <files> and commit that part alone by
explicit path, using the project's message convention. If only its evidence is missing, change no
file and run what proves that part.

Tests: <affected-test policy>. If you cannot enumerate the affected suites, as after a
dependency, build-config, shared-fixture or schema change, return `unbounded` with the reason.
Do not run the full suite; the orchestrator owns it.

Before returning, review the gap change and fix every issue within its scope. Return only a blocker;
do not delegate non-blocking cleanup to the orchestrator.

Return at most 10 lines, no report file:
- status: complete | stuck
- short commit SHA if you committed, else <sha>
- for the named gap: one command, its exit code and the deciding observation, or the exact clause
  still false
- affected tests: <command, exit code and deciding observation> | <command, unrun> |
  `none: <reason>` | `unbounded: <reason>`
```
