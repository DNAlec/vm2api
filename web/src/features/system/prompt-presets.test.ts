import { expect, it } from 'vitest'
import { cragGeminiPromptProblem } from './google-prompt'
import { AM_PROMPT_PRESETS, missingPromptPresets } from './prompt-presets'

it('adds only missing preset IDs, preserves customized rules and does not share mutable records', () => {
  const modified = {
    ...AM_PROMPT_PRESETS[0],
    replacement: 'custom',
    enabled: false,
  }
  const existing = [modified]
  const missing = missingPromptPresets(existing)
  expect(missing).toHaveLength(11)
  const combined = [...existing, ...missing]
  expect(combined[0]).toBe(modified)
  expect(
    cragGeminiPromptProblem({ craggemini_prompt_rewrite_rules: combined })
  ).toBeNull()
  missing[0].replacement = 'changed'
  expect(AM_PROMPT_PRESETS[1].replacement).not.toBe('changed')
})
