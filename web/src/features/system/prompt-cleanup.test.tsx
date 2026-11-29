import { Children, isValidElement, type ReactNode } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { expect, it, vi } from 'vitest'
import { cragGeminiPromptProblem } from './google-prompt'
import { PromptCleanup } from './prompt-cleanup'

function elements(
  node: ReactNode
): React.ReactElement<Record<string, unknown>>[] {
  return Children.toArray(node).flatMap((child) =>
    isValidElement<{ children?: ReactNode }>(child)
      ? [child, ...elements(child.props.children)]
      : []
  )
}
it('renders defaults and updates a rule without losing other settings', () => {
  const onChange = vi.fn()
  const compat = {
    other: 'keep',
    craggemini_prompt_rewrite_rules: [
      { id: 'r1', pattern: 'old', replacement: 'new', scope: 'prompt' },
    ],
  }
  const tree = PromptCleanup({ compat, onChange })
  expect(renderToStaticMarkup(tree)).toContain('同时清理工具描述')
  const input = elements(tree).find(
    (el) => el.props['aria-label'] === '规则 1 匹配文本'
  )!
  ;(input.props.onChange as (event: { target: { value: string } }) => void)({
    target: { value: 'next' },
  })
  expect(onChange).toHaveBeenCalledWith({
    ...compat,
    craggemini_prompt_rewrite_rules: [
      { ...compat.craggemini_prompt_rewrite_rules[0], pattern: 'next' },
    ],
  })
})
it('blocks saving invalid or duplicate rules and accepts valid literal rules', () => {
  const rule = { id: 'r1', pattern: 'a.*', replacement: '$&', scope: 'all' }
  expect(
    cragGeminiPromptProblem({ craggemini_prompt_rewrite_rules: [rule] })
  ).toBeNull()
  for (const rules of [
    [{ ...rule, pattern: '' }],
    [rule, rule],
    Array(33).fill(rule),
    [{ ...rule, replacement: 'a'.repeat(2049) }],
  ]) {
    expect(
      cragGeminiPromptProblem({ craggemini_prompt_rewrite_rules: rules })
    ).toBeTruthy()
  }
})
it('adds a rule using the UUID helper that supports HTTP admin pages', () => {
  const onChange = vi.fn()
  const tree = PromptCleanup({ compat: {}, onChange })
  const add = elements(tree).find(
    (el) =>
      Array.isArray(el.props.children) && el.props.children[0] === '添加规则（'
  )!
  ;(add.props.onClick as () => void)()
  expect(
    onChange.mock.calls[0][0].craggemini_prompt_rewrite_rules[0].id
  ).toMatch(/^[a-zA-Z0-9_-]{1,64}$/)
})

it('keeps identity and sideload controls independent and exposes opt-in presets', () => {
  const onChange = vi.fn()
  const compat = { craggemini_prompt_normalization: 'strict' }
  const tree = PromptCleanup({ compat, onChange })
  const controls = elements(tree)
  const identity = controls.find(
    (el) =>
      el.props.id === 'google-normalize-identity' && el.props.onCheckedChange
  )!
  ;(identity.props.onCheckedChange as (checked: boolean) => void)(false)
  expect(onChange).toHaveBeenLastCalledWith({
    ...compat,
    craggemini_normalize_identity: false,
  })
  const sideload = controls.find(
    (el) => el.props.id === 'google-prompt-sideload'
  )!
  ;(sideload.props.onChange as (e: { target: { value: string } }) => void)({
    target: { value: 'auto' },
  })
  expect(onChange).toHaveBeenLastCalledWith({
    ...compat,
    craggemini_prompt_sideload: 'auto',
  })
  const presets = controls.find(
    (el) =>
      Array.isArray(el.props.children) &&
      el.props.children[0] === '加入 AM 兼容预置（'
  )!
  ;(presets.props.onClick as () => void)()
  const next = onChange.mock.calls[onChange.mock.calls.length - 1][0]
  expect(next.craggemini_prompt_rewrite_rules).toHaveLength(12)
  expect(
    next.craggemini_prompt_rewrite_rules.every(
      (rule: { matching: string }) => rule.matching === 'glob'
    )
  ).toBe(true)
  expect(cragGeminiPromptProblem(next)).toBeNull()
  const second = elements(PromptCleanup({ compat: next, onChange })).find(
    (el) =>
      Array.isArray(el.props.children) &&
      el.props.children[0] === '加入 AM 兼容预置（'
  )!
  expect(second.props.disabled).toBe(true)
})

it('validates glob rules, preserves literal rules and refuses empty glob matches', () => {
  const base = { id: 'r1', pattern: '*', replacement: '', scope: 'prompt' }
  expect(
    cragGeminiPromptProblem({ craggemini_prompt_rewrite_rules: [base] })
  ).toBeNull()
  expect(
    cragGeminiPromptProblem({
      craggemini_prompt_rewrite_rules: [{ ...base, matching: 'glob' }],
    })
  ).toBeTruthy()
  expect(
    cragGeminiPromptProblem({
      craggemini_prompt_rewrite_rules: [
        { ...base, matching: 'glob', pattern: '\\*' },
      ],
    })
  ).toBeNull()
  expect(
    cragGeminiPromptProblem({ craggemini_prompt_sideload: 'bad' })
  ).toBeTruthy()
})
