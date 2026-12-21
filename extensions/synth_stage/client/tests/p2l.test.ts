// Narrow unit tests for the p2lrt renderer's pure logic (Phase 2 / 3b).
//
// Runs on Node's built-in test runner with native TypeScript stripping:
//   node --test tests/p2l.test.ts
// No bundler, no DOM, no npm test dependency — the modules under test import
// types only, so their runtime surface is plain functions.
import assert from 'node:assert/strict'
import test from 'node:test'

import {
  clampLipLevel,
  joinAssetUrl,
  LIP_LEVEL_MAX,
  lipLevelFromSamples,
  lipLevelFromVisemes,
  resolveClipId,
  resolveExpressionId,
} from '../src/composables/p2l/mapping.ts'

test('clampLipLevel holds the runtime 0..1 range and rests closed on bad input', () => {
  assert.equal(clampLipLevel(-0.5), 0)
  assert.equal(clampLipLevel(0), 0)
  assert.equal(clampLipLevel(0.4), 0.4)
  assert.equal(clampLipLevel(2), LIP_LEVEL_MAX)
  assert.equal(clampLipLevel(Number.NaN), 0)
  assert.equal(clampLipLevel(Number.POSITIVE_INFINITY), 0)
})

test('lipLevelFromVisemes converts the mouth-open viseme to the neutral scalar', () => {
  // The analyser caps mouth-open at 0.7; 0.35 is half-open -> 0.5.
  assert.ok(Math.abs(lipLevelFromVisemes({ A: 0.35 }) - 0.5) < 1e-9)
  assert.equal(lipLevelFromVisemes({}), 0)
  assert.equal(lipLevelFromVisemes({ A: 0.7 }), 1)
  assert.equal(lipLevelFromVisemes({ A: 1 }), 1)
})

test('lipLevelFromSamples is silent at rest, loud at full swing, bounded otherwise', () => {
  const silent = new Uint8Array(256).fill(128)
  assert.equal(lipLevelFromSamples(silent), 0)

  const loud = new Uint8Array(256)
  for (let i = 0; i < loud.length; i++)
    loud[i] = i % 2 === 0 ? 0 : 255
  assert.equal(lipLevelFromSamples(loud), 1)

  const moderate = new Uint8Array(256).fill(134)
  const level = lipLevelFromSamples(moderate)
  assert.ok(level > 0 && level < 1, `expected a bounded level, got ${level}`)
})

test('resolveClipId maps a logical state through clip_map and falls back to idle', () => {
  const model = { clip_map: { idle: 'idle_loop', think: 'think_soft' } }
  assert.equal(resolveClipId(model, 'think'), 'think_soft')
  assert.equal(resolveClipId(model, 'write'), 'idle_loop')
  assert.equal(resolveClipId(null, 'idle'), null)
  assert.equal(resolveClipId(undefined, 'idle'), null)
})

test('resolveExpressionId maps a logical name and returns null when unmapped', () => {
  const model = { expression_map: { happy: 'exp_happy' } }
  assert.equal(resolveExpressionId(model, 'happy'), 'exp_happy')
  assert.equal(resolveExpressionId(model, 'sad'), null)
  assert.equal(resolveExpressionId(null, 'happy'), null)
})

test('joinAssetUrl tolerates a trailing slash on the base', () => {
  assert.equal(joinAssetUrl('/stage/', 'p2l/p2l_runtime.wasm'), '/stage/p2l/p2l_runtime.wasm')
  assert.equal(joinAssetUrl('/stage', '/p2l/p2l_runtime.wasm'), '/stage/p2l/p2l_runtime.wasm')
  assert.equal(joinAssetUrl('/', 'p2l/p2l.js'), '/p2l/p2l.js')
})
