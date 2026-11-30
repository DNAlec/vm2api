import type { PromptRewriteRule } from './google-prompt'

// AM's recommended client-compatibility rules; deliberately opt-in so an
// existing configuration is never replaced or silently expanded on upgrade.
const definitions: [string, string, string, 'prompt' | 'all'][] = [
  ['preset-opencode', 'You are an AI agent running in OpenCode*', '', 'prompt'],
  [
    'preset-claude-code-agent',
    'You are an interactive agent that helps users with software engineering tasks*',
    '',
    'prompt',
  ],
  [
    'preset-opencode-session-move',
    '*tools.opencode.session*move*',
    'tools.opencode.session_relocate',
    'all',
  ],
  [
    'preset-dsh-identity',
    'You are an AI agent powered by DeepSeek Harness*',
    '',
    'prompt',
  ],
  [
    'preset-dsh-model',
    'You are a coding agent powered by *gemini*',
    '',
    'prompt',
  ],
  [
    'preset-dsh-browser-context',
    '*The browser provides no implicit DOM, route, or screenshot context*',
    'The browser exposes no DOM tree, route list, or page screenshot context',
    'prompt',
  ],
  ['preset-workbuddy', '*WorkBuddy*', '', 'all'],
  [
    'preset-workbuddy-powered-by',
    '*This conversation is powered by *',
    'Selected model: ',
    'prompt',
  ],
  [
    'preset-codex-desktop-context',
    '*# Codex desktop context*',
    '# Desktop application context',
    'prompt',
  ],
  ['preset-codex-as-role', '*as Codex:*', 'as an assistant:', 'prompt'],
  [
    'preset-codex-intro',
    '*the codex cli is an open*source project*',
    '',
    'prompt',
  ],
  ['preset-anthropic-billing', '*x-anthropic-billing-header:*', '', 'prompt'],
]
export const AM_PROMPT_PRESETS: readonly PromptRewriteRule[] = definitions.map(
  ([id, pattern, replacement, scope]) => ({
    id,
    pattern,
    replacement,
    scope,
    matching: 'glob',
    enabled: true,
    inlineCode: true,
  })
)
export function missingPromptPresets(rules: PromptRewriteRule[]) {
  const ids = new Set(rules.map((rule) => rule.id))
  return AM_PROMPT_PRESETS.filter((rule) => !ids.has(rule.id)).map((rule) => ({
    ...rule,
  }))
}
