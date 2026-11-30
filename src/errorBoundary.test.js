import test, { before, after } from 'node:test'
import assert from 'node:assert/strict'
import { mkdtemp, rm } from 'node:fs/promises'
import { resolve } from 'node:path'
import { pathToFileURL } from 'node:url'
import { rolldown } from 'rolldown'
import React from 'react'
import { renderToStaticMarkup } from 'react-dom/server'

let directory, bundle, ErrorBoundary

before(async () => {
  directory = await mkdtemp(resolve('node_modules/.error-boundary-'))
  bundle = await rolldown({
    input: resolve('src/ErrorBoundary.jsx'),
    external: ['react', 'react/jsx-runtime'],
    transform: { jsx: { runtime: 'automatic' } },
  })
  await bundle.write({ file: resolve(directory, 'boundary.mjs'), format: 'esm' })
  const module = await import(pathToFileURL(resolve(directory, 'boundary.mjs')).href)
  ErrorBoundary = module.default
})

after(async () => {
  await bundle?.close()
  if (directory) await rm(directory, { recursive: true, force: true })
})

test('ErrorBoundary renders children when healthy', () => {
  const html = renderToStaticMarkup(
    React.createElement(ErrorBoundary, { name: '三维视口' }, React.createElement('div', null, '正常内容')),
  )
  assert.match(html, /正常内容/)
  assert.doesNotMatch(html, /遇到异常/)
})

test('ErrorBoundary renders safe Chinese fallback, resets, and clears on resetKey change', () => {
  const err = new Error('SECRET_TOKEN_12345 internal stack detail')
  const derived = ErrorBoundary.getDerivedStateFromError(err)
  assert.equal(derived.error, err)

  const instance = new ErrorBoundary({ name: '三维视口', resetKey: 'k1', children: React.createElement('div', null, '已恢复') })
  instance.state = { error: err, resetKey: 'k1' }
  const fallbackHtml = renderToStaticMarkup(instance.render())
  assert.match(fallbackHtml, /三维视口遇到异常/)
  assert.match(fallbackHtml, /重试/)
  assert.match(fallbackHtml, /刷新页面/)
  assert.doesNotMatch(fallbackHtml, /SECRET_TOKEN_12345/)

  let nextState = null
  instance.setState = (patch) => {
    nextState = typeof patch === 'function' ? patch(instance.state) : patch
  }
  instance.reset()
  assert.deepEqual(nextState, { error: null })

  assert.equal(ErrorBoundary.getDerivedStateFromProps({ resetKey: 'k1' }, instance.state), null)
  assert.deepEqual(
    ErrorBoundary.getDerivedStateFromProps({ resetKey: 'k2' }, instance.state),
    { error: null, resetKey: 'k2' },
  )
})
