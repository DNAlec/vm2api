import test from 'node:test'
import assert from 'node:assert/strict'
import fs from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import {
  parseChangelog,
  changelogSince,
  compareSemver,
  normalizeTag,
  parseReleaseTag,
  imageTagFor,
  readLocalVersion,
  loadChangelog,
  publicRelease,
  buildUpdateStatus,
  startHostUpgrade,
  hostUpgradeDeployment,
  readHostUpgradeStatus,
  upgradeCommand,
  clearReleaseCache,
  INSTALL_SCRIPT_URL,
} from '../../src/lib/admin/release.mjs'

const FIXTURE = `# Changelog

## Unreleased

- draft note

## 1.2.7 — 2026-09-21

控制面一键更新。

- 一键脚本
- 面板更新检查

## 1.2.6 — 2026-09-20

控制面：本地出口导入。不必换槽内 kernel。

- 本地出口绑槽后允许导入
- 已部署机升级：只更新控制面 Node

## 1.2.5 — 2026-09-20

仓内预编译。

- 已部署机升级：控制面重启一次 + \`POST /api/panel/wrap-cli/sync\` 换槽内 CLI
`

function dockerFixture(root, { job = null, runError = null, containerized = true } = {}) {
  const calls = []
  const container = {
    Id: 'old-control-plane',
    Name: '/custom-control',
    State: { Running: true },
    Config: {
      Hostname: 'control-host',
      Labels: {
        'com.docker.compose.project': 'custom-stack',
        'com.docker.compose.service': 'vm2api',
        'com.docker.compose.project.working_dir': root,
        'com.docker.compose.project.config_files': `${root}/docker-compose.yml,${root}/docker-compose.override.yml`,
      },
    },
  }
  return {
    calls,
    container,
    options: {
      dockerBin: '/fake/docker',
      sock: path.join(root, 'VERSION'),
      containerized,
      hostname: 'control-host',
      env: { VM2API_CONTAINER_NAME: 'custom-control' },
      async execFileImpl(cmd, args, opts) {
        calls.push({ cmd, args, opts })
        if (args[0] === 'inspect') {
          if (args.at(-1) === 'vm2api-upgrade-custom-stack') {
            if (!job) throw new Error('No such container')
            return { stdout: JSON.stringify(job) }
          }
          return { stdout: JSON.stringify(container) }
        }
        if (args[0] === 'run' && runError) throw new Error(runError)
        return { stdout: 'helper-id\n' }
      },
    },
  }
}

const releaseFetch = async () => ({ ok: true, json: async () => ({ tag_name: 'v1.2.7', body: '' }) })

test('parseChangelog reads Keep-a-Changelog headings and wrap-cli flag', () => {
  const entries = parseChangelog(FIXTURE)
  assert.equal(entries[0].version, 'unreleased')
  assert.equal(entries[1].version, '1.2.7')
  assert.equal(entries[1].date, '2026-09-21')
  assert.equal(entries[1].title, '控制面一键更新。')
  assert.deepEqual(entries[1].bullets, ['一键脚本', '面板更新检查'])
  assert.equal(entries[2].needs_wrap_cli_sync, false)
  assert.equal(entries[3].needs_wrap_cli_sync, true)
})

test('changelogSince returns only newer released versions', () => {
  const newer = changelogSince(parseChangelog(FIXTURE), '1.2.6')
  assert.deepEqual(
    newer.map((e) => e.version),
    ['1.2.7'],
  )
  assert.equal(changelogSince(parseChangelog(FIXTURE), '1.2.7').length, 0)
})

test('compareSemver orders dotted triples', () => {
  assert.equal(compareSemver('1.2.7', '1.2.6'), 1)
  assert.equal(compareSemver('v1.2.6', '1.2.6'), 0)
  assert.equal(compareSemver('1.1.9', '1.2.0'), -1)
  assert.equal(normalizeTag('1.2.6'), 'v1.2.6')
})

test('changelog records a fork revision and date and includes it only for older releases', () => {
  const entries = parseChangelog(
    '## 2.0.16-nekocloud.10 — 2026-12-07\n\n- fork changes\n\n## 2.0.16 — 2026-12-06\n\n- base changes',
  )
  assert.equal(entries[0].tag, 'v2.0.16-nekocloud.10')
  assert.equal(entries[0].date, '2026-12-07')
  for (const current of ['v2.0.16', '2.0.16-nekocloud.2']) {
    assert.deepEqual(
      changelogSince(entries, current).map((e) => e.version),
      ['2.0.16-nekocloud.10'],
    )
  }
  assert.deepEqual(changelogSince(entries, 'v2.0.16-nekocloud.10'), [])
})

test('readLocalVersion prefers VERSION file over package.json', () => {
  const tmp = fs.mkdtempSync(path.join(os.tmpdir(), 'vm2api-release-'))
  try {
    fs.writeFileSync(path.join(tmp, 'VERSION'), '1.2.6\n')
    fs.writeFileSync(path.join(tmp, 'package.json'), JSON.stringify({ version: '0.0.1' }))
    assert.equal(readLocalVersion(tmp), '1.2.6')
  } finally {
    fs.rmSync(tmp, { recursive: true, force: true })
  }
})

test('readLocalVersion keeps a dev VERSION string intact', () => {
  const tmp = fs.mkdtempSync(path.join(os.tmpdir(), 'vm2api-release-'))
  try {
    fs.writeFileSync(path.join(tmp, 'VERSION'), '1.3.228-dev.703-cache\n')
    assert.equal(readLocalVersion(tmp), '1.3.228-dev.703-cache')
  } finally {
    fs.rmSync(tmp, { recursive: true, force: true })
  }
})

test('loadChangelog reads the warehouse CHANGELOG.md', () => {
  const entries = loadChangelog(path.resolve(import.meta.dirname, '../..'))
  assert.ok(entries.length >= 3)
  assert.equal(
    entries.some((e) => e.version === '1.2.6'),
    true,
  )
  assert.equal(
    entries.some((e) => e.version === '1.0.0'),
    true,
  )
})

test('buildUpdateStatus reports an available GitHub release and the one-click command', async () => {
  clearReleaseCache()
  const tmp = fs.mkdtempSync(path.join(os.tmpdir(), 'vm2api-release-'))
  try {
    fs.writeFileSync(path.join(tmp, 'VERSION'), '1.2.6\n')
    fs.writeFileSync(path.join(tmp, 'CHANGELOG.md'), FIXTURE)
    const status = await buildUpdateStatus({
      projectRoot: tmp,
      cacheMs: 0,
      fetchImpl: async () => ({
        ok: true,
        json: async () => ({
          tag_name: 'v1.2.7',
          name: 'vm2api v1.2.7',
          html_url: 'https://github.com/dofastted/vm2api/releases/tag/v1.2.7',
          published_at: '2026-09-21T00:00:00Z',
          body: '一键更新',
        }),
      }),
    })
    assert.equal(status.current, '1.2.6')
    assert.equal(status.latest, '1.2.7')
    assert.equal(status.update_available, true)
    assert.equal(status.changelog[0].version, '1.2.7')
    assert.match(status.upgrade_command, new RegExp(INSTALL_SCRIPT_URL.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')))
    assert.match(status.upgrade_command, /upgrade --version v1\.2\.7/)
  } finally {
    fs.rmSync(tmp, { recursive: true, force: true })
    clearReleaseCache()
  }
})

test('buildUpdateStatus reports unknown latest when GitHub is unreachable', async () => {
  clearReleaseCache()
  const tmp = fs.mkdtempSync(path.join(os.tmpdir(), 'vm2api-release-'))
  try {
    fs.writeFileSync(path.join(tmp, 'VERSION'), '1.2.6\n')
    fs.writeFileSync(path.join(tmp, 'CHANGELOG.md'), FIXTURE)
    const status = await buildUpdateStatus({
      projectRoot: tmp,
      cacheMs: 0,
      fetchImpl: async () => {
        throw new Error('network down')
      },
    })
    assert.equal(status.current, '1.2.6')
    assert.equal(status.latest, null)
    assert.equal(status.latest_tag, null)
    assert.equal(status.update_available, null)
    assert.equal(status.check_status, 'failed')
    assert.equal(status.source_error, 'network down')
    assert.equal(status.changelog[0].version, '1.2.7')
  } finally {
    fs.rmSync(tmp, { recursive: true, force: true })
    clearReleaseCache()
  }
})

test('unknown current version cannot cause an automatic downgrade', async (t) => {
  clearReleaseCache()
  t.after(clearReleaseCache)
  const root = fs.mkdtempSync(path.join(os.tmpdir(), 'vm2api-release-unknown-'))
  t.after(() => fs.rmSync(root, { recursive: true, force: true }))
  fs.writeFileSync(path.join(root, 'VERSION'), '2.0.99-dev\n')
  fs.writeFileSync(path.join(root, 'CHANGELOG.md'), FIXTURE)
  const fetchImpl = async () => ({ ok: true, json: async () => ({ tag_name: 'v2.0.16-nekocloud.1' }) })
  const status = await buildUpdateStatus({ projectRoot: root, dbEngine: 'postgres', fetchImpl })
  assert.equal(status.current_tag, '')
  assert.equal(status.latest_tag, 'v2.0.16-nekocloud.1')
  assert.equal(status.check_status, 'ok')
  assert.equal(status.update_available, null)
  assert.equal(status.comparison_error, 'invalid_current_version')
  assert.deepEqual(status.changelog, [])
  assert.equal(status.needs_wrap_cli_sync, false)

  const docker = dockerFixture(root)
  for (const confirm of [false, true]) {
    const result = await startHostUpgrade({
      ...docker.options,
      projectRoot: root,
      dbEngine: 'postgres',
      confirm,
      fetchImpl,
    })
    assert.equal(result.status, 409)
    assert.equal(result.error.code, 'current_version_unknown')
  }
  assert.equal(docker.calls.length, 0)

  const explicit = await startHostUpgrade({
    ...docker.options,
    projectRoot: root,
    dbEngine: 'postgres',
    version: 'v2.0.16-nekocloud.1',
    confirm: true,
    fetchImpl,
  })
  assert.equal(explicit.status, 202)
  assert.ok(docker.calls.some((call) => call.args[0] === 'run'))
})

test('startHostUpgrade without confirm only returns the command', async () => {
  clearReleaseCache()
  const tmp = fs.mkdtempSync(path.join(os.tmpdir(), 'vm2api-release-'))
  try {
    fs.writeFileSync(path.join(tmp, 'VERSION'), '1.2.6\n')
    fs.writeFileSync(path.join(tmp, 'CHANGELOG.md'), FIXTURE)
    const result = await startHostUpgrade({
      projectRoot: tmp,
      confirm: false,
      fetchImpl: async () => ({
        ok: true,
        json: async () => ({ tag_name: 'v1.2.7', body: '' }),
      }),
      spawnImpl() {
        throw new Error('should not spawn')
      },
    })
    assert.equal(result.status, 200)
    assert.equal(result.data.started, false)
    assert.equal(result.data.target, 'v1.2.7')
    assert.equal(result.data.command, upgradeCommand('v1.2.7'))
  } finally {
    fs.rmSync(tmp, { recursive: true, force: true })
    clearReleaseCache()
  }
})

test('startHostUpgrade launches a Docker-managed helper for the actual Compose deployment', async () => {
  clearReleaseCache()
  const tmp = fs.mkdtempSync(path.join(os.tmpdir(), 'vm2api-release-'))
  try {
    fs.writeFileSync(path.join(tmp, 'VERSION'), '1.2.6\n')
    fs.writeFileSync(path.join(tmp, 'CHANGELOG.md'), FIXTURE)
    const docker = dockerFixture(tmp)
    const result = await startHostUpgrade({
      ...docker.options,
      projectRoot: tmp,
      env: { ...docker.options.env, VM2API_PG_ONLY_MIN_VERSION: 'v1.2.7' },
      confirm: true,
      fetchImpl: releaseFetch,
    })
    assert.equal(result.status, 202)
    assert.equal(result.data.started, true)
    const run = docker.calls.find((call) => call.args[0] === 'run')
    assert.ok(run.args.includes('--detach'))
    assert.ok(run.args.includes('vm2api-upgrade-custom-stack'))
    assert.ok(run.args.includes('VM2API_PANEL_DB_ENGINE=postgres'))
    assert.ok(run.args.includes('VM2API_PG_ONLY_MIN_VERSION=1.2.7'))
    assert.ok(run.args.includes('docker:27-cli'))
    assert.ok(!run.args.includes('--rm'), 'keep failure status and logs after exit')
    assert.deepEqual(run.args.slice(run.args.indexOf('panel-upgrade') + 1), [
      tmp,
      'custom-stack',
      'custom-control',
      'old-control-plane',
      'v1.2.7',
      process.arch === 'arm64' ? 'arm64' : 'amd64',
      `${tmp}/docker-compose.yml`,
      `${tmp}/docker-compose.override.yml`,
    ])
    assert.equal(result.data.upgrade.state, 'running')
  } finally {
    fs.rmSync(tmp, { recursive: true, force: true })
    clearReleaseCache()
  }
})

test('publicRelease ignores malformed GitHub payloads', () => {
  assert.equal(publicRelease(null), null)
  assert.equal(publicRelease({ tag_name: 'nightly' }), null)
  assert.equal(publicRelease({ tag_name: 'v1.2.7; rm -rf /' }), null)
  assert.equal(publicRelease({ tag_name: 'v1.2.7' }).version, '1.2.7')
})

test('panel helper replays ordered project environment files and refuses paths unavailable in its mount', async (t) => {
  clearReleaseCache()
  const root = fs.mkdtempSync(path.join(os.tmpdir(), 'compose-env-'))
  t.after(() => {
    fs.rmSync(root, { recursive: true, force: true })
    clearReleaseCache()
  })
  fs.writeFileSync(path.join(root, 'VERSION'), '1.2.6\n')
  const fixture = dockerFixture(root)
  const key = 'com.docker.compose.project.environment_file'
  fixture.container.Config.Labels[key] = `${root}/base.env,${root}/site env`
  const start = () =>
    startHostUpgrade({ ...fixture.options, projectRoot: root, confirm: true, fetchImpl: releaseFetch })
  assert.equal((await start()).status, 202)
  const args = fixture.calls.find((c) => c.args[0] === 'run').args
  assert.deepEqual(args.slice(-6), [
    '--env-file',
    `${root}/base.env`,
    '--env-file',
    `${root}/site env`,
    `${root}/docker-compose.yml`,
    `${root}/docker-compose.override.yml`,
  ])
  for (const file of ['/outside.env', `${root}/../outside.env`]) {
    fixture.calls.length = 0
    fixture.container.Config.Labels[key] = `${root}/base.env,${file}`
    const denied = await start()
    assert.equal(denied.status, 409)
    assert.equal(denied.error.code, 'host_upgrade_required')
    assert.match(denied.error.message, /--env-file/)
    assert.ok(!fixture.calls.some((c) => c.args[0] === 'run' || c.args[0] === 'rm'))
  }
})

test('VERSION is the only application release version source', () => {
  const root = path.resolve(import.meta.dirname, '../..')
  const version = fs.readFileSync(path.join(root, 'VERSION'), 'utf8').trim()
  const pkg = JSON.parse(fs.readFileSync(path.join(root, 'package.json'), 'utf8'))
  const lock = JSON.parse(fs.readFileSync(path.join(root, 'package-lock.json'), 'utf8'))
  const compose = fs.readFileSync(path.join(root, 'docker-compose.yml'), 'utf8')
  const vite = fs.readFileSync(path.join(root, 'web', 'vite.config.ts'), 'utf8')

  assert.match(version, /^\d+\.\d+\.\d+(?:-nekocloud\.\d+)?$/)
  assert.equal(Object.hasOwn(pkg, 'version'), false)
  assert.equal(Object.hasOwn(lock, 'version'), false)
  assert.equal(Object.hasOwn(lock.packages[''], 'version'), false)
  assert.doesNotMatch(compose, /image:\s*vm2api:[^\s]+/)
  assert.doesNotMatch(vite, /__APP_VERSION__|readFileSync/)
})

test('startHostUpgrade rejects non-semver targets', async () => {
  const result = await startHostUpgrade({
    confirm: true,
    version: 'v1.2.6; touch /tmp/pwned',
    spawnImpl() {
      throw new Error('should not spawn')
    },
  })
  assert.equal(result.status, 400)
  assert.equal(result.error.code, 'invalid_version')
})

test('release tags carry an optional architecture suffix that is cleaned and recognized', () => {
  assert.deepEqual(parseReleaseTag('v1.2.7'), { version: '1.2.7', tag: 'v1.2.7', arch: '' })
  assert.deepEqual(parseReleaseTag('1.2.7-aarch64'), { version: '1.2.7', tag: 'v1.2.7', arch: 'arm64' })
  assert.deepEqual(parseReleaseTag('v1.2.7-X86_64'), { version: '1.2.7', tag: 'v1.2.7', arch: 'amd64' })
  assert.equal(parseReleaseTag('v1.2.7-riscv64'), null)
  assert.equal(parseReleaseTag('v1.2.7-arm64; rm -rf /'), null)
  assert.equal(parseReleaseTag('v1000000000.2.7-nekocloud.1'), null)
  assert.equal(parseReleaseTag('v1.2.7-nekocloud.1000000000'), null)
  assert.equal(parseReleaseTag('v1.2.7-NEKOCLOUD.1'), null)
  assert.equal(normalizeTag('v1.2.7-arm64'), 'v1.2.7')
  assert.equal(imageTagFor('v1.2.7', 'x64'), 'v1.2.7')
  assert.equal(imageTagFor('v1.2.7-arm64', 'arm64'), 'v1.2.7-arm64')
  assert.equal(imageTagFor('v1.2.7', 'aarch64'), 'v1.2.7-arm64')
  assert.equal(imageTagFor('v1.2.7', 'ppc64'), '')
})

test('startHostUpgrade rejects a suffix for another architecture before spawning', async () => {
  const result = await startHostUpgrade({
    confirm: true,
    version: 'v1.2.7-amd64',
    arch: 'arm64',
    spawnImpl() {
      throw new Error('should not spawn')
    },
  })
  assert.equal(result.status, 400)
  assert.equal(result.error.code, 'arch_mismatch')
})

test('ARM64 host upgrade passes its architecture and the running override to the helper', async () => {
  clearReleaseCache()
  const tmp = fs.mkdtempSync(path.join(os.tmpdir(), 'vm2api-release-'))
  try {
    fs.writeFileSync(path.join(tmp, 'VERSION'), '1.2.6\n')
    fs.writeFileSync(path.join(tmp, 'CHANGELOG.md'), FIXTURE)
    const docker = dockerFixture(tmp)
    docker.container.Config.Labels['com.docker.compose.project.config_files'] =
      `${tmp}/docker-compose.yml,${tmp}/docker-compose.arm64.yml`
    const result = await startHostUpgrade({
      ...docker.options,
      projectRoot: tmp,
      confirm: true,
      version: 'v1.2.7-arm64',
      arch: 'arm64',
      fetchImpl: releaseFetch,
    })
    assert.equal(result.status, 202)
    assert.equal(result.data.target, 'v1.2.7')
    const run = docker.calls.find((call) => call.args[0] === 'run')
    assert.deepEqual(run.args.slice(-3), ['arm64', `${tmp}/docker-compose.yml`, `${tmp}/docker-compose.arm64.yml`])
  } finally {
    fs.rmSync(tmp, { recursive: true, force: true })
    clearReleaseCache()
  }
})

test('native Node cannot claim to upgrade itself by launching an unrelated Compose stack', async () => {
  clearReleaseCache()
  const tmp = fs.mkdtempSync(path.join(os.tmpdir(), 'vm2api-release-'))
  try {
    fs.writeFileSync(path.join(tmp, 'VERSION'), '1.2.6\n')
    const docker = dockerFixture(tmp, { containerized: false })
    const result = await startHostUpgrade({
      ...docker.options,
      projectRoot: tmp,
      confirm: true,
      fetchImpl: releaseFetch,
    })
    assert.equal(result.status, 409)
    assert.equal(result.error.code, 'host_upgrade_required')
    assert.equal(docker.calls.length, 0)
  } finally {
    fs.rmSync(tmp, { recursive: true, force: true })
    clearReleaseCache()
  }
})

test('self discovery rejects another container and config files outside the mounted project', async () => {
  const docker = dockerFixture(import.meta.dirname)
  docker.options.sock = import.meta.filename
  docker.container.Config.Hostname = 'another-host'
  assert.equal(await hostUpgradeDeployment(docker.options), null)
  docker.container.Config.Hostname = 'control-host'
  docker.container.Config.Labels['com.docker.compose.project.config_files'] = '/elsewhere/compose.yml'
  assert.equal(await hostUpgradeDeployment(docker.options), null)
})

test('helper startup failures are returned instead of upgrade_started', async () => {
  clearReleaseCache()
  const tmp = fs.mkdtempSync(path.join(os.tmpdir(), 'vm2api-release-'))
  try {
    fs.writeFileSync(path.join(tmp, 'VERSION'), '1.2.6\n')
    const docker = dockerFixture(tmp, { runError: 'registry unavailable' })
    const result = await startHostUpgrade({
      ...docker.options,
      projectRoot: tmp,
      confirm: true,
      fetchImpl: releaseFetch,
    })
    assert.equal(result.status, 502)
    assert.equal(result.error.code, 'upgrade_start_failed')
    assert.equal(result.data.started, false)
  } finally {
    fs.rmSync(tmp, { recursive: true, force: true })
    clearReleaseCache()
  }
})

test('running helper blocks a duplicate update and exited helpers expose their actual outcome', async () => {
  clearReleaseCache()
  const tmp = fs.mkdtempSync(path.join(os.tmpdir(), 'vm2api-release-'))
  try {
    fs.writeFileSync(path.join(tmp, 'VERSION'), '1.2.6\n')
    const job = { Config: { Labels: { 'vm2api.upgrade.target': 'v1.2.7' } }, State: { Status: 'running' } }
    const docker = dockerFixture(tmp, { job })
    const result = await startHostUpgrade({
      ...docker.options,
      projectRoot: tmp,
      confirm: true,
      fetchImpl: releaseFetch,
    })
    assert.equal(result.status, 409)
    assert.equal(result.error.code, 'upgrade_in_progress')
    assert.ok(!docker.calls.some((call) => call.args[0] === 'run' || call.args[0] === 'rm'))
    job.State = { Status: 'exited', ExitCode: 1 }
    const failed = await readHostUpgradeStatus(docker.options)
    assert.equal(failed.state, 'failed')
    assert.equal(failed.exit_code, 1)
    assert.equal(failed.log_command, 'docker logs vm2api-upgrade-custom-stack')
    job.State.ExitCode = 0
    assert.equal((await readHostUpgradeStatus(docker.options)).state, 'succeeded')
  } finally {
    fs.rmSync(tmp, { recursive: true, force: true })
    clearReleaseCache()
  }
})

test('startHostUpgrade refuses in-panel upgrade to >= v2.0.0 on SQLite and allows PostgreSQL', async () => {
  clearReleaseCache()
  const tmp = fs.mkdtempSync(path.join(os.tmpdir(), 'vm2api-release-pg-gate-'))
  const v2Fetch = async () => ({ ok: true, json: async () => ({ tag_name: 'v2.0.0', body: 'PG18+Redis only' }) })
  try {
    fs.writeFileSync(path.join(tmp, 'VERSION'), '1.5.160\n')
    const docker = dockerFixture(tmp)

    const sqliteStatus = await buildUpdateStatus({
      projectRoot: tmp,
      cacheMs: 0,
      dbEngine: 'sqlite',
      fetchImpl: v2Fetch,
    })
    assert.equal(sqliteStatus.pg_migration_required, true)
    assert.match(sqliteStatus.migrate_pg_command, /upgrade --migrate-pg --version v2\.0\.0/)
    assert.match(sqliteStatus.keep_sqlite_command, /upgrade --keep-sqlite/)
    assert.equal(sqliteStatus.sqlite_last_tag, null, 'the default fork keeps the installed SQLite release')

    const blocked = await startHostUpgrade({
      ...docker.options,
      projectRoot: tmp,
      confirm: true,
      dbEngine: 'sqlite',
      fetchImpl: v2Fetch,
    })
    assert.equal(blocked.status, 409)
    assert.equal(blocked.error.code, 'pg_migration_required')
    assert.match(blocked.error.message, /保留当前已安装版本/)
    assert.equal(blocked.data.started, false)
    assert.equal(docker.calls.length, 0, 'must not touch Docker when SQLite targets PG-only release')

    clearReleaseCache()
    const pgAllowed = await startHostUpgrade({
      ...docker.options,
      projectRoot: tmp,
      confirm: true,
      dbEngine: 'postgres',
      fetchImpl: v2Fetch,
    })
    assert.equal(pgAllowed.status, 202)
    assert.equal(pgAllowed.data.started, true)
    assert.ok(docker.calls.some((call) => call.args[0] === 'run'))
  } finally {
    fs.rmSync(tmp, { recursive: true, force: true })
    clearReleaseCache()
  }
})

test('keep-SQLite status and host command agree on upstream, custom image, and explicit fork pins', async (t) => {
  clearReleaseCache()
  t.after(clearReleaseCache)
  const fetchImpl = async () => ({ ok: true, json: async () => ({ tag_name: 'v2.0.16' }) })
  for (const [env, expected] of [
    [{ VM2API_GITHUB_REPO: 'DOFASTTED/vm2api' }, 'v1.5.160'],
    [{ VM2API_GITHUB_REPO: 'dofastted/vm2api', VM2API_IMAGE: 'mirror/vm2api' }, null],
    [{ VM2API_GITHUB_REPO: 'DNAlec/vm2api', VM2API_SQLITE_LAST_TAG: 'v1.5.074-nekocloud.1' }, 'v1.5.074-nekocloud.1'],
    [{ VM2API_GITHUB_REPO: 'DNAlec/vm2api', VM2API_SQLITE_LAST_TAG: 'v2.0.16' }, null],
  ]) {
    const status = await buildUpdateStatus({
      env,
      fetchImpl,
      dbEngine: 'sqlite',
      currentVersion: '1.5.074-nekocloud.1',
    })
    assert.equal(status.sqlite_last_tag, expected)
    if (env.VM2API_SQLITE_LAST_TAG && !expected) assert.equal(status.keep_sqlite_command, '')
    else if (env.VM2API_SQLITE_LAST_TAG)
      assert.ok(status.keep_sqlite_command.includes(`VM2API_SQLITE_LAST_TAG=${expected} `))
    else assert.ok(!status.keep_sqlite_command.includes('VM2API_SQLITE_LAST_TAG='))
  }
})

test('component comparisons use the upstream base while release tags retain the fork revision', () => {
  assert.equal(compareSemver('2.0.2-nekocloud.1', '2.0.2'), 0)
  assert.equal(compareSemver('2.0.2-nekocloud.1', '1.5.160'), 1)
  assert.equal(compareSemver('2.0.2-nekocloud.1', '2.0.3'), -1)
  assert.equal(normalizeTag('v2.0.2-nekocloud.1-arm64'), 'v2.0.2-nekocloud.1')
  assert.equal(imageTagFor('v2.0.2-nekocloud.1', 'arm64'), 'v2.0.2-nekocloud.1-arm64')
})

test('fork VERSION update status includes only newer upstream changes and keeps its display version', async (t) => {
  clearReleaseCache()
  const root = fs.mkdtempSync(path.join(os.tmpdir(), 'vm2api-fork-release-'))
  t.after(() => {
    clearReleaseCache()
    fs.rmSync(root, { recursive: true, force: true })
  })
  fs.writeFileSync(path.join(root, 'CHANGELOG.md'), FIXTURE)
  for (const [current, base, newer] of [
    ['1.2.6-nekocloud.1', 'v1.2.6-nekocloud.1', ['1.2.7']],
    ['1.2.7-nekocloud.1', 'v1.2.7-nekocloud.1', []],
  ]) {
    fs.writeFileSync(path.join(root, 'VERSION'), `${current}\n`)
    const status = await buildUpdateStatus({
      projectRoot: root,
      cacheMs: 0,
      dbEngine: 'postgres',
      fetchImpl: releaseFetch,
    })
    assert.equal(status.current, current)
    assert.equal(status.current_tag, base)
    assert.equal(status.update_available, newer.length > 0)
    assert.deepEqual(
      status.changelog.map((entry) => entry.version),
      newer,
    )
    assert.equal(status.needs_wrap_cli_sync, false, 'old wrap-cli changes must not be advertised as pending')
  }
  assert.equal(publicRelease({ tag_name: 'v1.2.8-nekocloud.1' }).tag, 'v1.2.8-nekocloud.1')
})

test('fork releases preserve the exact target and compare revisions with the configured repository', async (t) => {
  clearReleaseCache()
  t.after(clearReleaseCache)
  const seen = []
  const fetchImpl = async (url) => {
    seen.push(url)
    return { ok: true, json: async () => ({ tag_name: 'v2.0.16-nekocloud.2' }) }
  }
  const env = { VM2API_GITHUB_REPO: 'DNAlec/vm2api' }
  const status = await buildUpdateStatus({ currentVersion: '2.0.16-nekocloud.1', dbEngine: 'postgres', env, fetchImpl })
  assert.equal(status.current_tag, 'v2.0.16-nekocloud.1')
  assert.equal(status.latest_tag, 'v2.0.16-nekocloud.2')
  assert.equal(status.update_available, true)
  assert.equal(seen[0], 'https://api.github.com/repos/DNAlec/vm2api/releases/latest')
  assert.match(
    status.upgrade_command,
    /sudo env VM2API_GITHUB_REPO=DNAlec\/vm2api bash -s -- upgrade --version v2\.0\.16-nekocloud\.2/,
  )
  const root = fs.mkdtempSync(path.join(os.tmpdir(), 'vm2api-release-fork-'))
  t.after(() => fs.rmSync(root, { recursive: true, force: true }))
  fs.writeFileSync(path.join(root, 'VERSION'), '2.0.16-nekocloud.1\n')
  const docker = dockerFixture(root)
  const result = await startHostUpgrade({
    ...docker.options,
    env,
    projectRoot: root,
    dbEngine: 'postgres',
    confirm: true,
    fetchImpl,
  })
  assert.equal(result.status, 202)
  const args = docker.calls.find((call) => call.args[0] === 'run').args
  assert.ok(args.includes('VM2API_GITHUB_REPO=DNAlec/vm2api'))
  assert.ok(args.includes('v2.0.16-nekocloud.2'))
  await buildUpdateStatus({
    currentVersion: '2.0.16-nekocloud.2',
    dbEngine: 'postgres',
    env: { VM2API_GITHUB_REPO: 'other/repo' },
    fetchImpl,
  })
  assert.equal(seen[1], 'https://api.github.com/repos/other/repo/releases/latest', 'cache must not cross repositories')
  const invalid = await buildUpdateStatus({
    currentVersion: '2.0.16-nekocloud.2',
    dbEngine: 'postgres',
    env: { VM2API_GITHUB_REPO: '../invalid' },
    fetchImpl,
  })
  assert.equal(invalid.repo, null)
  assert.equal(invalid.source_error, 'invalid_repository')
  assert.equal(seen.length, 2)
  const invalidDocker = dockerFixture(root)
  const invalidUpgrade = await startHostUpgrade({
    ...invalidDocker.options,
    env: { VM2API_GITHUB_REPO: '../invalid' },
    projectRoot: root,
    dbEngine: 'postgres',
    version: 'v2.0.16-nekocloud.2',
    confirm: true,
    fetchImpl,
  })
  assert.equal(invalidUpgrade.status, 400)
  assert.equal(invalidUpgrade.error.code, 'invalid_repository')
  assert.equal(
    invalidDocker.calls.some((call) => call.args[0] === 'run'),
    false,
  )
  assert.equal(seen.length, 2)
})
