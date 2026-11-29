/** Literal, bounded operator rules. No regular expressions or cross-line wildcards. */
export const PROMPT_REWRITE_MAX_RULES = 32
export const PROMPT_REWRITE_MAX_PATTERN = 512
export const PROMPT_REWRITE_MAX_REPLACEMENT = 2048
const SCOPES = new Set(['all', 'prompt', 'tools'])

export function validatePromptRewriteRules(raw) {
  if (!Array.isArray(raw) || raw.length > PROMPT_REWRITE_MAX_RULES) {
    return [`提示词清理规则必须是最多 ${PROMPT_REWRITE_MAX_RULES} 项的数组`]
  }
  const problems = []
  const ids = new Set()
  for (const [index, rule] of raw.entries()) {
    const label = `提示词清理规则 ${index + 1}`
    if (!rule || typeof rule !== 'object' || Array.isArray(rule)) {
      problems.push(`${label} 必须是对象`)
      continue
    }
    if (typeof rule.id !== 'string' || !/^[a-zA-Z0-9_-]{1,64}$/.test(rule.id) || ids.has(rule.id)) {
      problems.push(`${label} id 必须是唯一的 1–64 位字母、数字、下划线或连字符`)
    }
    ids.add(rule.id)
    if (typeof rule.pattern !== 'string' || !rule.pattern.trim() || rule.pattern.length > PROMPT_REWRITE_MAX_PATTERN) {
      problems.push(`${label} 匹配文本必须为 1–${PROMPT_REWRITE_MAX_PATTERN} 字符`)
    }
    if (typeof rule.replacement !== 'string' || rule.replacement.length > PROMPT_REWRITE_MAX_REPLACEMENT) {
      problems.push(`${label} 替换文本必须为最多 ${PROMPT_REWRITE_MAX_REPLACEMENT} 字符的字符串`)
    }
    if (!SCOPES.has(rule.scope ?? 'all')) problems.push(`${label} scope 必须是 all / prompt / tools`)
    if (rule.enabled != null && typeof rule.enabled !== 'boolean') problems.push(`${label} enabled 必须是布尔值`)
  }
  return problems
}

export function normalizePromptRewriteRules(raw) {
  if (raw == null) return []
  const problems = validatePromptRewriteRules(raw)
  if (problems.length) throw new TypeError(problems.join('；'))
  return raw
    .filter((rule) => rule.enabled !== false)
    .map((rule) => ({
      id: rule.id,
      pattern: rule.pattern,
      replacement: rule.replacement,
      scope: rule.scope ?? 'all',
    }))
}

export function createPromptRewriteBudget() {
  return { growth: 32768, matches: 10000 }
}

export function rewritePromptSegment(text, rules, scope, appliedRules, budget) {
  let out = text
  for (const rule of rules || []) {
    if (rule.scope !== 'all' && rule.scope !== scope) continue
    if (rule.pattern === rule.replacement) continue
    let start = 0
    let index = out.indexOf(rule.pattern)
    if (index < 0) continue
    const chunks = []
    while (index >= 0) {
      budget.matches--
      budget.growth -= Math.max(0, rule.replacement.length - rule.pattern.length)
      if (budget.matches < 0 || budget.growth < 0) {
        throw Object.assign(new Error('Prompt rewrite rules exceed the request replacement budget.'), {
          code: 'gemini_inference_bad_input',
          status: 400,
          retryable: false,
          failoverable: false,
        })
      }
      chunks.push(out.slice(start, index), rule.replacement)
      start = index + rule.pattern.length
      index = out.indexOf(rule.pattern, start)
    }
    chunks.push(out.slice(start))
    out = chunks.join('')
    appliedRules.add(`custom:${rule.id}`)
  }
  return out
}
