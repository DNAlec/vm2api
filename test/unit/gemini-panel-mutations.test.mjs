import assert from 'node:assert/strict'
import test from 'node:test'
import { createGeminiPanelHandler } from '../../src/lib/gemini/routes.mjs'
import { createGeminiSlotPrefs } from '../../src/lib/gemini/slot-prefs.mjs'
import { SupplierTagStore } from '../../src/lib/afo/supplier-tags.mjs'

function fixture({ failHost = () => false, authMethod = 'api_key' } = {}) {
  const id = 'gemini-old'
  const owners = new Map([[id, 'tenant-a']])
  const prefs = createGeminiSlotPrefs()
  prefs.patch(id, { schedulable: false, display_name: 'original', schedule_level: 7 })
  prefs.markUnschedulable(id, 'reauth_required')
  const tags = new SupplierTagStore()
  tags.set('gemini', id, { supplier_id: 'supplier-a' })
  const original = {
    id,
    name: 'old',
    proxy_id: 'proxy-platform',
    max_concurrency: 1,
    auth_method: authMethod,
    auth_state: 'authorized',
    models: ['gemini-3-pro'],
    models_discovered: true,
    ...(authMethod === 'oauth' ? { crag_license: { seat_required: true, valid: true } } : {}),
  }
  const envs = new Map([[id, original]])
  const calls = []
  const clearedRestrictions = []
  const releasedSeats = []
  const ensuredSeats = []
  const boundSeats = []
  const panel = createGeminiPanelHandler({
    json: (_, status, body) => ({ status, body }),
    readBody: async (req) => req.body,
    proxyPool: () => ({
      snapshot: () => ({
        proxies: ['proxy-platform', 'proxy-next'].map((id) => ({
          id,
          enabled: true,
          status: 'ok',
          owner_user_id: null,
        })),
      }),
      getProxyByIdWithAuth: () => ({ url: 'socks5h://192.0.2.1:1080' }),
    }),
    geminiSlotPrefs: prefs,
    supplierTagStore: tags,
    geminiOwnersRepo: {
      getOwner: (id) => owners.get(id),
      setOwner: (id, owner) => owners.set(id, owner),
      remove: (id) => owners.delete(id),
    },
    geminiScheduler: { clearRestriction: (id) => clearedRestrictions.push(id), invalidateCatalogCache() {} },
    cragSubscription: {
      releaseEnvironment: async (id) => {
        releasedSeats.push(id)
        const env = envs.get(id)
        envs.set(id, { ...env, crag_license: { seat_required: true, valid: false, code: 'license_required' } })
      },
      ensureEnvironmentSeat: async (id, { env = null } = {}) => {
        ensuredSeats.push(id)
        // Match subscription.ensureEnvironmentSeat: an explicitly supplied
        // snapshot takes precedence, and a valid license skips auto-binding.
        const target = env ?? envs.get(id)
        if (!target || target.auth_method === 'api_key' || target.crag_license?.valid === true) {
          return { bound: false }
        }
        if (!envs.has(id)) throw new Error('environment not found')
        boundSeats.push(id)
        envs.set(id, { ...envs.get(id), crag_license: { seat_required: true, valid: true } })
        return { bound: true }
      },
    },
    callHost: async (op, payload) => {
      calls.push({ op, ...payload })
      if (await failHost(op, payload, envs))
        throw Object.assign(new Error('host disconnected'), { status: 503, code: 'gemini_host_unavailable' })
      if (op === 'get') return envs.get(payload.id)
      if (op === 'create') {
        const created = { ...original, ...payload, id: 'gemini-new' }
        envs.set(created.id, created)
        return created
      }
      if (op === 'delete') {
        envs.delete(payload.id)
        return {}
      }
      if (op === 'proxy-bind' || op === 'concurrency-set') {
        const changed = { ...envs.get(payload.id), ...payload }
        envs.set(payload.id, changed)
        return changed
      }
      throw new Error(op)
    },
  })
  return {
    id,
    owners,
    prefs,
    tags,
    envs,
    calls,
    clearedRestrictions,
    releasedSeats,
    ensuredSeats,
    boundSeats,
    request: (body, action = '', method = 'PATCH') =>
      panel({ method, body }, { setHeader() {} }, `/api/panel/gemini/environments/${id}${action}`),
  }
}

for (const [label, body, action] of [
  ['invalid proxy', { proxy_id: 'bad proxy' }, ''],
  ['invalid supplier', { supplier: [] }, ''],
  ['invalid supplier action', { supplier: [] }, '/supplier'],
  ['invalid owner supplier action', { owner_user_id: '   ' }, '/supplier'],
]) {
  test(`rejected ${label} preserves owner and account metadata`, async () => {
    const f = fixture()
    const before = f.prefs.get(f.id)
    const result = await f.request({ owner_user_id: 'tenant-b', name: 'changed', schedulable: true, ...body }, action)
    assert.equal(result.status, 400)
    assert.equal(f.owners.get(f.id), 'tenant-a')
    assert.deepEqual(f.prefs.get(f.id), before)
    assert.equal(f.tags.get('gemini', f.id).supplier_id, 'supplier-a')
    assert.equal(
      f.calls.some((c) => c.op !== 'get'),
      false,
    )
  })
}

for (const failingOp of ['get', 'proxy-bind', 'concurrency-set']) {
  test(`PATCH ${failingOp} failure preserves owner and account metadata`, async () => {
    const f = fixture({ failHost: (op) => op === failingOp })
    const before = f.prefs.get(f.id)
    const result = await f.request({
      owner_user_id: 'tenant-b',
      name: 'changed',
      supplier_id: 'supplier-b',
      proxy_id: 'proxy-next',
      max_concurrency: 2,
    })
    assert.equal(result.status, 503)
    assert.equal(f.owners.get(f.id), 'tenant-a')
    assert.deepEqual(f.prefs.get(f.id), before)
    assert.equal(f.tags.get('gemini', f.id).supplier_id, 'supplier-a')
  })
}

for (const failedCompensation of [false, true]) {
  test(`import delete failure preserves original isolation; compensation failure=${failedCompensation}`, async () => {
    const f = fixture({
      failHost: (op, payload) => op === 'delete' && (payload.id === 'gemini-old' || failedCompensation),
    })
    const before = f.prefs.get(f.id)
    const result = await f.request({ auth_method: 'api_key', api_key: 'a'.repeat(30) }, '/import', 'POST')
    assert.equal(result.status, 503)
    assert.equal(f.envs.has(f.id), true)
    assert.equal(f.owners.get(f.id), 'tenant-a')
    assert.deepEqual(f.prefs.get(f.id), before)
    assert.equal(f.tags.get('gemini', f.id).supplier_id, 'supplier-a')
    assert.equal(f.clearedRestrictions.includes(f.id), false)
    assert.deepEqual(f.releasedSeats, [])
    assert.equal(f.envs.has('gemini-new'), failedCompensation)
    if (failedCompensation) {
      assert.equal(f.owners.get('gemini-new'), 'tenant-a')
      assert.equal(f.prefs.get('gemini-new').schedulable, false)
    } else {
      assert.equal(f.owners.has('gemini-new'), false)
      assert.equal(f.tags.get('gemini', 'gemini-new'), null)
    }
  })
}

test('successful PATCH commits host changes and validated metadata', async () => {
  const f = fixture()
  const result = await f.request({
    owner_user_id: 'tenant-b',
    name: 'changed',
    supplier_id: 'supplier-b',
    proxy_id: 'proxy-next',
    max_concurrency: 2,
    schedulable: true,
  })
  assert.equal(result.status, 200)
  assert.equal(f.owners.get(f.id), 'tenant-b')
  assert.equal(f.prefs.get(f.id).display_name, 'changed')
  assert.equal(f.prefs.get(f.id).schedulable, true)
  assert.equal(f.prefs.get(f.id).unschedulable, null)
  assert.equal(f.tags.get('gemini', f.id).supplier_id, 'supplier-b')
  assert.equal(f.envs.get(f.id).proxy_id, 'proxy-next')
  assert.equal(f.envs.get(f.id).max_concurrency, 2)
})

test('successful import removes old metadata only after host deletion and restores scheduling preference', async () => {
  const f = fixture()
  f.prefs.patch(f.id, { schedulable: true })
  const result = await f.request({ auth_method: 'api_key', api_key: 'a'.repeat(30) }, '/import', 'POST')
  assert.equal(result.status, 200)
  assert.equal(f.envs.has(f.id), false)
  assert.equal(f.owners.has(f.id), false)
  assert.equal(f.owners.get('gemini-new'), 'tenant-a')
  assert.equal(f.prefs.get('gemini-new').schedulable, true)
  assert.equal(f.prefs.get('gemini-new').display_name, 'original')
  assert.equal(f.tags.get('gemini', 'gemini-new').supplier_id, 'supplier-a')
  assert.deepEqual(f.clearedRestrictions, [f.id])
})

test('failed second host mutation rolls back the first before restoring scheduling', async () => {
  const f = fixture({ failHost: (op, payload) => op === 'concurrency-set' && payload.max_concurrency === 2 })
  f.prefs.patch(f.id, { schedulable: true })
  const before = f.prefs.get(f.id)
  const result = await f.request({ owner_user_id: 'tenant-b', proxy_id: 'proxy-next', max_concurrency: 2 })
  assert.equal(result.status, 503)
  assert.equal(f.envs.get(f.id).proxy_id, 'proxy-platform')
  assert.equal(f.envs.get(f.id).max_concurrency, 1)
  assert.equal(f.owners.get(f.id), 'tenant-a')
  assert.deepEqual(f.prefs.get(f.id), before)
})

test('uncertain host rollback leaves an enabled account off under its original owner', async () => {
  const f = fixture({
    failHost: (op, payload) =>
      op === 'concurrency-set' || (op === 'proxy-bind' && payload.proxy_id === 'proxy-platform'),
  })
  f.prefs.patch(f.id, { schedulable: true })
  const result = await f.request({ owner_user_id: 'tenant-b', proxy_id: 'proxy-next', max_concurrency: 2 })
  assert.equal(result.status, 503)
  assert.equal(f.envs.get(f.id).proxy_id, 'proxy-next')
  assert.equal(f.owners.get(f.id), 'tenant-a')
  assert.equal(f.prefs.get(f.id).schedulable, false)
})

test('successful supplier action commits attribution and ownership together', async () => {
  const f = fixture()
  const result = await f.request({ owner_user_id: 'tenant-b', supplier_id: 'supplier-b' }, '/supplier')
  assert.equal(result.status, 200)
  assert.equal(f.owners.get(f.id), 'tenant-b')
  assert.equal(f.tags.get('gemini', f.id).supplier_id, 'supplier-b')
})

test('lost old-delete response keeps the replacement off instead of deleting both copies', async () => {
  const f = fixture({
    failHost: (op, payload, envs) => {
      if (op !== 'delete' || payload.id !== 'gemini-old') return false
      envs.delete(payload.id)
      return true
    },
  })
  const result = await f.request({ auth_method: 'api_key', api_key: 'a'.repeat(30) }, '/import', 'POST')
  assert.equal(result.status, 503)
  assert.equal(f.envs.has(f.id), false)
  assert.equal(f.envs.has('gemini-new'), true)
  assert.equal(f.owners.get('gemini-new'), 'tenant-a')
  assert.equal(f.prefs.get('gemini-new').schedulable, false)
  assert.equal(
    f.calls.some((c) => c.op === 'delete' && c.id === 'gemini-new'),
    false,
  )
})

test('failed OAuth replacement restores the released old seat using fresh host state', async () => {
  const f = fixture({ authMethod: 'oauth', failHost: (op, payload) => op === 'delete' && payload.id === 'gemini-old' })
  const result = await f.request({ auth_method: 'api_key', api_key: 'a'.repeat(30) }, '/import', 'POST')
  assert.equal(result.status, 503)
  assert.deepEqual(f.releasedSeats, [f.id])
  assert.deepEqual(f.ensuredSeats, [f.id])
  assert.deepEqual(f.boundSeats, [f.id])
  assert.equal(f.envs.get(f.id).crag_license.valid, true)
  assert.equal(f.owners.get(f.id), 'tenant-a')
  assert.equal(f.prefs.get(f.id).schedulable, false)
})

test('lost OAuth delete response does not bind a seat for the deleted old environment', async () => {
  const f = fixture({
    authMethod: 'oauth',
    failHost: (op, payload, envs) => {
      if (op !== 'delete' || payload.id !== 'gemini-old') return false
      envs.delete(payload.id)
      return true
    },
  })
  const result = await f.request({ auth_method: 'api_key', api_key: 'a'.repeat(30) }, '/import', 'POST')
  assert.equal(result.status, 503)
  assert.deepEqual(f.releasedSeats, [f.id])
  assert.deepEqual(f.boundSeats, [])
  assert.equal(f.envs.has(f.id), false)
  assert.equal(f.envs.has('gemini-new'), true)
  assert.equal(f.prefs.get('gemini-new').schedulable, false)
})

for (const [action, method, body] of [
  ['', 'PATCH', { schedulable: false }],
  ['/schedulable', 'POST', { schedulable: false }],
  ['/prefs', 'PATCH', { name: 'later edit', schedule_level: 9 }],
]) {
  test(`an in-flight host edit cannot overwrite a later ${action || 'PATCH'} update`, async () => {
    const started = Promise.withResolvers()
    const proceed = Promise.withResolvers()
    const f = fixture({
      failHost: async (op, payload) => {
        if (op === 'concurrency-set' && payload.max_concurrency === 2) {
          started.resolve()
          await proceed.promise
        }
        return false
      },
    })
    f.prefs.patch(f.id, { schedulable: true })
    const first = f.request({ max_concurrency: 2 })
    await started.promise
    const later = f.request(body, action, method)
    await new Promise((resolve) => setImmediate(resolve))
    proceed.resolve()
    assert.equal((await first).status, 200)
    assert.equal((await later).status, 200)
    if (action === '/prefs') {
      assert.equal(f.prefs.get(f.id).display_name, 'later edit')
      assert.equal(f.prefs.get(f.id).schedule_level, 9)
    } else {
      assert.equal(f.prefs.get(f.id).schedulable, false)
    }
  })
}
