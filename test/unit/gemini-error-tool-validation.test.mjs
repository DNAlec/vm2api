import assert from 'node:assert/strict'
import { EventEmitter } from 'node:events'
import fs from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import { Readable } from 'node:stream'
import test from 'node:test'
import { openTestDatabase } from '../lib/pg-test-db.mjs'
import { RequestLogStore } from '../../src/lib/admin/request-log.mjs'
import { sanitizeErrorDetailsForLog } from '../../src/lib/core/errors.mjs'
import { createGeminiPublicHandler } from '../../src/lib/gemini/routes.mjs'
import { createGeminiScheduler } from '../../src/lib/gemini/scheduler.mjs'
import { readBody } from '../../src/lib/http/respond.mjs'
import { FULL_GEMINI_CAPABILITIES } from '../../src/lib/protocol/gemini-convert.mjs'
import { SchedulerApiError } from '../../src/lib/transport/scheduler-client.mjs'
import { createMockSchedulerRuntime } from '../helpers/mock-scheduler-runtime.mjs'
const model = 'gemini-4-neon-xhigh'
const tools = [{ type: 'function', name: 'known', parameters: { type: 'object', properties: {} } }]
const requestBody = (extra = {}) => ({ model, input: 'synthetic check', tools, ...extra })
const frame = (body) => `data: ${JSON.stringify(body)}\n\n`
function fixture({ frames = [], runtime = createMockSchedulerRuntime(), requestLog } = {}) {
  let calls = 0
  const logs = []
  const scheduler = createGeminiScheduler({
    schedulerRuntime: runtime,
    callHost: async (op, args) => {
      const env = {
        id: args?.id || 'env-validation',
        proxy_id: 'px',
        auth_method: 'oauth',
        auth_state: 'authorized',
        models_discovered: true,
        models: [model],
        capabilities: [...FULL_GEMINI_CAPABILITIES],
      }
      if (op === 'list') return { payload_state: 'installed', environments: [env] }
      if (op === 'get') return env
      throw new Error(`unexpected host operation: ${op}`)
    },
    callHostStream: async () => {
      calls++
      return Object.assign(Readable.from(frames), { statusCode: 200, headers: { 'content-type': 'text/event-stream' } })
    },
    resolveProxy: () => 'socks5h://192.0.2.1:1080',
  })
  const handler = createGeminiPublicHandler({
    scheduler,
    readBody,
    json: (res, status, body) => {
      res.statusCode = status
      res.end(JSON.stringify(body))
    },
    requestLog: requestLog || {
      start: () => ({ request_id: `validation-${logs.length}` }),
      finish: (_ctx, log) => logs.push(log),
    },
  })
  return {
    logs,
    get calls() {
      return calls
    },
    async call(body) {
      const req = Object.assign(new EventEmitter(), {
        method: 'POST',
        url: '/v1/responses',
        body,
        headers: {},
        apiKeyKind: 'managed',
        apiKeyRecord: { id: 'test', group_type: 'gemini' },
      })
      const res = new EventEmitter()
      Object.assign(res, { statusCode: 200, headers: {}, chunks: [], writableEnded: false, headersSent: false })
      res.setHeader = (key, value) => {
        res.headers[key.toLowerCase()] = value
      }
      res.writeHead = (status, headers = {}) => {
        res.statusCode = status
        res.headersSent = true
        Object.assign(res.headers, headers)
      }
      res.write = (data) => {
        res.headersSent = true
        res.chunks.push(String(data))
        return true
      }
      res.end = (data) => {
        if (data) res.write(data)
        res.writableEnded = true
        res.emit('finish')
      }
      await handler(req, res)
      return { status: res.statusCode, headers: res.headers, text: res.chunks.join('') }
    },
  }
}

test('pool exhaustion preserves scheduler explain internally and Retry-After without exposing it', async () => {
  const explain = { excluded: [{ node: 'private-node', reason: 'node_cooldown', detail: 'cooldown_left_ms=30000' }] }
  const runtime = createMockSchedulerRuntime()
  runtime.acquireNode = async () => {
    throw new SchedulerApiError({ status: 429, code: 'pool_exhausted', retryAfterSec: 30, explain })
  }
  const f = fixture({ runtime })
  for (const stream of [false, true]) {
    const res = await f.call(requestBody({ stream }))
    assert.equal(res.status, 429)
    assert.equal(res.headers['retry-after'], '30')
    assert.deepEqual(f.logs.at(-1).hop_meta.scheduler_explain, explain)
    assert.doesNotMatch(res.text, /private-node|node_cooldown|excluded/)
    assert.equal(f.calls, 0)
  }
})

test('normal logs persist exclusion counts and upstream reasons without enabling body capture', async (t) => {
  const dataDir = fs.mkdtempSync(path.join(os.tmpdir(), 'gemini-error-diagnostics-'))
  const testDb = await openTestDatabase({ prefix: 'gemini_error_validation' })
  const store = new RequestLogStore({ dataDir, mode: 'normal', db: testDb.db, forceSyncWrite: true })
  t.after(async () => {
    await testDb.close()
    fs.rmSync(dataDir, { recursive: true, force: true })
  })
  const runtime = createMockSchedulerRuntime()
  runtime.acquireNode = async () => {
    throw new SchedulerApiError({
      status: 429,
      code: 'pool_exhausted',
      retryAfterSec: 30,
      explain: {
        excluded: [
          { node: 'private-node-1', reason: 'node_cooldown' },
          { node: 'private-node-2', reason: 'node_cooldown' },
          { node: 'private-node-3', reason: 'max_concurrency' },
        ],
        prompt_policy: { text: 'private policy' },
      },
    })
  }
  const f = fixture({ runtime, requestLog: store })
  await f.call(requestBody())
  const details = store.db.prepare('SELECT error_details FROM usage_logs').get().error_details
  assert.deepEqual(JSON.parse(details).scheduler_exclusions, { node_cooldown: 2, max_concurrency: 1 })
  assert.doesNotMatch(details, /private-node|private policy/)
  const timeout = fixture({
    requestLog: store,
    frames: [
      frame({
        error: {
          code: 504,
          status: 'DEADLINE_EXCEEDED',
          details: [{ '@type': 'type.googleapis.com/google.rpc.ErrorInfo', reason: 'gemini_inference_timeout' }],
        },
      }),
    ],
  })
  await timeout.call(requestBody())
  const timeoutRow = store.db
    .prepare("SELECT error_details FROM usage_logs WHERE error_code = 'gemini_inference_timeout'")
    .get()
  assert.equal(JSON.parse(timeoutRow.error_details).reason, 'gemini_inference_timeout')
  assert.equal(store.db.prepare('SELECT COUNT(*) AS n FROM request_log_debug').get().n, 0)
})

test('scheduler diagnostic counts are bounded and contain only safe identifiers and positive counts', () => {
  const details = sanitizeErrorDetailsForLog({
    scheduler_exclusions: {
      node_cooldown: 3,
      bad: 'raw detail',
      zero: 0,
      negative: -1,
      'secret with spaces': 1,
      'sk-ant-secret': 1,
    },
  })
  assert.deepEqual(details, { scheduler_exclusions: { node_cooldown: 3 } })
  const bounded = sanitizeErrorDetailsForLog({
    reason: 'x'.repeat(128),
    prior_reason: 'y'.repeat(128),
    upstream_code: 'z'.repeat(128),
    upstream_type: 't'.repeat(128),
    scheduler_exclusions: Object.fromEntries(
      Array.from({ length: 20 }, (_, i) => [`r${i}_${'a'.repeat(60)}`, Number.MAX_SAFE_INTEGER]),
    ),
  })
  assert.ok(Buffer.byteLength(JSON.stringify(bounded)) <= 1024)
  assert.ok(Object.keys(bounded.scheduler_exclusions || {}).length <= 8)
})

for (const upstreamStatus of [null, 400, 502]) {
  test(`parsed parameter schema rejection stays request-scoped (upstream status: ${upstreamStatus})`, async () => {
    const released = []
    const rt = createMockSchedulerRuntime()
    const runtime = {
      ...rt,
      async releaseLease(id, payload) {
        released.push(payload)
        return rt.releaseLease(id, payload)
      },
    }
    const app = fixture({
      runtime,
      frames: [
        frame({
          error: {
            code: 'gemini_inference_failed',
            ...(upstreamStatus ? { upstream_status: upstreamStatus } : {}),
            message:
              'invalid parameter schema: draft2020-12 metaschema validation failed at /required: items at 1 and 3 are equal',
          },
        }),
      ],
    })
    const res = await app.call(requestBody())
    assert.equal(res.status, 400)
    assert.doesNotMatch(res.text, /refusal_guard|上游不支持/)
    assert.equal(app.logs[0].error_code, 'gemini_invalid_request')
    assert.equal(app.calls, 1)
    assert.equal(released.at(-1)?.error_class, 'request_protocol')
  })
}
