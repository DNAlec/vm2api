import test from 'node:test'
import assert from 'node:assert/strict'
import { execFile } from 'node:child_process'
import fs from 'node:fs'
import http from 'node:http'
import os from 'node:os'
import path from 'node:path'
import { promisify } from 'node:util'

import { resolveDrainTimeoutMs } from '../../src/lib/http/graceful-shutdown.mjs'

const exec = promisify(execFile)
const composePath = path.resolve(import.meta.dirname, '../../docker-compose.yml')
const script = path.resolve(import.meta.dirname, '../../scripts/panel-upgrade.sh')

const FAKE_DOCKER = String.raw`#!/usr/bin/env node
const fs = require('node:fs')
const { spawnSync } = require('node:child_process')
const args = process.argv.slice(2)
const release = process.env.TEST_RELEASE || 'v1.2.7'
const recorded = [...args]
if (process.env.DOCKER_DEFAULT_PLATFORM) {
  recorded.push('--docker-default-platform', process.env.DOCKER_DEFAULT_PLATFORM)
}
fs.appendFileSync(process.env.TEST_LOG, JSON.stringify(recorded) + '\n')
if (args[0] === 'compose') {
  const envFiles = args.filter((_, i) => args[i - 1] === '--env-file')
  if (!envFiles.length) envFiles.push('.env')
  const inputs = envFiles.flatMap((f) => fs.readFileSync(f, 'utf8').split('\n')).reverse()
  const setting = (key) => {
    const line = inputs.find((s) => new RegExp('^\\s*(?:export\\s+)?' + key + '\\s*=').test(s))
    return line ? line.slice(line.indexOf('=') + 1).trim().replace(/^['"]|['"]$/g, '') : ''
  }
  if (args.includes('--environment')) {
    if (process.env.FAIL_DB_CONFIG === '1') process.exit(1)
    console.log(process.env.RESOLVED_DB_SETTINGS || '')
    console.log('VM2API_IMAGE=' + setting('VM2API_IMAGE'))
    process.exit(0)
  }
  if (args.includes('build') && process.env.STAGE_DURING_BUILD === '1') {
    fs.writeFileSync('docker-compose.build.yml', 'old compose\n')
    const r = spawnSync('git', ['add', 'docker-compose.build.yml'])
    process.exit(r.status === 0 ? 1 : 2)
  }
  if (args.includes('build') && process.env.FAIL_BUILD === '1') process.exit(1)
  if (args.includes('build') && process.env.STAGE_DURING_BUILD === '1') {
    fs.writeFileSync('docker-compose.build.yml', 'old compose\n')
    const staged = spawnSync('git', ['add', 'docker-compose.build.yml'])
    process.exit(staged.status === 0 ? 1 : 2)
  }
  if (args.includes('pull') && process.env.FAIL_PULL === '1') process.exit(1)
  if (args.includes('pull') && process.env.EXPECT_PULL_TAG && process.env.VM2API_IMAGE_TAG !== process.env.EXPECT_PULL_TAG) process.exit(1)
  if (args.includes('pull') && process.env.EXPECT_PULL_IMAGE && process.env.VM2API_IMAGE !== process.env.EXPECT_PULL_IMAGE) process.exit(1)
  if (args.includes('pull') && process.env.EXPECT_NO_IMAGE_OVERRIDE === '1' && process.env.VM2API_IMAGE) process.exit(1)
  if (args.includes('up') && process.env.VM2API_IMAGE_TAG && process.env.FAIL_UP === '1') {
    if (process.env.PARTIAL_UP === '1') {
      fs.writeFileSync(process.env.CONTAINER_ID, 'new-id')
      if (process.env.STALE_BACKEND !== '1') fs.writeFileSync(process.env.BOOT_VERSION, release)
    }
    process.exit(1)
  }
  if ((args.includes('config') || (args.includes('up') && process.env.VM2API_IMAGE_TAG)) && process.env.EXPECT_TARGET_TAG && process.env.VM2API_IMAGE_TAG !== process.env.EXPECT_TARGET_TAG) process.exit(1)
  if ((args.includes('config') || (args.includes('up') && process.env.VM2API_IMAGE_TAG)) && process.env.EXPECT_TARGET_IMAGE && process.env.VM2API_IMAGE !== process.env.EXPECT_TARGET_IMAGE) process.exit(1)
  if (args.includes('config')) {
    if (process.env.FAIL_CONFIG === '1') process.exit(1)
    const volumes = process.env.HAS_CRAG_BIND === '1' ? [{ target: '/run/crag-host-machine-id' }] : []
    const image = process.env.PINNED_IMAGE || (process.env.VM2API_IMAGE || setting('VM2API_IMAGE') || 'test/vm2api') + ':' + (process.env.VM2API_IMAGE_TAG || setting('VM2API_IMAGE_TAG'))
    const environment = Object.fromEntries((process.env.RESOLVED_DB_SETTINGS || '').split('\n').filter(s => s.includes('=')).map(s => [s.slice(0, s.indexOf('=')), s.slice(s.indexOf('=')+1)]))
    if (process.env.OVERRIDE_DRIVER) environment.VM2API_DB_DRIVER = process.env.OVERRIDE_DRIVER
    console.log(JSON.stringify({ services: { vm2api: { volumes, image, environment } } }))
  }
  if (args.includes('up') && process.env.SAME_CONTAINER !== '1') {
    fs.writeFileSync(process.env.CONTAINER_ID, 'new-id')
    if (process.env.STALE_BACKEND !== '1') fs.writeFileSync(process.env.BOOT_VERSION, release)
  }
} else if (args[0] === 'image' && args[1] === 'inspect') {
  console.log(release)
} else if (args[0] === 'inspect') {
  if (args.includes('{{.Image}}')) console.log(fs.readFileSync(process.env.BOOT_VERSION, 'utf8'))
  else console.log(fs.readFileSync(process.env.CONTAINER_ID, 'utf8'))
} else if (args[0] === 'exec') {
  const interactive = args[1] === '-i'
  const fullCmd = args.slice(interactive ? 3 : 2)
  const cmd = args.slice(interactive ? 4 : 3)
  if (fullCmd[0] === 'test' && fullCmd[1] === '-f' && String(fullCmd[2]).includes('update-crag.mjs')) {
    process.exit(process.env.HAS_UPDATE_CRAG === '1' ? 0 : 1)
  }
  if (fullCmd[0] === 'test' && fullCmd[1] === '-f' && String(fullCmd[2]).includes('fetch-payload.mjs')) {
    process.exit(process.env.HAS_FETCH_PAYLOAD === '1' ? 0 : 1)
  }
  if (fullCmd[0] === 'test' && fullCmd[1] === '-f' && String(fullCmd[2]).includes('vm-maintain.mjs')) {
    process.exit(process.env.HAS_VM_MAINTAIN === '1' ? 0 : 1)
  }
  if (fullCmd[0] === 'node' && String(fullCmd[1]).includes('update-crag.mjs')) {
    process.exit(process.env.FAIL_UPDATE_CRAG === '1' ? 1 : 0)
  }
  if (fullCmd[0] === 'node' && String(fullCmd[1]).includes('fetch-payload.mjs')) {
    if (fullCmd.includes('--check')) {
      process.exit(process.env.CRAG_OS_UP_TO_DATE === '1' ? 0 : 1)
    }
    process.exit(process.env.FAIL_FETCH_PAYLOAD === '1' ? 1 : 0)
  }
  if (cmd.some((part) => String(part).includes('fleet-services.mjs'))) process.exit(0)
  if (fullCmd[0] === 'node' && String(fullCmd[1]).includes('vm-maintain.mjs')) {
    process.exit(process.env.FAIL_VM_MAINTAIN === '1' ? 1 : 0)
  }
  const result = spawnSync(process.execPath, cmd, { stdio: 'inherit' })
  process.exit(result.status ?? 1)
} else { process.exit(2) }
`

async function runUpgrade({
  source = true,
  arch = 'amd64',
  override,
  env = {},
  initialEnv,
  linkedEnv = false,
  envDirectoryChange,
  sqlite = false,
  conflictingCompose = false,
  projectEnvFiles = [],
  tag = 'v1.2.7',
  dotEnvExtra = '',
  conflict,
  cleanRouting = false,
  routingConflict = false,
  originRemote = false,
  linkedEnvChange = false,
  gitFile = false,
} = {}) {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), 'vm2api-upgrade space-'))
  const bin = path.join(root, 'fake-bin')
  const log = path.join(root, 'calls.jsonl')
  const bootVersion = path.join(root, 'boot-version')
  const containerId = path.join(root, 'container-id')
  const server = http.createServer((req, res) => {
    res.setHeader('Content-Type', 'application/json')
    if (req.url === '/health') {
      res.end('{"status":"ok"}')
    } else if (req.url === '/api/panel/version' && req.headers.authorization === 'Bearer test-key') {
      const reported = fs.readFileSync(bootVersion, 'utf8')
      if (env.VERSION_UNAVAILABLE && reported === tag) return res.writeHead(503).end('{}')
      res.end(
        JSON.stringify({
          ok: true,
          data: {
            current_tag: env.LEGACY_VERSION_FIELD ? '' : reported,
            current: reported.slice(1),
          },
        }),
      )
    } else if (req.url === '/api/panel/vms' && req.headers.authorization === 'Bearer test-key') {
      res.end(
        JSON.stringify({
          ok: true,
          data:
            env.LEGACY_SLOT_LIST === '1'
              ? [{ id: 'vm-01', status: 'running' }]
              : { items: env.NO_SLOTS === '1' ? [] : [{ id: 'vm-01', status: 'running' }] },
        }),
      )
    } else if (req.url === '/api/panel/vms/vm-01' && req.headers.authorization === 'Bearer test-key') {
      const upgraded = fs.readFileSync(bootVersion, 'utf8') === tag
      const broken = env.PREEXISTING_SLOT_FAILURE === '1' || (upgraded && env.BROKEN_SLOT === '1')
      res.end(
        JSON.stringify({
          ok: true,
          data: {
            kernel: {
              rust_health: {
                status: broken ? 401 : 200,
                process_up: !broken,
                healthy: true,
                reachable: !broken && env.BUSY_SLOT !== '1',
                ready_slots: env.BUSY_SLOT === '1' ? 0 : 20,
              },
            },
          },
        }),
      )
    } else {
      res.writeHead(401).end('{}')
    }
  })
  try {
    fs.mkdirSync(bin)
    fs.writeFileSync(path.join(bin, 'docker'), FAKE_DOCKER, { mode: 0o755 })
    const realGit = (await exec('sh', ['-c', 'command -v git'])).stdout.trim()
    const git = (...args) => exec(realGit, ['-C', root, ...args])
    fs.writeFileSync(
      path.join(bin, 'git'),
      `#!/usr/bin/env node
const args = process.argv.slice(2)
require('node:fs').appendFileSync(process.env.TEST_LOG, JSON.stringify(['git', ...args]) + '\\n')
const result = require('node:child_process').spawnSync(${JSON.stringify(realGit)}, args, { stdio: 'inherit' })
process.exit(result.status ?? 1)
`,
      { mode: 0o755 },
    )
    fs.writeFileSync(path.join(bin, 'sleep'), '#!/bin/sh\nexit 0\n', { mode: 0o755 })
    fs.writeFileSync(path.join(root, 'VERSION'), '1.2.6\n')
    fs.writeFileSync(bootVersion, 'v1.2.6')
    fs.writeFileSync(containerId, 'old-id')
    if (linkedEnv) {
      fs.mkdirSync(path.join(root, 'config'))
      fs.writeFileSync(path.join(root, 'config/production.env'), '', { mode: 0o640 })
      fs.symlinkSync('config/production.env', path.join(root, '.env'))
      fs.writeFileSync(path.join(root, '.env.bak'), 'existing operator backup\n')
    }
    fs.writeFileSync(path.join(root, '.env'), initialEnv ?? `VM2API_ADMIN_PASSWORD=keep-me\nVM2API_IMAGE_TAG=v1.2.6\n${dotEnvExtra}`)
    if (envDirectoryChange) {
      for (const dir of ['profiles', 'tenant one', 'tenant two']) fs.mkdirSync(path.join(root, dir))
      fs.symlinkSync('profiles/current', path.join(root, 'active'))
      fs.symlinkSync('../tenant one', path.join(root, 'profiles/current'))
      fs.writeFileSync(path.join(root, 'tenant two/production.env'), 'TENANT=two\n')
    }
    for (const [file, content] of projectEnvFiles) fs.writeFileSync(path.join(root, file), content)
    if (sqlite) {
      fs.mkdirSync(path.join(root, 'data'), { recursive: true })
      fs.writeFileSync(path.join(root, 'data/kin.db'), 'sqlite-placeholder')
    }
    fs.mkdirSync(path.join(root, 'src/config'), { recursive: true })
    fs.writeFileSync(path.join(root, 'src/config/routing.json'), 'operator config\n')
    fs.writeFileSync(
      path.join(root, 'src/config/claude-code-spec.json'),
      JSON.stringify({ claude_version: '2.1.321' }) + '\n',
    )
    fs.writeFileSync(path.join(root, 'docker-compose.build.yml'), 'old compose\n')
    if (source) {
      await git('init', '-q', '-b', 'production')
      await git('config', 'user.name', 'Fixture')
      await git('config', 'user.email', 'fixture@invalid')
      if (originRemote) {
        // A mirror install: the official URL is unreachable and only `origin` works.
        await git('remote', 'add', 'origin', root)
        await git('config', 'url./nonexistent/.insteadOf', 'https://github.com/dofastted/vm2api.git')
      } else {
        await git('config', 'url.' + root + '.insteadOf', 'https://github.com/dofastted/vm2api.git')
      }
      fs.writeFileSync(path.join(root, '.gitignore'), 'operator.conf\n')
      fs.writeFileSync(path.join(root, '.dockerignore'), '*.md\n')
      fs.writeFileSync(path.join(root, 'Dockerfile'), 'FROM scratch\n')
      fs.writeFileSync(path.join(root, 'src/config/agy-acp-spec.json'), 'old Gemini protocol\n')
      fs.writeFileSync(path.join(root, 'src/config/routing.json'), 'old routing\n')
      if (linkedEnvChange) {
        fs.mkdirSync(path.join(root, 'a'))
        fs.mkdirSync(path.join(root, 'b'))
        fs.writeFileSync(path.join(root, 'a/config.env'), fs.readFileSync(path.join(root, '.env')))
        fs.writeFileSync(path.join(root, 'b/config.env'), 'WRONG_TENANT=1\n')
        fs.rmSync(path.join(root, '.env'))
        fs.symlinkSync('a', path.join(root, 'active'))
        fs.symlinkSync('active/config.env', path.join(root, '.env'))
        await git('add', '.env', 'active', 'a', 'b')
      }
      await git('add', 'src/config', 'VERSION', '.gitignore', '.dockerignore', 'Dockerfile', 'docker-compose.build.yml')
      await git('commit', '-qm', 'old release')
      await git('checkout', '--detach')
      fs.writeFileSync(path.join(root, 'VERSION'), '1.2.7\n')
      fs.writeFileSync(path.join(root, 'src/config/agy-acp-spec.json'), 'new Gemini protocol\n')
      fs.writeFileSync(path.join(root, 'src/config/claude-code-spec.json'), '{"claude_version":"2.1.337"}\n')
      fs.writeFileSync(path.join(root, 'docker-compose.build.yml'), 'new compose\n')
      // Keep the routing file unchanged so an ordinary operator edit can carry.
      if (cleanRouting || routingConflict) fs.writeFileSync(path.join(root, 'src/config/routing.json'), 'new routing\n')
      if (linkedEnvChange) {
        fs.unlinkSync(path.join(root, 'active'))
        fs.symlinkSync('b', path.join(root, 'active'))
      }
      if (conflict === 'ignored') {
        fs.writeFileSync(path.join(root, 'operator.conf'), 'release\n')
        await git('add', '-f', 'operator.conf')
      }
      await git('add', '-u')
      await git('commit', '-qm', 'new release')
      await git('tag', 'v1.2.7')
      await git('checkout', 'production')
      if (!cleanRouting || routingConflict) {
        fs.writeFileSync(path.join(root, 'src/config/routing.json'), 'operator config\n')
      }
      if (conflict === 'ignored') fs.writeFileSync(path.join(root, 'operator.conf'), 'operator secret\n')
      if (conflict === 'staged') {
        fs.writeFileSync(path.join(root, 'docker-compose.build.yml'), 'new compose\n')
        await git('add', 'docker-compose.build.yml')
      }
      if (gitFile) {
        fs.renameSync(path.join(root, '.git'), path.join(root, '.git-real'))
        fs.writeFileSync(path.join(root, '.git'), 'gitdir: .git-real\n')
      }
    }
    await new Promise((resolve) => server.listen(0, '127.0.0.1', resolve))
    const args = [
      script,
      root,
      'custom-stack',
      'custom-control',
      'old-id',
      tag,
      arch,
      ...projectEnvFiles.flatMap(([file]) => ['--env-file', path.join(root, file)]),
      path.join(root, 'docker-compose.yml'),
      path.join(root, override || 'docker-compose.override.yml'),
    ]
    let result
    try {
      result = {
        ...(await exec('sh', args, {
          env: {
            ...process.env,
            PATH: `${bin}:${process.env.PATH}`,
            TMPDIR: root,
            TEST_LOG: log,
            BOOT_VERSION: bootVersion,
            CONTAINER_ID: containerId,
            TEST_RELEASE: tag,
            PORT: String(server.address().port),
            VM2API_API_KEY: 'test-key',
            // The probe paces itself to `KIN_RATE_REFILL` requests per second,
            // one by default. The fake-bin `sleep` shim only removes the retry
            // loop's own wait, so a verification that exhausts all 45 attempts
            // spent ~52s inside that pacing alone and blew the timeout below.
            KIN_RATE_REFILL: '1000',
            ...env,
          },
          timeout: 20000,
        })),
        code: 0,
      }
    } catch (error) {
      result = { code: error.code, stderr: error.stderr, stdout: error.stdout }
    }
    return {
      ...result,
      root,
      calls: fs.existsSync(log) ? fs.readFileSync(log, 'utf8').trim().split('\n').map(JSON.parse) : [],
      env: fs.readFileSync(path.join(root, '.env'), 'utf8'),
      projectEnv: projectEnvFiles.map(([file]) => fs.readFileSync(path.join(root, file), 'utf8')),
      version: fs.readFileSync(path.join(root, 'VERSION'), 'utf8'),
      bootVersion: fs.readFileSync(bootVersion, 'utf8'),
      head: source ? (await git('branch', '--show-current')).stdout.trim() : null,
      isLinkedEnv: fs.lstatSync(path.join(root, '.env')).isSymbolicLink(),
      envTarget: fs.existsSync(path.join(root, '.env')) ? fs.readFileSync(fs.realpathSync(path.join(root, '.env')), 'utf8') : '',
      envBackup: fs.existsSync(path.join(root, '.env.bak')) ? fs.readFileSync(path.join(root, '.env.bak'), 'utf8') : '',
      envMode: fs.existsSync(path.join(root, '.env')) ? fs.statSync(fs.realpathSync(path.join(root, '.env'))).mode & 0o777 : null,
      composeIndex: source ? (await git('show', ':docker-compose.build.yml')).stdout : null,
      composeWork: fs.readFileSync(path.join(root, 'docker-compose.build.yml'), 'utf8'),
      agy: source ? fs.readFileSync(path.join(root, 'src/config/agy-acp-spec.json'), 'utf8') : null,
      ignore: source ? fs.readFileSync(path.join(root, '.dockerignore'), 'utf8') : null,
      temporaryIgnore: fs.existsSync(path.join(root, 'Dockerfile.dockerignore')),
      operatorFile: fs.existsSync(path.join(root, 'operator.conf'))
        ? fs.readFileSync(path.join(root, 'operator.conf'), 'utf8')
        : null,
      routing: fs.readFileSync(path.join(root, 'src/config/routing.json'), 'utf8'),
      claudeCodeSpec: fs.existsSync(path.join(root, 'src/config/claude-code-spec.json'))
        ? fs.readFileSync(path.join(root, 'src/config/claude-code-spec.json'), 'utf8')
        : '',
      cragOverlays: fs
        .readdirSync(root)
        .filter((file) => file.startsWith('.vm2api-crag-host-machine-id.'))
        .map((file) => ({ file, content: fs.readFileSync(path.join(root, file), 'utf8') })),
    }
  } finally {
    await new Promise((resolve) => server.close(resolve))
    fs.rmSync(root, { recursive: true, force: true })
  }
}

test('source upgrade builds the backend, preserves overrides, recreates it, and verifies its HTTP version', async () => {
  const result = await runUpgrade()
  assert.equal(result.code, 0, result.stderr)
  const build = result.calls.find((args) => args.includes('build'))
  assert.deepEqual(
    build.filter((file, i) => build[i - 1] === '-f'),
    [
      path.join(result.root, 'docker-compose.yml'),
      path.join(result.root, 'docker-compose.override.yml'),
      path.join(result.root, 'docker-compose.build.yml'),
    ],
  )
  assert.ok(build.includes('--project-name'))
  assert.ok(build.includes('custom-stack'))
  const up = result.calls.find((args) => args.includes('up'))
  assert.ok(up.includes('--force-recreate'))
  assert.ok(up.includes('--no-deps'))
  const timeoutIdx = up.indexOf('-t')
  assert.ok(
    timeoutIdx !== -1,
    'panel upgrade must pass an explicit stop timeout so pre-existing containers are not SIGKILLed at 10s',
  )
  assert.equal(up[timeoutIdx + 1], '45')
  assert.ok(up.includes('vm2api'))
  assert.ok(result.calls.some((args) => args[0] === 'exec'))
  assert.ok(
    result.calls.some(
      (args) =>
        args[0] === 'git' &&
        args[1] === 'fetch' &&
        args.includes('https://github.com/dofastted/vm2api.git') &&
        args.includes('refs/tags/v1.2.7'),
    ),
  )
  assert.ok(
    result.calls.some(
      (args) => args[0] === 'git' && args[1] === 'checkout' && args.includes('--detach') && !args.includes('-f'),
    ),
  )
  assert.match(result.stdout, /restarted and verified at v1\.2\.7/)
  assert.match(result.env, /VM2API_ADMIN_PASSWORD=keep-me/)
  assert.equal(result.routing, 'operator config\n', 'release checkout must preserve live routing config')
})

test('failed backend build never replaces the running control plane', async () => {
  const result = await runUpgrade({ env: { FAIL_BUILD: '1' } })
  assert.equal(result.code, 1)
  assert.ok(!result.calls.some((args) => args.includes('up')))
  assert.equal(result.head, 'production')
  assert.equal(result.version, '1.2.6\n')
  assert.equal(result.agy, 'old Gemini protocol\n')
  assert.equal(result.routing, 'operator config\n')
  assert.equal(result.ignore, '*.md\n')
  assert.equal(result.temporaryIgnore, false)
  assert.match(result.env, /VM2API_ADMIN_PASSWORD=keep-me/)
})

test('source release defaults advance without overwriting local configuration', async () => {
  const result = await runUpgrade({ cleanRouting: true })
  assert.equal(result.code, 0, result.stderr)
  assert.equal(result.routing, 'new routing\n')
  assert.equal(result.agy, 'new Gemini protocol\n')
  assert.equal(result.ignore, '*.md\n')
  assert.equal(result.temporaryIgnore, false)
})

test('operator-edited routing.json survives a release that also changes it while other defaults advance', async () => {
  const result = await runUpgrade({ routingConflict: true })
  assert.equal(result.code, 0, result.stderr)
  assert.equal(result.routing, 'operator config\n')
  assert.equal(result.agy, 'new Gemini protocol\n')
  assert.equal(JSON.parse(result.claudeCodeSpec).claude_version, '2.1.337')
  assert.match(result.stderr, /Kept the operator-modified src\/config\/routing\.json/)
})

test('failed build restores both the checkout and an operator edit the release also changed', async () => {
  const result = await runUpgrade({ routingConflict: true, env: { FAIL_BUILD: '1' } })
  assert.equal(result.code, 1)
  assert.equal(result.head, 'production')
  assert.equal(result.routing, 'operator config\n')
  assert.equal(result.agy, 'old Gemini protocol\n')
  assert.ok(!result.calls.some((args) => args.includes('up')))
})

test('a checkout that git refuses puts the set-aside operator routing edit back', async () => {
  const result = await runUpgrade({ routingConflict: true, conflict: 'ignored' })
  assert.equal(result.code, 1)
  assert.equal(result.head, 'production')
  assert.equal(result.routing, 'operator config\n')
  assert.equal(result.operatorFile, 'operator secret\n')
  assert.ok(!result.calls.some((args) => args.includes('build') || args.includes('up')))
})

test('source upgrade fetches the release from the install remote, not a hard-coded URL', async () => {
  const result = await runUpgrade({ originRemote: true })
  assert.equal(result.code, 0, result.stderr)
  assert.equal(result.version, '1.2.7\n')
  assert.equal(result.agy, 'new Gemini protocol\n')
})

test('source checkout preserves staged edits even when they match the new release', async () => {
  const result = await runUpgrade({ conflict: 'staged' })
  assert.equal(result.code, 1)
  assert.equal(result.head, 'production')
  assert.equal(result.composeIndex, 'new compose\n')
  assert.equal(result.composeWork, 'new compose\n')
  assert.ok(!result.calls.some((args) => args.includes('build') || args.includes('up')))
})

test('source checkout refuses ignored file collisions and changes to intermediate .env links', async () => {
  for (const options of [{ conflict: 'ignored' }, { linkedEnvChange: true }]) {
    const result = await runUpgrade(options)
    assert.equal(result.code, 1)
    assert.equal(result.head, 'production')
    assert.match(result.env, /VM2API_ADMIN_PASSWORD=keep-me/)
    assert.ok(!result.calls.some((args) => args.includes('build') || args.includes('up')))
    if (options.conflict) assert.equal(result.operatorFile, 'operator secret\n')
  }
})

test('failed build leaves newly staged work intact when rollback would consume it', async () => {
  const result = await runUpgrade({ env: { STAGE_DURING_BUILD: '1' } })
  assert.equal(result.code, 1)
  assert.equal(result.head, '')
  assert.equal(result.version, '1.2.7\n')
  assert.equal(result.composeIndex, 'old compose\n')
  assert.equal(result.composeWork, 'old compose\n')
  assert.match(result.stderr, /Could not safely restore source/)
  assert.ok(!result.calls.some((args) => args.includes('up')))
})

test('a gitfile installation remains a source upgrade', async () => {
  const result = await runUpgrade({ gitFile: true })
  assert.equal(result.code, 0, result.stderr)
  assert.ok(result.calls.some((args) => args.includes('build')))
  assert.ok(!result.calls.some((args) => args.includes('pull')))
})

test('unchanged container ID cannot be reported as a successful restart', async () => {
  const result = await runUpgrade({ env: { SAME_CONTAINER: '1' } })
  assert.equal(result.code, 1)
  assert.match(result.stderr, /did not replace/)
  assert.equal(result.version, '1.2.7\n', 'do not roll back source after container recreation was attempted')
  assert.equal(result.head, '')
  assert.ok(!result.calls.some((args) => args[0] === 'exec' && args.includes('verify')))
})

test('recreating a healthy but pinned old backend never records the requested release', async () => {
  const result = await runUpgrade({ source: false, env: { STALE_BACKEND: '1', PINNED_IMAGE: 'test/vm2api:v1.2.6' } })
  assert.equal(result.code, 1)
  assert.match(result.stderr, /did not become healthy at v1\.2\.7/)
  assert.equal(result.version, '1.2.6\n')
  assert.match(result.env, /^VM2API_IMAGE_TAG=v1\.2\.6$/m)
  assert.doesNotMatch(result.env, /^VM2API_IMAGE=/m)
})

test('an older fork API confirms its exact release through current when current_tag is empty', async () => {
  const result = await runUpgrade({ source: false, tag: 'v1.5.074-nekocloud.1', env: { LEGACY_VERSION_FIELD: '1' } })
  assert.equal(result.code, 0, result.stderr)
  assert.equal(result.version, '1.5.074-nekocloud.1\n')
})

test('a new backend version with broken kernel auth cannot report upgrade success', async () => {
  const result = await runUpgrade({ source: false, env: { BROKEN_SLOT: '1' } })
  assert.equal(result.code, 1)
  assert.match(result.stdout, /Recording healthy slot kernels before upgrade: \["vm-01"\]/)
  assert.match(result.stderr, /Previously healthy slot vm-01 failed kernel verification/)
  assert.equal(result.version, '1.2.7\n')
  assert.equal(result.bootVersion, 'v1.2.7')
})

test('busy but healthy kernels survive upgrade verification', async () => {
  const result = await runUpgrade({ env: { BUSY_SLOT: '1' } })
  assert.equal(result.code, 0, result.stderr)
  assert.match(result.stdout, /Previously healthy slot kernels verified: \["vm-01"\]/)
})

test('legacy array slot lists are still verified during updates', async () => {
  const result = await runUpgrade({ env: { LEGACY_SLOT_LIST: '1', BROKEN_SLOT: '1' } })
  assert.equal(result.code, 1)
  assert.match(result.stderr, /Previously healthy slot vm-01 failed kernel verification/)
})

test('empty installations and already unhealthy slots do not become false upgrade regressions', async () => {
  for (const env of [{ NO_SLOTS: '1' }, { PREEXISTING_SLOT_FAILURE: '1' }]) {
    const result = await runUpgrade({ env })
    assert.equal(result.code, 0, result.stderr)
    assert.match(result.stdout, /Recording healthy slot kernels before upgrade: \[\]/)
  }
})

test('image upgrade pulls the pinned ARM64 release and records VERSION only after verification', async () => {
  const result = await runUpgrade({
    source: false,
    arch: 'arm64',
    env: {
      EXPECT_PULL_TAG: 'v1.2.7-arm64',
      EXPECT_PULL_IMAGE: 'ghcr.io/dnalec/vm2api',
      EXPECT_TARGET_TAG: 'v1.2.7-arm64',
      EXPECT_TARGET_IMAGE: 'ghcr.io/dnalec/vm2api',
    },
  })
  assert.equal(result.code, 0, result.stderr)
  assert.match(result.env, /VM2API_IMAGE_TAG=v1\.2\.7-arm64/)
  assert.match(result.env, /^VM2API_IMAGE=ghcr\.io\/dnalec\/vm2api$/m)
  assert.match(result.env, /VM2API_ADMIN_PASSWORD=keep-me/)
  assert.ok(result.calls.some((args) => args.includes('pull')))
  assert.ok(!result.calls.some((args) => args.includes('build')))
  assert.equal(result.version, '1.2.7\n')
  assert.equal(result.cragOverlays.length, 1)
  const [overlay] = result.cragOverlays
  assert.match(
    overlay.content,
    /source: "\$\{VM2API_CRAG_HOST_ID_FILE:-\/etc\/machine-id\}"\n\s+target: \/run\/crag-host-machine-id\n\s+read_only: true/,
  )
  assert.match(overlay.content, /create_host_path: false/)
  const up = result.calls.find((args) => args.includes('up'))
  assert.deepEqual(
    up.filter((file, i) => up[i - 1] === '-f'),
    [
      path.join(result.root, 'docker-compose.yml'),
      path.join(result.root, 'docker-compose.override.yml'),
      path.join(result.root, overlay.file),
    ],
  )
})

test('failed image pull preserves the installed image tag', async () => {
  const result = await runUpgrade({
    source: false,
    env: { FAIL_PULL: '1', EXPECT_PULL_TAG: 'v1.2.7', EXPECT_PULL_IMAGE: 'ghcr.io/dnalec/vm2api' },
  })
  assert.equal(result.code, 1)
  assert.match(result.env, /^VM2API_IMAGE_TAG=v1\.2\.6$/m)
  assert.doesNotMatch(result.env, /^VM2API_IMAGE=/m)
  assert.ok(!result.calls.some((args) => args.includes('up')))
})

test('empty image repository selects the fork image case-insensitively only after a successful pull', async () => {
  const initialEnv = 'VM2API_ADMIN_PASSWORD=keep-me\nVM2API_IMAGE_TAG=v1.2.6\nVM2API_IMAGE=""\n'
  const env = { VM2API_GITHUB_REPO: 'dnalec/vm2api', EXPECT_PULL_IMAGE: 'ghcr.io/dnalec/vm2api' }
  const failed = await runUpgrade({ source: false, initialEnv, env: { ...env, FAIL_PULL: '1' } })
  assert.equal(failed.code, 1)
  assert.equal(failed.env, initialEnv)
  const success = await runUpgrade({ source: false, initialEnv, env })
  assert.equal(success.code, 0, success.stderr)
  assert.match(success.env, /^VM2API_IMAGE=ghcr\.io\/dnalec\/vm2api$/m)
})

test('image upgrade preserves an explicitly configured image repository', async () => {
  const result = await runUpgrade({
    source: false,
    initialEnv: 'VM2API_ADMIN_PASSWORD=keep-me\nVM2API_IMAGE_TAG=v1.2.6\nVM2API_IMAGE=registry.example/mirror\n',
    env: { EXPECT_NO_IMAGE_OVERRIDE: '1' },
  })
  assert.equal(result.code, 0, result.stderr)
  assert.match(result.env, /^VM2API_IMAGE=registry\.example\/mirror$/m)
})

test('image upgrade preserves an existing CRAG machine ID mount and stops on unreadable Compose config', async () => {
  const existing = await runUpgrade({ source: false, env: { HAS_CRAG_BIND: '1' } })
  assert.equal(existing.code, 0, existing.stderr)
  assert.deepEqual(existing.cragOverlays, [])

  const unreadable = await runUpgrade({ source: false, env: { FAIL_CONFIG: '1' } })
  assert.equal(unreadable.code, 1)
  assert.equal(unreadable.env, 'VM2API_ADMIN_PASSWORD=keep-me\nVM2API_IMAGE_TAG=v1.2.6\n')
  assert.ok(!unreadable.calls.some((args) => args.includes('up')))
  assert.deepEqual(unreadable.cragOverlays, [])
})

test('failed container recreation leaves the installed image settings unchanged', async () => {
  const initialEnv = 'VM2API_ADMIN_PASSWORD=keep-me\nVM2API_IMAGE_TAG=v1.2.6\n'
  for (const env of [{ FAIL_UP: '1' }, { SAME_CONTAINER: '1' }]) {
    const result = await runUpgrade({ source: false, initialEnv, env })
    assert.equal(result.code, 1)
    assert.equal(result.env, initialEnv)
    assert.equal(result.version, '1.2.6\n')
    assert.equal(result.bootVersion, 'v1.2.6')
  }
})

test('a partially failed compose up records the replacement image that is still running', async () => {
  const result = await runUpgrade({ source: false, env: { FAIL_UP: '1', PARTIAL_UP: '1' } })
  assert.equal(result.code, 1)
  assert.match(result.stderr, /failed after container replacement/)
  assert.equal(result.bootVersion, 'v1.2.7')
  assert.match(result.env, /^VM2API_IMAGE_TAG=v1\.2\.7$/m)
  assert.equal(result.version, '1.2.7\n')
})

test('image identity alone records the new image settings but never an unverified VERSION', async () => {
  const result = await runUpgrade({ source: false, env: { FAIL_UP: '1', PARTIAL_UP: '1', VERSION_UNAVAILABLE: '1' } })
  assert.equal(result.code, 1)
  assert.match(result.env, /^VM2API_IMAGE_TAG=v1\.2\.7$/m)
  assert.equal(result.version, '1.2.6\n')
})

test('image upgrade replaces exported and spaced image settings', async () => {
  const result = await runUpgrade({
    source: false,
    initialEnv: 'export VM2API_IMAGE = ""\n export VM2API_IMAGE_TAG = v1.2.6\n',
  })
  assert.equal(result.code, 0, result.stderr)
  assert.match(result.env, /^VM2API_IMAGE=ghcr\.io\/dnalec\/vm2api$/m)
  assert.match(result.env, /^VM2API_IMAGE_TAG=v1\.2\.7$/m)
  assert.doesNotMatch(result.env, /v1\.2\.6/)
})

test('compose upgrades ignore host DOCKER_DEFAULT_PLATFORM so ARM64 control images still pull', async () => {
  const result = await runUpgrade({
    source: false,
    arch: 'arm64',
    env: { DOCKER_DEFAULT_PLATFORM: 'linux/amd64' },
  })
  assert.equal(result.code, 0, result.stderr)
  for (const args of result.calls.filter((row) => row[0] === 'compose')) {
    assert.ok(!args.includes('--docker-default-platform'), args.join(' '))
  }
})

test('ARM64 source upgrade keeps the native override and rejects a missing one before building', async () => {
  const result = await runUpgrade({ arch: 'arm64', override: 'docker-compose.arm64.yml' })
  assert.equal(result.code, 0, result.stderr)
  const build = result.calls.find((args) => args.includes('build'))
  assert.ok(build.includes(path.join(result.root, 'docker-compose.arm64.yml')))
  assert.ok(!build.includes(path.join(result.root, 'docker-compose.build.yml')))
  const missing = await runUpgrade({ arch: 'arm64' })
  assert.equal(missing.code, 1)
  assert.match(missing.stderr, /lacks docker-compose.arm64.yml/)
  assert.ok(!missing.calls.some((args) => args[0] === 'compose'))
})

test('panel upgrade preserves unmigrated SQLite installs instead of flipping them to default Postgres', async () => {
  const result = await runUpgrade({ sqlite: true })
  assert.equal(result.code, 0, result.stderr)
  assert.match(result.env, /^VM2API_DB_DRIVER=sqlite$/m)
})

test('SQLite protection is restored if the container was not replaced and kept after partial replacement', async () => {
  const initialEnv = 'VM2API_ADMIN_PASSWORD=keep-me\nVM2API_IMAGE_TAG=v1.2.6\n'
  for (const options of [
    { source: true, env: { SAME_CONTAINER: '1' } },
    { source: false, env: { SAME_CONTAINER: '1' } },
    { source: false, env: { FAIL_UP: '1' } },
  ]) {
    const result = await runUpgrade({ ...options, sqlite: true, initialEnv })
    assert.equal(result.code, 1)
    assert.equal(result.env, initialEnv)
  }
  const replaced = await runUpgrade({
    source: false,
    sqlite: true,
    initialEnv,
    env: { FAIL_UP: '1', PARTIAL_UP: '1' },
  })
  assert.equal(replaced.code, 1)
  assert.match(replaced.env, /^VM2API_DB_DRIVER=sqlite$/m)
  assert.match(replaced.env, /^VM2API_IMAGE_TAG=v1\.2\.7$/m)
})

test('SQLite protection respects existing exported database settings', async () => {
  const initialEnv = 'export VM2API_DB_DRIVER = postgres\nVM2API_IMAGE_TAG=v1.2.6\n'
  const result = await runUpgrade({
    source: false,
    sqlite: true,
    initialEnv,
    env: { SAME_CONTAINER: '1', RESOLVED_DB_SETTINGS: 'VM2API_DB_DRIVER=postgres' },
  })
  assert.equal(result.code, 1)
  assert.equal(result.env, initialEnv)
})

test('PG-only preflight uses Compose interpolation without inferring migration from service defaults', async () => {
  for (const [setting, resolved] of [
    [' export VM2API_DB_DRIVER = "postgres" # retained', 'VM2API_DB_DRIVER=postgres'],
    ["export DATABASE_URL = 'postgresql://localhost/test' # retained", 'DATABASE_URL=postgresql://localhost/test'],
    ['REAL_DRIVER=postgres\nVM2API_DB_DRIVER=${REAL_DRIVER}', 'REAL_DRIVER=postgres\nVM2API_DB_DRIVER=postgres'],
  ]) {
    const result = await runUpgrade({
      source: false,
      tag: 'v2.0.0',
      sqlite: true,
      initialEnv: setting + '\n',
      env: { RESOLVED_DB_SETTINGS: resolved },
    })
    assert.equal(result.code, 0, result.stderr)
    assert.doesNotMatch(result.env, /VM2API_DB_DRIVER=sqlite/)
    assert.ok(result.calls.some((args) => args.includes('--environment')))
  }
  for (const env of [
    { RESOLVED_DB_SETTINGS: 'DATABASE_URL=' },
    { RESOLVED_DB_SETTINGS: 'DATABASE_URL=postgres://localhost/test\nVM2API_DB_DRIVER=sqlite' },
    { VM2API_SQLITE_LAST_TAG: 'v2.0.0' },
  ]) {
    const result = await runUpgrade({ source: false, tag: 'v2.0.1', sqlite: true, env })
    assert.equal(result.code, 78, result.stderr)
    assert.ok(result.calls.every((args) => args.includes('config') || (args[0] === 'exec' && args[1] === '-i')))
    if (env.VM2API_SQLITE_LAST_TAG) assert.doesNotMatch(result.stderr, /--keep-sqlite/)
    else assert.match(result.stderr, /Keep SQLite \(current installed version\)/)
  }
  const failure = await runUpgrade({ source: false, sqlite: true, env: { FAIL_DB_CONFIG: '1' } })
  assert.equal(failure.code, 1)
  assert.ok(failure.calls.every((args) => args.includes('--environment')))
})

test('real Compose expands the database driver and does not mistake its default for a migration', async (t) => {
  let docker
  try {
    docker = (await exec('sh', ['-c', 'command -v docker'])).stdout.trim()
    await exec(docker, ['compose', 'version'])
  } catch {
    return t.skip('Docker Compose plugin unavailable')
  }
  const root = fs.mkdtempSync(path.join(os.tmpdir(), 'panel-compose-'))
  try {
    const bin = path.join(root, 'bin')
    fs.mkdirSync(bin)
    fs.mkdirSync(path.join(root, 'data'))
    fs.writeFileSync(path.join(root, 'data/kin.db'), 'old sqlite')
    const compose = path.join(root, 'compose.yml')
    const overlay = path.join(root, 'override file.yml')
    fs.writeFileSync(overlay, 'services:\n  vm2api:\n    labels: {fixture: "1"}\n')
    fs.writeFileSync(path.join(root, 'db.env'), 'VM2API_DB_DRIVER=postgres\nDATABASE_URL=postgres://db/prod\n')
    const definition =
      'services:\n  vm2api:\n    image: vm2api:test\n    environment:\n      VM2API_DB_DRIVER: "${VM2API_DB_DRIVER:-postgres}"\n'
    fs.writeFileSync(compose, definition)
    fs.writeFileSync(path.join(bin, 'sleep'), '#!/bin/sh\nexit 0\n', { mode: 0o755 })
    fs.writeFileSync(
      path.join(bin, 'docker'),
      '#!/bin/sh\nif [ "$1" = compose ]; then exec "$TEST_REAL_DOCKER" "$@"; fi\nif [ "$1" = exec ] && [ "$2" = -i ]; then shift 3; exec "$@"; fi\nexit 44\n',
      { mode: 0o755 },
    )
    for (const [setting, service, expected, live, customData] of [
      ['REAL_DRIVER=postgres\nVM2API_DB_DRIVER=${REAL_DRIVER}\n', definition, 44],
      ['', definition, 78],
      ['VM2API_DB_DRIVER=sqlite\n', definition, 78],
      ['VM2API_DB_DRIVER=postgres\n', definition.replace('${VM2API_DB_DRIVER:-postgres}', 'sqlite'), 78],
      ['', definition.replace('${VM2API_DB_DRIVER:-postgres}', 'postgres'), 44],
      ['', 'services:\n  vm2api:\n    image: vm2api:test\n    env_file: [db.env]\n', 44],
      // The active database is outside ./data. A local file check cannot
      // establish that it is safe to start the service rendered from disk.
      ['', definition.replace('${VM2API_DB_DRIVER:-postgres}', 'sqlite'), 1, 'postgres', true],
      ['', definition, 1, 'postgres', true],
      ['', definition + '      DATABASE_URL: postgres://db/prod\n', 44, 'postgres', true],
      [
        '',
        definition.replace(
          'VM2API_DB_DRIVER: "${VM2API_DB_DRIVER:-postgres}"',
          'DB_DRIVER: auto\n      DATABASE_HOST: db',
        ),
        44,
        'postgres',
        true,
      ],
      ['', definition, 78, 'sqlite', true],
    ]) {
      if (customData && fs.existsSync(path.join(root, 'data/kin.db'))) {
        fs.renameSync(path.join(root, 'data'), path.join(root, 'operator-data'))
      }
      fs.writeFileSync(compose, service + (customData ? '    volumes: ["./operator-data:/opt/vm2api/data"]\n' : ''))
      const projectEnv = 'COMPOSE_PATH_SEPARATOR=;\n' + setting
      fs.writeFileSync(path.join(root, '.env'), projectEnv)
      await assert.rejects(
        exec('sh', [script, root, 'test', 'app', 'old-id', 'v2.0.1', 'amd64', compose, overlay], {
          env: {
            ...process.env,
            VM2API_DB_DRIVER: 'postgres',
            DATABASE_URL: undefined,
            VM2API_DATABASE_URL: undefined,
            REAL_DRIVER: undefined,
            VM2API_PANEL_DB_ENGINE: live,
            PATH: bin + ':' + process.env.PATH,
            TEST_REAL_DOCKER: docker,
          },
        }),
        (error) => error.code === expected,
      )
      assert.equal(fs.readFileSync(path.join(root, '.env'), 'utf8'), projectEnv)
    }
  } finally {
    fs.rmSync(root, { recursive: true, force: true })
  }
})

test('persisting the image updates the link target while keeping its mode and unrelated backup', async () => {
  const result = await runUpgrade({ source: false, linkedEnv: true })
  assert.equal(result.code, 0, result.stderr)
  assert.ok(result.isLinkedEnv)
  assert.match(result.envTarget, /^VM2API_IMAGE_TAG=v1.2.7$/m)
  assert.equal(result.envBackup, 'existing operator backup\n')
  assert.equal(result.envMode, 0o640)
})

test('real Compose verifies that layered env files still select the target without temporary image overrides', async (t) => {
  let docker
  try {
    docker = (await exec('sh', ['-c', 'command -v docker'])).stdout.trim()
    await exec(docker, ['compose', 'version'])
  } catch {
    return t.skip('Docker Compose plugin unavailable')
  }
  const root = fs.mkdtempSync(path.join(os.tmpdir(), 'panel-layered-'))
  t.after(() => fs.rmSync(root, { recursive: true, force: true }))
  const fromRoot = (name) => path.join(root, name)
  fs.mkdirSync(fromRoot('bin'))
  fs.mkdirSync(fromRoot('data'))
  fs.writeFileSync(fromRoot('data/kin.db'), 'old sqlite')
  for (const [name, value] of [
    ['.env', 'VM2API_DB_DRIVER=sqlite\n'],
    ['base.env', 'VM2API_DB_DRIVER=sqlite\nVM2API_IMAGE_TAG=v1.2.6\nOLD_ALIAS=${VM2API_IMAGE_TAG}\n'],
    ['prod env', 'VM2API_DB_DRIVER=postgres\n'],
    ['bin/sleep', '#!/bin/sh\nexit 0\n'],
    [
      'bin/docker',
      `#!/bin/sh
case "$1" in
  exec) if [ "$2" = -i ]; then shift 3; exec "$@"; fi; echo '[]';;
  compose) for a do case "$a" in pull) exit 45;; config) exec "$REAL_DOCKER" "$@";; esac; done; exit 99;;
  *) exit 99;;
esac
`,
    ],
  ])
    fs.writeFileSync(fromRoot(name), value, { mode: 0o755 })
  const env = { ...process.env, PATH: fromRoot('bin') + ':' + process.env.PATH, REAL_DOCKER: docker }
  for (const [tagKey, code] of [
    ['VM2API_IMAGE_TAG', 45],
    ['OLD_ALIAS', 1],
  ]) {
    const spec =
      'services:\n  vm2api:\n    image: "example/control:${' +
      tagKey +
      '}"\n    environment:\n      VM2API_DB_DRIVER: "${VM2API_DB_DRIVER:-postgres}"\n'
    fs.writeFileSync(fromRoot('c.yml'), spec)
    await assert.rejects(
      exec(
        'sh',
        [
          script,
          root,
          'fixture',
          'cp',
          'old',
          'v2.0.1',
          'amd64',
          '--env-file',
          fromRoot('base.env'),
          '--env-file',
          fromRoot('prod env'),
          fromRoot('c.yml'),
        ],
        { env },
      ),
      (e) => e.code === code && (code === 45 || e.stderr.includes('Cannot persist')),
    )
    assert.equal(fs.readFileSync(fromRoot('prod env'), 'utf8'), 'VM2API_DB_DRIVER=postgres\n')
    assert.ok(!fs.readdirSync(root).some((f) => f.startsWith('prod env.')))
  }
})

test('multiple --env-file entries stay ordered and only the last file persists a verified image update', async () => {
  const original = 'VM2API_IMAGE=other/unused\nVM2API_IMAGE_TAG=old-unused\n'
  const files = [
    ['base.env', 'VM2API_IMAGE=registry.example/mirror\nVM2API_IMAGE_TAG=v1.2.6\n'],
    ['prod env', 'KEEP=1\n'],
  ]
  for (const env of [
    { EXPECT_NO_IMAGE_OVERRIDE: '1' },
    { FAIL_PULL: '1' },
    { PINNED_IMAGE: 'registry.example/mirror:v1.2.6' },
  ]) {
    const result = await runUpgrade({ source: false, initialEnv: original, projectEnvFiles: files, env })
    const failed = env.FAIL_PULL || env.PINNED_IMAGE
    assert.equal(result.code, failed ? 1 : 0, result.stderr)
    if (env.PINNED_IMAGE) assert.ok(!result.calls.some((args) => args.includes('pull') || args.includes('up')))
    assert.equal(result.env, original)
    assert.equal(result.projectEnv[0], files[0][1])
    assert.equal(result.projectEnv[1], failed ? files[1][1] : 'KEEP=1\nVM2API_IMAGE_TAG=v1.2.7\n')
    for (const args of result.calls.filter((row) => row[0] === 'compose' && !row.includes('config'))) {
      assert.deepEqual(
        args.filter((_, i) => args[i - 1] === '--env-file'),
        files.map(([file]) => path.join(result.root, file)),
      )
    }
  }
})

test('panel upgrade runs unified vm-maintain remediation when present and fails if remediation fails', async () => {
  const okRun = await runUpgrade({ source: false, env: { HAS_VM_MAINTAIN: '1' } })
  assert.equal(okRun.code, 0, okRun.stderr)
  const maintainCall = okRun.calls.find(
    (args) => args[0] === 'exec' && args[2] === 'node' && args.includes('/opt/vm2api/scripts/vm-maintain.mjs'),
  )
  assert.ok(maintainCall, 'expected vm-maintain.mjs call after fleet-services.mjs')
  assert.deepEqual(maintainCall.slice(0, 7), [
    'exec',
    'custom-control',
    'node',
    '/opt/vm2api/scripts/vm-maintain.mjs',
    '/opt/vm2api',
    '--apply',
    '--components=inventory,config,disk,runtime,circuit',
  ])

  const failRun = await runUpgrade({
    source: false,
    env: { HAS_VM_MAINTAIN: '1', FAIL_VM_MAINTAIN: '1' },
  })
  assert.equal(failRun.code, 1)
  assert.match(failRun.stderr, /VM maintenance\/disk remediation failed/)
})

test('panel upgrade refreshes claude-code-spec.json while preserving routing.json and runs update-crag.mjs before fleet-services.mjs with fault tolerance', async () => {
  const srcRun = await runUpgrade({ source: true, arch: 'amd64', env: { HAS_UPDATE_CRAG: '1' } })
  assert.equal(srcRun.code, 0, srcRun.stderr)
  assert.equal(srcRun.routing, 'operator config\n')
  assert.equal(JSON.parse(srcRun.claudeCodeSpec).claude_version, '2.1.337')

  const updateCragIdx = srcRun.calls.findIndex(
    (args) => args[0] === 'exec' && args[2] === 'node' && args.includes('/opt/vm2api/scripts/update-crag.mjs'),
  )
  const fleetIdx = srcRun.calls.findIndex(
    (args) => args[0] === 'exec' && args[2] === 'node' && args.includes('/opt/vm2api/scripts/fleet-services.mjs'),
  )
  assert.ok(updateCragIdx >= 0, 'expected update-crag.mjs call on amd64 upgrade')
  assert.ok(fleetIdx > updateCragIdx, 'expected update-crag.mjs to run before fleet-services.mjs')
  assert.deepEqual(srcRun.calls[updateCragIdx].slice(0, 5), [
    'exec',
    'custom-control',
    'node',
    '/opt/vm2api/scripts/update-crag.mjs',
    '/opt/vm2api',
  ])

  // Fault tolerance: a non-zero update-crag.mjs warning must not abort an already-verified panel upgrade.
  const warnRun = await runUpgrade({
    source: false,
    arch: 'amd64',
    env: { HAS_UPDATE_CRAG: '1', FAIL_UPDATE_CRAG: '1' },
  })
  assert.equal(warnRun.code, 0, warnRun.stderr)
  assert.match(warnRun.stderr, /WARNING: CRAG\/Claude Code slot sync reported an error/)
  assert.ok(
    warnRun.calls.some(
      (args) => args[0] === 'exec' && args[2] === 'node' && args.includes('/opt/vm2api/scripts/fleet-services.mjs'),
    ),
  )
})

test('panel upgrade refuses target >= v2.0.0 on unmigrated SQLite (amd64 and arm64) without mutating .env or containers', async () => {
  for (const { label, arch, override, relDb } of [
    { label: 'amd64', arch: 'amd64', override: 'docker-compose.override.yml', relDb: 'data/kin.db' },
    { label: 'arm64', arch: 'arm64', override: 'docker-compose.arm64.yml', relDb: '.local/arm64/data/kin.db' },
  ]) {
    const root = fs.mkdtempSync(path.join(os.tmpdir(), `vm2api-upgrade-v2-guard-${label}-`))
    const bin = path.join(root, 'fake-bin')
    const log = path.join(root, 'calls.jsonl')
    try {
      fs.mkdirSync(bin)
      fs.mkdirSync(path.dirname(path.join(root, relDb)), { recursive: true })
      fs.writeFileSync(path.join(root, relDb), 'sqlite-placeholder')
      fs.writeFileSync(path.join(bin, 'docker'), FAKE_DOCKER, { mode: 0o755 })
      fs.writeFileSync(path.join(bin, 'sleep'), '#!/bin/sh\nexit 0\n', { mode: 0o755 })
      fs.writeFileSync(path.join(root, 'VERSION'), '1.5.160\n')
      fs.writeFileSync(path.join(root, '.env'), 'VM2API_ADMIN_PASSWORD=keep-me\nVM2API_IMAGE_TAG=v1.5.160\n')
      let err = null
      try {
        await exec(
          'sh',
          [
            script,
            root,
            'stack',
            'vm2api',
            'old-id',
            'v2.0.0',
            arch,
            path.join(root, 'docker-compose.yml'),
            path.join(root, override),
          ],
          {
            env: { ...process.env, PATH: `${bin}:${process.env.PATH}`, TEST_LOG: log },
            timeout: 15000,
          },
        )
      } catch (e) {
        err = e
      }
      assert.ok(err, `${label}: expected panel-upgrade.sh to fail`)
      assert.equal(err.code, 78, `${label}: expected exit 78, got ${err.code}: ${err.stderr}`)
      assert.match(err.stderr, /--migrate-pg/)
      assert.match(err.stderr, /--keep-sqlite/)
      assert.ok(
        fs
          .readFileSync(log, 'utf8')
          .trim()
          .split('\n')
          .map(JSON.parse)
          .every((args) => args.includes('config') || (args[0] === 'exec' && args[1] === '-i')),
        'preflight must be read only',
      )
      assert.equal(
        fs.readFileSync(path.join(root, '.env'), 'utf8'),
        'VM2API_ADMIN_PASSWORD=keep-me\nVM2API_IMAGE_TAG=v1.5.160\n',
      )
    } finally {
      fs.rmSync(root, { recursive: true, force: true })
    }
  }
})

test('docker-compose.yml and panel-upgrade.sh align stop grace period with standalone graceful shutdown budget (#3228)', async () => {
  const composeYaml = fs.readFileSync(composePath, 'utf8')
  const vm2apiBlock = composeYaml.split(/\n  vm2api:\n/)[1] || ''
  assert.ok(vm2apiBlock, 'expected vm2api service block in docker-compose.yml')
  const match = vm2apiBlock.match(/^\s+stop_grace_period:\s*\$\{VM2API_STOP_GRACE_PERIOD:-(\d+)s\}/m)
  assert.ok(match, 'expected vm2api stop_grace_period default in docker-compose.yml')
  const defaultStopGraceSec = Number(match[1])
  // Standalone drain (25s) + 3*3s afterDrain phases (9s) + 5s busy-backup exit wait = 39s worst case.
  const standaloneWorstCaseSec = Math.ceil(resolveDrainTimeoutMs({}) / 1000) + 14
  assert.equal(defaultStopGraceSec, 45)
  assert.ok(
    defaultStopGraceSec >= standaloneWorstCaseSec,
    `stop_grace_period (${defaultStopGraceSec}s) must cover standalone shutdown budget (${standaloneWorstCaseSec}s)`,
  )

  const fromDotEnv = await runUpgrade({
    source: false,
    dotEnvExtra: 'VM2API_STOP_GRACE_PERIOD="60s" # custom grace\n',
  })
  assert.equal(fromDotEnv.code, 0, fromDotEnv.stderr)
  const upDotEnv = fromDotEnv.calls.find((args) => args.includes('up'))
  assert.equal(upDotEnv[upDotEnv.indexOf('-t') + 1], '60')

  const fromEnvVar = await runUpgrade({
    source: false,
    dotEnvExtra: 'VM2API_STOP_GRACE_PERIOD=60s\n',
    env: { VM2API_STOP_GRACE_SECONDS: '75' },
  })
  assert.equal(fromEnvVar.code, 0, fromEnvVar.stderr)
  const upEnvVar = fromEnvVar.calls.find((args) => args.includes('up'))
  assert.equal(upEnvVar[upEnvVar.indexOf('-t') + 1], '75')

  for (const invalid of ['0s', 'invalid']) {
    const fallback = await runUpgrade({
      source: false,
      env: { VM2API_STOP_GRACE_PERIOD: invalid, VM2API_STOP_GRACE_SECONDS: '' },
    })
    assert.equal(fallback.code, 0, fallback.stderr)
    const upFallback = fallback.calls.find((args) => args.includes('up'))
    assert.equal(upFallback[upFallback.indexOf('-t') + 1], '45', `invalid grace ${invalid} must fall back to 45s`)
  }
})

test('panel-upgrade.sh checks and syncs crag-debian13 OS assets on amd64 when missing or outdated (#2784)', async () => {
  const needsSync = await runUpgrade({
    source: false,
    arch: 'amd64',
    env: { HAS_FETCH_PAYLOAD: '1', CRAG_OS_UP_TO_DATE: '0' },
  })
  assert.equal(needsSync.code, 0, needsSync.stderr)
  const fetchCalls = needsSync.calls.filter(
    (args) =>
      args[0] === 'exec' && args.some((part) => String(part).includes('fetch-payload.mjs')) && args.includes('node'),
  )
  assert.equal(fetchCalls.length, 2)
  assert.equal(fetchCalls[0].includes('--check'), true)
  assert.equal(fetchCalls[0].includes('--crag-debian13'), true)
  assert.equal(fetchCalls[0].includes('--if-pinned'), true)
  assert.equal(fetchCalls[1].includes('--check'), false)
  assert.equal(fetchCalls[1].includes('--crag-debian13'), true)

  const alreadyOk = await runUpgrade({
    source: false,
    arch: 'amd64',
    env: { HAS_FETCH_PAYLOAD: '1', CRAG_OS_UP_TO_DATE: '1' },
  })
  assert.equal(alreadyOk.code, 0, alreadyOk.stderr)
  const okCalls = alreadyOk.calls.filter(
    (args) =>
      args[0] === 'exec' && args.some((part) => String(part).includes('fetch-payload.mjs')) && args.includes('node'),
  )
  assert.equal(okCalls.length, 1)
  assert.equal(okCalls[0].includes('--check'), true)

  const arm64Run = await runUpgrade({
    source: false,
    arch: 'arm64',
    env: { HAS_FETCH_PAYLOAD: '1', CRAG_OS_UP_TO_DATE: '0' },
  })
  assert.equal(arm64Run.code, 0, arm64Run.stderr)
  const arm64Calls = arm64Run.calls.filter((args) => args.some((part) => String(part).includes('fetch-payload.mjs')))
  assert.equal(arm64Calls.length, 0)
})
