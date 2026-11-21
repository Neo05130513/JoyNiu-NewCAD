import test from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import vm from 'node:vm'

const app = readFileSync(new URL('./App.jsx', import.meta.url), 'utf8')
const callback = name => {
  const start = app.indexOf(`  const ${name} = `)
  assert.ok(start >= 0)
  return app.slice(start, app.indexOf('\n  const ', start + 1))
}

function liveWorkspace() {
  const stream = new AbortController()
  const job = { file: { name: 'drawing.dwg' }, cadTask: { runId: 'running-drawing', progress: { stage: 'planning', message: '正在处理' } } }
  const model = { agentRun: { runId: 'previous-revision' }, cadPlan: { name: '已保存草稿' } }
  const state = { mode: '我的任务', mobileMenuOpen: true, notices: [], reads: 0, restores: 0 }
  const context = vm.createContext({
    isGenerating: true, isAccepting: false, platform: {},
    chatAbortRef: { current: stream }, cadConfirmRef: { current: null },
    drawingJobRef: { current: job }, modelRef: { current: model },
    setActiveMode: value => { state.mode = value },
    setMobileMenuOpen: value => { state.mobileMenuOpen = value },
    showToast: (...args) => state.notices.push(args),
    cadAgent: { getRun: () => { state.reads++; throw new Error('Live task must not reload') } },
    restoreWorkspace: () => { state.restores++; stream.abort() },
  })
  vm.runInContext(`${callback('canSwitch')}\n${callback('openTask')}\nglobalThis.open = openTask`, context)
  return { state, context, stream, job, model }
}

test('opening the current running task returns to its workbench without interrupting its stream or replacing its drawing', async () => {
  const { state, context, stream, job, model } = liveWorkspace()
  assert.equal(await context.open({ runId: 'running-drawing' }), true)
  assert.equal(state.mode, '3D 建模')
  assert.equal(state.mobileMenuOpen, false)
  assert.equal(stream.signal.aborted, false)
  assert.equal(context.drawingJobRef.current, job)
  assert.equal(context.modelRef.current, model)
  assert.equal(state.reads, 0)
  assert.equal(state.restores, 0)
  assert.deepEqual(state.notices, [])
})

test('a running task still blocks switching to another task, including its previous model revision', async () => {
  for (const runId of ['other-drawing', 'previous-revision']) {
    const { state, context, stream } = liveWorkspace()
    assert.equal(await context.open({ runId }), false)
    assert.equal(state.mode, '我的任务')
    assert.equal(stream.signal.aborted, false)
    assert.equal(state.reads, 0)
    assert.match(state.notices[0][0], /切换文件/)
  }
})

test('a cancelled task-list action cannot navigate back to a live task', async () => {
  const { state, context, stream } = liveWorkspace()
  const request = new AbortController()
  request.abort()
  assert.equal(await context.open({ runId: 'running-drawing' }, request.signal), false)
  assert.equal(state.mode, '我的任务')
  assert.equal(stream.signal.aborted, false)
  assert.equal(state.reads, 0)
})

test('missing task identities cannot bypass the active-operation guard', async () => {
  const { state, context } = liveWorkspace()
  context.drawingJobRef.current = { cadTask: { requestId: 'not-started-yet' } }
  assert.equal(await context.open({}), false)
  assert.equal(state.mode, '我的任务')
  assert.equal(state.reads, 0)
})
