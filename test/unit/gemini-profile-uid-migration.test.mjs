import { execFileSync } from 'node:child_process'
import test from 'node:test'
import { fileURLToPath } from 'node:url'

test('Gemini profile UID migration preserves credentials and supports recovery', () => {
  execFileSync(
    'python3',
    ['-B', fileURLToPath(new URL('./gemini-profile-uid-migration.py', import.meta.url))],
    { timeout: 30_000, stdio: 'pipe' },
  )
})
