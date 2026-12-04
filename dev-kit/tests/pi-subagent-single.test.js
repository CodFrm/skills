'use strict'

const test = require('node:test')
const assert = require('node:assert/strict')
const fs = require('node:fs')
const os = require('node:os')
const path = require('node:path')
const { pathToFileURL } = require('node:url')

const DEV_KIT_ROOT = path.join(__dirname, '..')
const BASE_MANIFEST = path.join(DEV_KIT_ROOT, 'package.json')
const PACKAGE_ROOT = path.join(DEV_KIT_ROOT, '.pi', 'extensions', 'subagent')
const PACKAGE_MANIFEST = path.join(PACKAGE_ROOT, 'package.json')
const EXTENSION = path.join(PACKAGE_ROOT, 'subagent.ts')
const FAKE_PI = path.join(__dirname, 'fixtures', 'fake-pi.js')
const CHILD_MARKER = 'DEV_KIT_PI_SUBAGENT_CHILD'
const DEFAULT_TOOLS = ['read', 'bash', 'edit', 'write', 'grep', 'find', 'ls', 'subagent']

// 子会话落盘目录改到临时目录：测试不能往 ~/.pi/agent/sessions 里写文件。
const SESSION_ROOT = fs.mkdtempSync(path.join(os.tmpdir(), 'dev-kit-subagent-sessions-'))
process.env.PI_CODING_AGENT_SESSION_DIR = SESSION_ROOT
test.after(() => fs.rmSync(SESSION_ROOT, { recursive: true, force: true }))

async function loadTool(activeToolNames = DEFAULT_TOOLS, allToolNames = activeToolNames, { childInvocation = false } = {}) {
  let tool
  const pi = {
    registerTool(definition) {
      assert.equal(tool, undefined, 'extension registered more than one tool')
      tool = definition
    },
    getActiveTools() {
      return [...activeToolNames]
    },
    getAllTools() {
      return allToolNames.map(name => ({ name }))
    },
  }
  const previousMarker = process.env[CHILD_MARKER]
  if (childInvocation) process.env[CHILD_MARKER] = '1'
  else delete process.env[CHILD_MARKER]
  try {
    const url = `${pathToFileURL(EXTENSION).href}?test=${Date.now()}-${Math.random()}`
    const mod = await import(url)
    mod.default(pi)
    return tool
  } finally {
    if (previousMarker === undefined) delete process.env[CHILD_MARKER]
    else process.env[CHILD_MARKER] = previousMarker
  }
}

function useFakePi(t, prefix) {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), prefix))
  const previous = {
    argv1: process.argv[1],
    capture: process.env.FAKE_PI_CAPTURE,
    timeline: process.env.FAKE_PI_TIMELINE,
  }
  const capturePath = path.join(root, 'capture.jsonl')
  const timelinePath = path.join(root, 'timeline.jsonl')
  process.argv[1] = FAKE_PI
  process.env.FAKE_PI_CAPTURE = capturePath
  process.env.FAKE_PI_TIMELINE = timelinePath
  t.after(() => {
    process.argv[1] = previous.argv1
    for (const [key, value] of [
      ['FAKE_PI_CAPTURE', previous.capture],
      ['FAKE_PI_TIMELINE', previous.timeline],
    ]) {
      if (value === undefined) delete process.env[key]
      else process.env[key] = value
    }
    fs.rmSync(root, { recursive: true, force: true })
  })
  return { root, capturePath, timelinePath }
}

function context(cwd) {
  return {
    cwd,
    model: { provider: 'parent-provider', id: 'parent-model' },
    thinkingLevel: 'medium',
    isProjectTrusted: () => true,
  }
}

function readJsonLines(file) {
  if (!fs.existsSync(file)) return []
  const content = fs.readFileSync(file, 'utf8').trim()
  return content ? content.split('\n').map((line) => JSON.parse(line)) : []
}

async function waitFor(predicate, timeoutMs = 2000) {
  const deadline = Date.now() + timeoutMs
  while (!predicate()) {
    if (Date.now() >= deadline) throw new Error(`condition not met within ${timeoutMs}ms`)
    await new Promise(resolve => setTimeout(resolve, 10))
  }
}

function maxConcurrent(events) {
  let active = 0
  let maximum = 0
  for (const event of [...events].sort((a, b) => a.time - b.time)) {
    if (event.event === 'start') {
      active += 1
      maximum = Math.max(maximum, active)
    } else if (event.event === 'end' || event.event === 'aborted' || event.event === 'signaled') {
      active -= 1
    }
  }
  return maximum
}

test('optional package registers subagent without widening the base dev-kit package', async () => {
  assert.equal(fs.existsSync(PACKAGE_MANIFEST), true, 'missing optional package manifest')
  assert.equal(fs.existsSync(EXTENSION), true, 'missing manifest-declared extension')

  const optionalPackage = JSON.parse(fs.readFileSync(PACKAGE_MANIFEST, 'utf8'))
  const basePackage = JSON.parse(fs.readFileSync(BASE_MANIFEST, 'utf8'))

  assert.equal(optionalPackage.name, 'dev-kit-pi-subagent')
  assert.deepEqual(optionalPackage.pi.extensions, ['./subagent.ts'])
  assert.equal(optionalPackage.peerDependencies['@earendil-works/pi-agent-core'], '*')
  assert.equal(optionalPackage.peerDependencies['@earendil-works/pi-ai'], '*')
  assert.equal(optionalPackage.peerDependencies['@earendil-works/pi-coding-agent'], '*')
  assert.equal(optionalPackage.peerDependencies['@earendil-works/pi-tui'], '*')
  assert.equal(optionalPackage.peerDependencies.typebox, '*')
  assert.equal(basePackage.pi.extensions, undefined, 'installing subagent must not add an extension to the base package')
  assert.deepEqual(basePackage.pi.skills, ['./skills'])

  const tool = await loadTool()
  assert.equal(tool.name, 'subagent')
  assert.equal(tool.label, 'Subagent')
  assert.equal(typeof tool.execute, 'function')
  assert.equal(tool.parameters.type, 'object')
  assert.deepEqual(Object.keys(tool.parameters.properties), ['task', 'profile', 'model', 'thinking', 'cwd', 'resume'])
  assert.deepEqual(tool.parameters.required, ['task', 'profile'])
  assert.deepEqual(tool.parameters.properties.profile.enum, ['read-only', 'write', 'general'])
  assert.match(tool.parameters.properties.model.description, /omitted or blank.*inherit/i)
  assert.match(tool.parameters.properties.thinking.description, /omitted or blank.*inherit/i)
  assert.match(tool.parameters.properties.cwd.description, /omitted or blank.*inherit/i)
  assert.match(tool.parameters.properties.resume.description, /session id or .jsonl path/i)
  assert.equal(tool.parameters.additionalProperties, false)
})

test('child invocations do not register subagent', async () => {
  assert.equal(await loadTool(DEFAULT_TOOLS, DEFAULT_TOOLS, { childInvocation: true }), undefined)
})

test('single write task launches with fixed tools and explicit runtime choices', async t => {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), 'dev-kit-subagent-test-'))
  const childCwd = path.join(root, 'child')
  const capturePath = path.join(root, 'capture.jsonl')
  fs.mkdirSync(childCwd)

  const previousArgv1 = process.argv[1]
  const previousCapture = process.env.FAKE_PI_CAPTURE
  process.argv[1] = FAKE_PI
  process.env.FAKE_PI_CAPTURE = capturePath
  t.after(() => {
    process.argv[1] = previousArgv1
    if (previousCapture === undefined) delete process.env.FAKE_PI_CAPTURE
    else process.env.FAKE_PI_CAPTURE = previousCapture
    fs.rmSync(root, { recursive: true, force: true })
  })

  const tool = await loadTool(['read', 'artifact', 'subagent'])
  const updates = []
  const result = await tool.execute(
    'call-1',
    {
      task: 'Implement the approved slice',
      profile: 'write',
      model: 'openrouter/anthropic/claude-3.5-sonnet',
      thinking: 'high',
      cwd: 'child',
    },
    undefined,
    update => updates.push(update),
    {
      cwd: root,
      model: { provider: 'parent-provider', id: 'parent-model' },
      thinkingLevel: 'medium',
      isProjectTrusted: () => true,
    },
  )

  assert.equal(result.isError, undefined)
  assert.equal(result.content[0].text, 'fake subagent completed')
  assert.equal(result.details.task, 'Implement the approved slice')
  assert.equal(result.details.profile, 'write')
  assert.equal(result.details.cwd, fs.realpathSync(childCwd))
  assert.deepEqual(result.details.usage, {
    input: 11,
    output: 7,
    cacheRead: 3,
    cacheWrite: 2,
    cost: 0.0123,
    contextTokens: 23,
    turns: 1,
  })
  assert.equal(result.details.model, 'fake-provider/fake-model')
  assert.equal(result.details.messages.at(-1).content[0].text, 'fake subagent completed')
  assert.equal('mode' in result.details, false)
  assert.equal('results' in result.details, false)
  assert.ok(updates.length > 0, 'JSONL progress was not streamed to onUpdate')
  const finalUpdate = updates.at(-1)
  assert.equal(finalUpdate.content[0].text, 'fake subagent completed')
  assert.equal(finalUpdate.details.task, 'Implement the approved slice')
  assert.equal(finalUpdate.details.messages.at(-1).content[0].text, 'fake subagent completed')
  assert.deepEqual(finalUpdate.details.usage, result.details.usage)
  assert.equal(finalUpdate.details.model, 'fake-provider/fake-model')
  assert.equal('mode' in finalUpdate.details, false)
  assert.equal('results' in finalUpdate.details, false)

  const captures = fs.readFileSync(capturePath, 'utf8').trim().split('\n').map((line) => JSON.parse(line))
  assert.equal(captures.length, 1)
  assert.equal(captures[0].cwd, fs.realpathSync(childCwd))
  assert.deepEqual(captures[0].args.slice(0, 3), ['--mode', 'json', '-p'])
  assert.equal(captures[0].args.includes('--no-session'), false, 'a subagent run must stay resumable')
  const sessionId = captures[0].args[captures[0].args.indexOf('--session-id') + 1]
  assert.match(sessionId, /^subagent-[0-9a-f]{12}$/)
  assert.equal(
    captures[0].args[captures[0].args.indexOf('--name') + 1],
    'subagent/write: Implement the approved slice',
  )
  assert.equal(result.details.sessionId, sessionId)
  assert.ok(result.details.sessionPath.endsWith(`_${sessionId}.jsonl`), result.details.sessionPath)
  assert.equal(fs.existsSync(result.details.sessionPath), true, 'finished run left no resumable session file')
  assert.deepEqual(captures[0].args.slice(captures[0].args.indexOf('--model'), captures[0].args.indexOf('--model') + 2), [
    '--model',
    'openrouter/anthropic/claude-3.5-sonnet',
  ])
  assert.deepEqual(captures[0].args.slice(captures[0].args.indexOf('--thinking'), captures[0].args.indexOf('--thinking') + 2), [
    '--thinking',
    'high',
  ])
  assert.deepEqual(captures[0].args.slice(captures[0].args.indexOf('--tools'), captures[0].args.indexOf('--tools') + 2), [
    '--tools',
    'read,bash,edit,write,grep,find,ls',
  ])
  assert.equal(captures[0].childMarker, '1')
  assert.ok(captures[0].args.includes('--approve'))
  assert.equal(captures[0].args.at(-1), 'Task: Implement the approved slice')
  assert.match(captures[0].systemPrompt, /dispatched subagent/i)
  assert.match(captures[0].systemPrompt, /must not.*subagent/i)
  assert.match(captures[0].systemPrompt, /must not take over the whole plan/i)
})

test('a resumed run continues the given session instead of starting a new one', async t => {
  const { root, capturePath } = useFakePi(t, 'dev-kit-subagent-resume-path-')
  const tool = await loadTool()
  const sessionFile = path.join(root, '2026-12-02T00-00-00-000Z_subagent-0123456789ab.jsonl')
  fs.writeFileSync(sessionFile, `${JSON.stringify({
    type: 'session',
    version: 3,
    id: 'subagent-0123456789ab',
    timestamp: '2026-12-02T00:00:00.000Z',
    cwd: root,
  })}\n`)

  const result = await tool.execute(
    'resume',
    { task: 'Finish the interrupted task', profile: 'read-only', resume: sessionFile },
    undefined,
    undefined,
    context(root),
  )

  const [capture] = readJsonLines(capturePath)
  assert.deepEqual(
    capture.args.slice(capture.args.indexOf('--session'), capture.args.indexOf('--session') + 2),
    ['--session', sessionFile],
  )
  assert.equal(capture.args.includes('--session-id'), false, 'resume must not open a second session id')
  assert.equal(capture.args.includes('--no-session'), false)
  assert.equal(capture.args.at(-1), 'Task: Finish the interrupted task')
  assert.equal(result.details.sessionId, 'subagent-0123456789ab')
  assert.equal(result.details.sessionPath, sessionFile)
})

test('resume accepts a session id and hands Pi the file it resolves to', async t => {
  const { root, capturePath } = useFakePi(t, 'dev-kit-subagent-resume-id-')
  const tool = await loadTool()
  const childCwd = fs.realpathSync(root)
  const sessionDir = path.join(SESSION_ROOT, `--${childCwd.replace(/^[/\\]+/, '').replace(/[/\\:]/g, '-')}--`)
  const sessionFile = path.join(sessionDir, '2026-12-02T00-00-00-000Z_subagent-ba9876543210.jsonl')
  fs.mkdirSync(sessionDir, { recursive: true })
  fs.writeFileSync(sessionFile, `${JSON.stringify({
    type: 'session',
    version: 3,
    id: 'subagent-ba9876543210',
    timestamp: '2026-12-02T00:00:00.000Z',
    cwd: childCwd,
  })}\n`)

  await tool.execute(
    'resume-id',
    { task: 'Keep going', profile: 'write', resume: 'subagent-ba9876543210' },
    undefined,
    undefined,
    context(root),
  )

  const [capture] = readJsonLines(capturePath)
  assert.deepEqual(
    capture.args.slice(capture.args.indexOf('--session'), capture.args.indexOf('--session') + 2),
    ['--session', sessionFile],
  )
})

test('an upstream error returned as the answer is reported as a failure with resume evidence', async t => {
  const { root } = useFakePi(t, 'dev-kit-subagent-upstream-error-')
  const previous = {
    output: process.env.FAKE_PI_OUTPUT,
    stopReason: process.env.FAKE_PI_STOP_REASON,
    exitCode: process.env.FAKE_PI_EXIT_CODE,
  }
  process.env.FAKE_PI_OUTPUT = '⚠ NOT_FOUND (code 404): Requested entity was not found.'
  process.env.FAKE_PI_STOP_REASON = 'stop'
  process.env.FAKE_PI_EXIT_CODE = '0'
  t.after(() => {
    for (const [key, value] of [
      ['FAKE_PI_OUTPUT', previous.output],
      ['FAKE_PI_STOP_REASON', previous.stopReason],
      ['FAKE_PI_EXIT_CODE', previous.exitCode],
    ]) {
      if (value === undefined) delete process.env[key]
      else process.env[key] = value
    }
  })

  const tool = await loadTool()
  const result = await tool.execute(
    'upstream-error',
    { task: 'Review the spec', profile: 'read-only' },
    undefined,
    undefined,
    context(root),
  )

  assert.equal(result.isError, true, 'an upstream 404 answer must not pass as a result')
  assert.equal(result.details.stopReason, 'error')
  assert.match(result.details.errorMessage, /NOT_FOUND \(code 404\)/)
  assert.match(result.content[0].text, /NOT_FOUND \(code 404\)/)
  assert.match(result.content[0].text, /Resume: pi --session .+\.jsonl/)
  assert.equal(fs.existsSync(result.details.sessionPath), true)
})

test('a killed child still leaves the messages it produced in a resumable session', async t => {
  const { root } = useFakePi(t, 'dev-kit-subagent-killed-salvage-')
  const previous = process.env.FAKE_PI_SIGNAL_AFTER_OUTPUT
  process.env.FAKE_PI_SIGNAL_AFTER_OUTPUT = '1'
  t.after(() => {
    if (previous === undefined) delete process.env.FAKE_PI_SIGNAL_AFTER_OUTPUT
    else process.env.FAKE_PI_SIGNAL_AFTER_OUTPUT = previous
  })
  const tool = await loadTool()
  const result = await tool.execute(
    'killed',
    { task: 'Terminate now [signal=SIGKILL]', profile: 'read-only' },
    undefined,
    undefined,
    context(root),
  )

  assert.equal(result.isError, true)
  assert.ok(result.details.sessionPath, 'a killed run left no session file to resume')
  const lines = fs.readFileSync(result.details.sessionPath, 'utf8').trim().split('\n').map(line => JSON.parse(line))
  assert.equal(lines[0].type, 'session')
  assert.equal(lines[0].cwd, fs.realpathSync(root))
  assert.equal(lines[0].id, result.details.sessionId)
  assert.deepEqual(lines.slice(1).map(entry => entry.type), ['message'])
  assert.equal(lines[1].message.content[0].text, 'fake subagent completed')
})

test('blank optional runtime fields inherit exactly like omitted fields', async t => {
  const { root, capturePath } = useFakePi(t, 'dev-kit-subagent-blank-optionals-')
  const tool = await loadTool(['artifact', 'read', 'subagent', 'artifact'])
  const ctx = context(root)
  const task = 'Inspect inherited runtime choices'

  await tool.execute(
    'omitted-optionals',
    { task, profile: 'general' },
    undefined,
    undefined,
    ctx,
  )
  await tool.execute(
    'blank-optionals',
    { task, profile: 'general', model: '', thinking: ' ', cwd: '\t' },
    undefined,
    undefined,
    ctx,
  )

  const captures = readJsonLines(capturePath)
  assert.equal(captures.length, 2)
  const runtimeChoices = capture => ({
    cwd: capture.cwd,
    model: capture.args.slice(capture.args.indexOf('--model'), capture.args.indexOf('--model') + 2),
    thinking: capture.args.slice(capture.args.indexOf('--thinking'), capture.args.indexOf('--thinking') + 2),
    tools: capture.args.slice(capture.args.indexOf('--tools'), capture.args.indexOf('--tools') + 2),
    approve: capture.args.includes('--approve'),
    noApprove: capture.args.includes('--no-approve'),
    childMarker: capture.childMarker,
    systemPrompt: capture.systemPrompt,
  })
  const [omitted, blank] = captures.map(runtimeChoices)
  assert.deepEqual({ ...omitted, systemPrompt: undefined }, {
    cwd: fs.realpathSync(root),
    model: ['--model', 'parent-provider/parent-model'],
    thinking: ['--thinking', 'medium'],
    tools: ['--tools', 'artifact,read'],
    approve: true,
    noApprove: false,
    childMarker: '1',
    systemPrompt: undefined,
  })
  assert.match(omitted.systemPrompt, /dispatched subagent/i)
  assert.deepEqual(blank, omitted)
})

test('single task exposes its final model-visible output, tool call, usage, and model', async t => {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), 'dev-kit-subagent-jsonl-'))
  const fakePi = path.join(root, 'fake-pi-tool-call.js')
  const message = {
    role: 'assistant',
    content: [
      { type: 'text', text: 'I will inspect the file.' },
      { type: 'toolCall', id: 'call-1', name: 'read', arguments: { path: '/tmp/project/file.ts' } },
      { type: 'text', text: 'inspected the file' },
    ],
    usage: {
      input: 21,
      output: 8,
      cacheRead: 5,
      cacheWrite: 3,
      cost: { total: 0.0456 },
      totalTokens: 37,
    },
    model: 'fake-provider/tool-model',
    stopReason: 'end',
  }
  fs.writeFileSync(
    fakePi,
    `'use strict'\nconst message = ${JSON.stringify(message)}\nprocess.stdout.write(JSON.stringify({ type: 'message_end', message }) + '\\n')\n`,
  )

  const previousArgv1 = process.argv[1]
  process.argv[1] = fakePi
  t.after(() => {
    process.argv[1] = previousArgv1
    fs.rmSync(root, { recursive: true, force: true })
  })

  const tool = await loadTool()
  const updates = []
  const result = await tool.execute(
    'jsonl-tool-call',
    { task: 'Inspect one file', profile: 'read-only' },
    undefined,
    update => updates.push(update),
    context(root),
  )

  assert.equal(result.content[0].text, 'inspected the file')
  assert.equal(result.details.task, 'Inspect one file')
  assert.deepEqual(result.details.messages[0].content, message.content)
  assert.deepEqual(result.details.usage, {
    input: 21,
    output: 8,
    cacheRead: 5,
    cacheWrite: 3,
    cost: 0.0456,
    contextTokens: 37,
    turns: 1,
  })
  assert.equal(result.details.model, 'fake-provider/tool-model')
  assert.deepEqual(updates.at(-1).details.messages[0].content, message.content)
  assert.equal(updates.at(-1).content[0].text, 'inspected the file')
})

test('a transient stream error followed by a clean retry clears the stale error message', async t => {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), 'dev-kit-subagent-retry-'))
  const fakePi = path.join(root, 'fake-pi-retry.js')
  const failedAttempt = {
    role: 'assistant',
    content: [{ type: 'text', text: '' }],
    usage: { input: 5, output: 0, cacheRead: 0, cacheWrite: 0, cost: { total: 0 }, totalTokens: 5 },
    model: 'fake-provider/retry-model',
    stopReason: 'error',
    errorMessage: 'Stream ended without finish_reason',
  }
  const recovered = {
    role: 'assistant',
    content: [{ type: 'text', text: 'recovered output' }],
    usage: { input: 21, output: 8, cacheRead: 5, cacheWrite: 3, cost: { total: 0.0456 }, totalTokens: 37 },
    model: 'fake-provider/retry-model',
    stopReason: 'stop',
  }
  fs.writeFileSync(
    fakePi,
    `'use strict'\nconst failedAttempt = ${JSON.stringify(failedAttempt)}\nconst recovered = ${JSON.stringify(recovered)}\nprocess.stdout.write(JSON.stringify({ type: 'message_end', message: failedAttempt }) + '\\n')\nprocess.stdout.write(JSON.stringify({ type: 'message_end', message: recovered }) + '\\n')\n`,
  )

  const previousArgv1 = process.argv[1]
  process.argv[1] = fakePi
  t.after(() => {
    process.argv[1] = previousArgv1
    fs.rmSync(root, { recursive: true, force: true })
  })

  const tool = await loadTool()
  const result = await tool.execute(
    'retry-recovered',
    { task: 'Recover from a transient stream error', profile: 'read-only' },
    undefined,
    undefined,
    context(root),
  )

  assert.equal(result.isError, undefined)
  assert.equal(result.content[0].text, 'recovered output')
  assert.equal(result.details.stopReason, 'stop')
  assert.equal(result.details.errorMessage, undefined)
  assert.equal(result.details.messages.at(-1).content[0].text, 'recovered output')
})

test('general snapshots active tools on every call, preserves first occurrence, and excludes subagent', async t => {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), 'dev-kit-subagent-general-'))
  const capturePath = path.join(root, 'capture.jsonl')
  const previousArgv1 = process.argv[1]
  const previousCapture = process.env.FAKE_PI_CAPTURE
  process.argv[1] = FAKE_PI
  process.env.FAKE_PI_CAPTURE = capturePath
  t.after(() => {
    process.argv[1] = previousArgv1
    if (previousCapture === undefined) delete process.env.FAKE_PI_CAPTURE
    else process.env.FAKE_PI_CAPTURE = previousCapture
    fs.rmSync(root, { recursive: true, force: true })
  })

  const activeTools = ['artifact', 'read', 'subagent', 'artifact', 'browser', 'read', 'subagent']
  const tool = await loadTool(activeTools, [...activeTools, 'inactive-registered-tool'])
  const result = await tool.execute(
    'general',
    { task: 'Use parent-active tools', profile: 'general' },
    undefined,
    undefined,
    {
      cwd: root,
      model: { provider: 'parent-provider', id: 'parent-model' },
      thinkingLevel: 'medium',
      isProjectTrusted: () => true,
    },
  )

  assert.equal(result.isError, undefined)
  activeTools.splice(0, activeTools.length, 'subagent', 'subagent')
  const emptyResult = await tool.execute(
    'general-empty',
    { task: 'Run without child tools', profile: 'general' },
    undefined,
    undefined,
    {
      cwd: root,
      model: { provider: 'parent-provider', id: 'parent-model' },
      thinkingLevel: 'medium',
      isProjectTrusted: () => true,
    },
  )
  assert.equal(emptyResult.isError, undefined)

  const captures = fs.readFileSync(capturePath, 'utf8').trim().split('\n').map((line) => JSON.parse(line))
  assert.deepEqual(captures[0].args.slice(captures[0].args.indexOf('--tools'), captures[0].args.indexOf('--tools') + 2), [
    '--tools',
    'artifact,read,browser',
  ])
  assert.equal(captures[0].args[captures[0].args.indexOf('--tools') + 1].split(',').includes('subagent'), false)
  assert.equal(captures[0].args[captures[0].args.indexOf('--tools') + 1].split(',').includes('inactive-registered-tool'), false)
  assert.deepEqual(captures[1].args.slice(captures[1].args.indexOf('--tools'), captures[1].args.indexOf('--tools') + 2), [
    '--tools',
    '',
  ])
})

test('general rejects comma-containing active tool names before spawn', async t => {
  const { root, capturePath } = useFakePi(t, 'dev-kit-subagent-comma-tool-')

  for (const activeToolName of ['safe,write', 'subagent,foo']) {
    const tool = await loadTool(['read', activeToolName])
    await assert.rejects(
      () => tool.execute(
        `comma-${activeToolName}`,
        { task: 'Use an exactly inherited tool set', profile: 'general' },
        undefined,
        undefined,
        context(root),
      ),
      /tools: general profile.*comma/i,
    )
  }

  assert.equal(fs.existsSync(capturePath), false, 'a comma-containing active tool launched the child')
})

test('an unavailable general-profile child tool fails before task execution instead of falling back', async t => {
  const { root, capturePath, timelinePath } = useFakePi(t, 'dev-kit-subagent-unavailable-')
  const previousActiveTools = process.env.FAKE_PI_ACTIVE_TOOLS
  process.env.FAKE_PI_ACTIVE_TOOLS = 'read'
  t.after(() => {
    if (previousActiveTools === undefined) delete process.env.FAKE_PI_ACTIVE_TOOLS
    else process.env.FAKE_PI_ACTIVE_TOOLS = previousActiveTools
  })

  const tool = await loadTool(['artifact', 'read'])
  const result = await tool.execute(
    'unavailable',
    { task: 'Require the active artifact tool', profile: 'general' },
    undefined,
    undefined,
    context(root),
  )

  assert.equal(result.isError, true)
  assert.equal(result.details.stopReason, 'error')
  assert.match(result.content[0].text, /requested general tool.*artifact.*not activated/i)
  assert.match(result.details.stderr, /requested general tool.*artifact.*not activated/i)
  assert.deepEqual(result.details.messages, [])
  assert.equal(readJsonLines(timelinePath).some(event => event.event === 'task'), false)
  const capture = JSON.parse(fs.readFileSync(capturePath, 'utf8').trim())
  assert.equal(capture.args[capture.args.indexOf('--tools') + 1], 'artifact,read')
  assert.notEqual(capture.args.indexOf('--extension'), -1)
})

test('read-only task inherits the parent model and thinking without extending project trust', async t => {
  const base = fs.mkdtempSync(path.join(os.tmpdir(), 'dev-kit-subagent-trust-'))
  const parentCwd = path.join(base, 'parent')
  const outsideCwd = path.join(base, 'outside')
  const capturePath = path.join(base, 'capture.jsonl')
  fs.mkdirSync(parentCwd)
  fs.mkdirSync(outsideCwd)

  const previousArgv1 = process.argv[1]
  const previousCapture = process.env.FAKE_PI_CAPTURE
  process.argv[1] = FAKE_PI
  process.env.FAKE_PI_CAPTURE = capturePath
  t.after(() => {
    process.argv[1] = previousArgv1
    if (previousCapture === undefined) delete process.env.FAKE_PI_CAPTURE
    else process.env.FAKE_PI_CAPTURE = previousCapture
    fs.rmSync(base, { recursive: true, force: true })
  })

  const tool = await loadTool()
  const result = await tool.execute(
    'call-2',
    { task: 'Review the branch', profile: 'read-only', cwd: '../outside' },
    undefined,
    undefined,
    {
      cwd: parentCwd,
      model: { provider: 'parent-provider', id: 'parent-model' },
      thinkingLevel: 'medium',
      isProjectTrusted: () => true,
    },
  )

  assert.equal(result.isError, undefined)
  const capture = JSON.parse(fs.readFileSync(capturePath, 'utf8').trim())
  assert.deepEqual(capture.args.slice(capture.args.indexOf('--model'), capture.args.indexOf('--model') + 2), [
    '--model',
    'parent-provider/parent-model',
  ])
  assert.deepEqual(capture.args.slice(capture.args.indexOf('--thinking'), capture.args.indexOf('--thinking') + 2), [
    '--thinking',
    'medium',
  ])
  assert.deepEqual(capture.args.slice(capture.args.indexOf('--tools'), capture.args.indexOf('--tools') + 2), [
    '--tools',
    'read,bash,grep,find,ls',
  ])
  assert.ok(capture.args.includes('--no-approve'))
  assert.equal(capture.cwd, fs.realpathSync(outsideCwd))
  assert.match(capture.systemPrompt, /must not produce side effects/i)
  assert.match(capture.systemPrompt, /git diff.*git show.*git log/is)
})

test('invalid single-task fields fail before a Pi process starts', async t => {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), 'dev-kit-subagent-invalid-'))
  const capturePath = path.join(root, 'capture.jsonl')
  const previousArgv1 = process.argv[1]
  const previousCapture = process.env.FAKE_PI_CAPTURE
  process.argv[1] = FAKE_PI
  process.env.FAKE_PI_CAPTURE = capturePath
  t.after(() => {
    process.argv[1] = previousArgv1
    if (previousCapture === undefined) delete process.env.FAKE_PI_CAPTURE
    else process.env.FAKE_PI_CAPTURE = previousCapture
    fs.rmSync(root, { recursive: true, force: true })
  })

  const tool = await loadTool()
  const ctx = {
    cwd: root,
    model: { provider: 'parent-provider', id: 'parent-model' },
    thinkingLevel: 'medium',
    isProjectTrusted: () => true,
  }
  const cases = [
    [{ task: 'work' }, /profile/],
    [{ profile: 'write' }, /task/],
    [{ task: 'work', profile: 'admin' }, /profile/],
    [{ task: '   ', profile: 'write' }, /task/],
    [{ task: 'work', profile: 'write', cwd: 'missing' }, /cwd/],
    [{ task: 'work', profile: 'write', model: 'strong' }, /model/],
    [{ task: 'work', profile: 'write', thinking: 'extreme' }, /thinking/],
    [{ task: 'work', profile: 'write', tasks: [{ task: 'legacy', profile: 'write' }] }, /tasks/],
    [{ task: 'work', profile: 'write', tasks: [] }, /tasks/],
    [{ task: 'work', profile: 'write', tasks: '' }, /tasks/],
    [{ task: 'work', profile: 'write', chain: [{ task: 'legacy', profile: 'write' }] }, /chain/],
    [{ task: 'work', profile: 'write', chain: [] }, /chain/],
    [{ task: 'work', profile: 'write', chain: '' }, /chain/],
    [{ task: 'work', profile: 'write', tools: ['read'] }, /tools/],
    [{ task: 'work', profile: 'write', tools: [] }, /tools/],
    [{ task: 'work', profile: 'write', tools: '' }, /tools/],
    [{ task: 'work', profile: 'write', mode: 'single', results: [] }, /mode/],
    [{ task: 'work', profile: 'write', resume: 'missing.jsonl' }, /resume/],
    [{ task: 'work', profile: 'write', resume: 42 }, /resume/],
    [{ task: 'work', profile: 'write', resume: 'not a valid id!' }, /resume/],
    [{ task: 'work', profile: 'write', unexpected: true }, /unexpected/],
  ]

  for (const [params, expected] of cases) {
    await assert.rejects(
      () => tool.execute('invalid', params, undefined, undefined, ctx),
      expected,
      JSON.stringify(params),
    )
  }
  assert.equal(fs.existsSync(capturePath), false, 'invalid input launched the fake Pi process')
})

test('a child killed by an external signal is reported as a failure', async t => {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), 'dev-kit-subagent-signal-'))
  const previousArgv1 = process.argv[1]
  process.argv[1] = FAKE_PI
  t.after(() => {
    process.argv[1] = previousArgv1
    fs.rmSync(root, { recursive: true, force: true })
  })

  const tool = await loadTool()
  const result = await tool.execute(
    'signal',
    { task: 'Terminate now [signal=SIGKILL]', profile: 'read-only' },
    undefined,
    undefined,
    {
      cwd: root,
      model: { provider: 'parent-provider', id: 'parent-model' },
      thinkingLevel: 'low',
      isProjectTrusted: () => false,
    },
  )

  assert.equal(result.isError, true)
  assert.equal(result.details.exitCode, 1)
  assert.equal(result.details.stopReason, 'error')
  assert.match(result.details.errorMessage, /SIGKILL/)
  assert.match(result.content[0].text, /SIGKILL/)
})

test('single task failure returns exit, stop reason, error, stderr, and last output', async t => {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), 'dev-kit-subagent-error-'))
  const previous = {
    argv1: process.argv[1],
    capture: process.env.FAKE_PI_CAPTURE,
    output: process.env.FAKE_PI_OUTPUT,
    stopReason: process.env.FAKE_PI_STOP_REASON,
    errorMessage: process.env.FAKE_PI_ERROR_MESSAGE,
    stderr: process.env.FAKE_PI_STDERR,
    exitCode: process.env.FAKE_PI_EXIT_CODE,
  }
  process.argv[1] = FAKE_PI
  process.env.FAKE_PI_CAPTURE = path.join(root, 'capture.jsonl')
  process.env.FAKE_PI_OUTPUT = 'last partial output'
  process.env.FAKE_PI_STOP_REASON = 'error'
  process.env.FAKE_PI_ERROR_MESSAGE = 'provider unavailable'
  process.env.FAKE_PI_STDERR = 'child diagnostic'
  process.env.FAKE_PI_EXIT_CODE = '2'
  t.after(() => {
    process.argv[1] = previous.argv1
    for (const [key, value] of [
      ['FAKE_PI_CAPTURE', previous.capture],
      ['FAKE_PI_OUTPUT', previous.output],
      ['FAKE_PI_STOP_REASON', previous.stopReason],
      ['FAKE_PI_ERROR_MESSAGE', previous.errorMessage],
      ['FAKE_PI_STDERR', previous.stderr],
      ['FAKE_PI_EXIT_CODE', previous.exitCode],
    ]) {
      if (value === undefined) delete process.env[key]
      else process.env[key] = value
    }
    fs.rmSync(root, { recursive: true, force: true })
  })

  const tool = await loadTool()
  const result = await tool.execute(
    'call-3',
    { task: 'Use the unavailable provider', profile: 'write' },
    undefined,
    undefined,
    {
      cwd: root,
      model: { provider: 'parent-provider', id: 'parent-model' },
      thinkingLevel: 'low',
      isProjectTrusted: () => false,
    },
  )

  assert.equal(result.isError, true)
  assert.match(result.content[0].text, /exit code: 2/i)
  assert.match(result.content[0].text, /stop reason: error/i)
  assert.match(result.content[0].text, /provider unavailable/)
  assert.match(result.content[0].text, /child diagnostic/)
  assert.match(result.content[0].text, /last partial output/)
  assert.equal(result.details.exitCode, 2)
  assert.equal(result.details.stopReason, 'error')
  assert.equal(result.details.errorMessage, 'provider unavailable')
  assert.equal(result.details.stderr, 'child diagnostic')
  assert.equal(result.details.messages.at(-1).content[0].text, 'last partial output')
})

test('two independent calls overlap and keep their results isolated', async t => {
  const { root, capturePath, timelinePath } = useFakePi(t, 'dev-kit-subagent-reentrant-')
  const tool = await loadTool()

  const [first, second] = await Promise.all([
    tool.execute(
      'first',
      { task: '[delay=180] [output=alpha]', profile: 'write' },
      undefined,
      undefined,
      context(root),
    ),
    tool.execute(
      'second',
      { task: '[delay=180] [output=beta] [fail]', profile: 'read-only' },
      undefined,
      undefined,
      context(root),
    ),
  ])

  assert.equal(first.isError, undefined)
  assert.equal(first.content[0].text, 'alpha')
  assert.equal(first.details.task, '[delay=180] [output=alpha]')
  assert.equal(first.details.messages.at(-1).content[0].text, 'alpha')
  assert.equal(second.isError, true)
  assert.match(second.content[0].text, /marked fake failure/)
  assert.equal(second.details.task, '[delay=180] [output=beta] [fail]')
  assert.equal(second.details.messages.at(-1).content[0].text, 'beta')

  const captures = readJsonLines(capturePath)
  assert.equal(captures.length, 2)
  assert.deepEqual(new Set(captures.map(item => item.args.at(-1))), new Set([
    'Task: [delay=180] [output=alpha]',
    'Task: [delay=180] [output=beta] [fail]',
  ]))
  assert.equal(maxConcurrent(readJsonLines(timelinePath)), 2)
})

test('aborting a call terminates its child and returns failure evidence', async t => {
  const { root, capturePath } = useFakePi(t, 'dev-kit-subagent-abort-')
  const tool = await loadTool()
  const controller = new AbortController()
  const started = Date.now()
  const execution = tool.execute(
    'abort',
    { task: '[delay=3000] [output=too-late]', profile: 'read-only' },
    controller.signal,
    undefined,
    context(root),
  )
  await waitFor(() => readJsonLines(capturePath).length === 1)
  controller.abort()

  const result = await execution
  const elapsed = Date.now() - started

  assert.ok(elapsed < 1500, `abort took ${elapsed}ms`)
  assert.equal(result.isError, true)
  assert.equal(result.details.stopReason, 'aborted')
  assert.equal(result.details.errorMessage, 'Subagent was aborted')
  assert.ok(result.details.exitCode > 0)
  assert.match(result.content[0].text, /aborted/i)
  assert.equal(readJsonLines(capturePath).length, 1)
})

test('a nonzero child exit returns a stop reason and diagnostic without JSONL output', async t => {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), 'dev-kit-subagent-empty-failure-'))
  const fakePi = path.join(root, 'fake-pi-empty-failure.js')
  fs.writeFileSync(fakePi, `'use strict'\nprocess.exitCode = 2\n`)

  const previousArgv1 = process.argv[1]
  process.argv[1] = fakePi
  t.after(() => {
    process.argv[1] = previousArgv1
    fs.rmSync(root, { recursive: true, force: true })
  })

  const tool = await loadTool()
  const result = await tool.execute(
    'empty-failure',
    { task: 'Fail without JSONL', profile: 'read-only' },
    undefined,
    undefined,
    context(root),
  )

  assert.equal(result.isError, true)
  assert.equal(result.details.exitCode, 2)
  assert.equal(result.details.stopReason, 'error')
  assert.match(result.details.errorMessage, /exited with code 2/i)
  assert.match(result.content[0].text, /stop reason: error/i)
  assert.match(result.content[0].text, /exited with code 2/i)
})

test('a child launch failure retains the spawn diagnostic', async t => {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), 'dev-kit-subagent-launch-'))
  const previousArgv1 = process.argv[1]
  const previousPath = process.env.PATH
  process.argv[1] = undefined
  process.env.PATH = ''
  t.after(() => {
    process.argv[1] = previousArgv1
    if (previousPath === undefined) delete process.env.PATH
    else process.env.PATH = previousPath
    fs.rmSync(root, { recursive: true, force: true })
  })

  const tool = await loadTool()
  const result = await tool.execute(
    'launch-failure',
    { task: 'Run the child', profile: 'read-only' },
    undefined,
    undefined,
    context(root),
  )

  assert.equal(result.isError, true)
  assert.equal(result.details.exitCode, 1)
  assert.equal(result.details.stopReason, 'error')
  assert.match(result.details.errorMessage, /spawn pi ENOENT/)
  assert.match(result.content[0].text, /spawn pi ENOENT/)
})

test('a multi-byte character split across output chunks survives intact', async t => {
  const { root } = useFakePi(t, 'dev-kit-subagent-utf8-')
  const previous = { out: process.env.FAKE_PI_OUTPUT, err: process.env.FAKE_PI_STDERR, split: process.env.FAKE_PI_SPLIT_UTF8 }
  process.env.FAKE_PI_OUTPUT = '中文输出'
  process.env.FAKE_PI_STDERR = '错误输出'
  process.env.FAKE_PI_SPLIT_UTF8 = '1'
  t.after(() => {
    for (const [key, value] of [['FAKE_PI_OUTPUT', previous.out], ['FAKE_PI_STDERR', previous.err], ['FAKE_PI_SPLIT_UTF8', previous.split]]) {
      if (value === undefined) delete process.env[key]
      else process.env[key] = value
    }
  })

  const tool = await loadTool()
  const result = await tool.execute('call-utf8', { task: 'Report in Chinese', profile: 'read-only' }, undefined, undefined, context(root))

  assert.equal(result.content[0].text, '中文输出')
  assert.equal(result.details.stderr, '错误输出')
})
