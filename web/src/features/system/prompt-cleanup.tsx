import { randomUUID } from '@/lib/random-uuid'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import { Switch } from '@/components/ui/switch'
import { Textarea } from '@/components/ui/textarea'
import {
  cragGeminiPromptProblem,
  type PromptRewriteRule,
} from './google-prompt'

type Compat = Record<string, unknown>
export function PromptCleanup({
  compat,
  onChange,
}: {
  compat: Compat
  onChange: (next: Compat) => void
}) {
  const rules = (
    Array.isArray(compat.craggemini_prompt_rewrite_rules)
      ? compat.craggemini_prompt_rewrite_rules
      : []
  ) as PromptRewriteRule[]
  const updateRules = (next: PromptRewriteRule[]) =>
    onChange({ ...compat, craggemini_prompt_rewrite_rules: next })
  const update = (index: number, patch: Partial<PromptRewriteRule>) =>
    updateRules(
      rules.map((rule, i) => (i === index ? { ...rule, ...patch } : rule))
    )
  const problem = cragGeminiPromptProblem(compat)
  return (
    <div className='space-y-3 border-t pt-4'>
      <Label htmlFor='google-prompt-cleanup-mode'>提示词清理</Label>
      <select
        id='google-prompt-cleanup-mode'
        className='w-full rounded border bg-background p-2 text-sm'
        value={String(compat.craggemini_prompt_normalization || 'auto')}
        onChange={(e) =>
          onChange({
            ...compat,
            craggemini_prompt_normalization: e.target.value,
          })
        }
      >
        <option value='auto'>自动（默认）</option>
        <option value='strict'>严格</option>
        <option value='off'>关闭</option>
      </select>
      <div className='flex items-center justify-between gap-2'>
        <Label htmlFor='google-clean-tool-descriptions'>同时清理工具描述</Label>
        <Switch
          id='google-clean-tool-descriptions'
          checked={compat.craggemini_sanitize_tool_descriptions !== false}
          onCheckedChange={(checked) =>
            onChange({
              ...compat,
              craggemini_sanitize_tool_descriptions: checked,
            })
          }
        />
      </div>
      <p className='text-xs leading-5 text-muted-foreground'>
        自定义规则按顺序替换字面文本，不支持正则。用于系统提示词、用户消息内的指令段和工具描述；保留代码示例、消息角色及工具参数。关闭清理时自定义规则也不生效。
      </p>
      {rules.map((rule, index) => (
        <div key={rule.id || index} className='space-y-2 rounded border p-3'>
          <div className='flex items-center justify-between gap-2'>
            <span className='text-xs'>规则 {index + 1}</span>
            <Switch
              aria-label={`启用规则 ${index + 1}`}
              checked={rule.enabled !== false}
              onCheckedChange={(enabled) => update(index, { enabled })}
            />
            <Button
              type='button'
              variant='ghost'
              size='sm'
              onClick={() => updateRules(rules.filter((_, i) => i !== index))}
            >
              删除
            </Button>
          </div>
          <Input
            aria-label={`规则 ${index + 1} 匹配文本`}
            placeholder='匹配文本'
            value={rule.pattern}
            maxLength={512}
            onChange={(e) => update(index, { pattern: e.target.value })}
          />
          <Textarea
            aria-label={`规则 ${index + 1} 替换文本`}
            placeholder='替换文本（留空表示删除）'
            value={rule.replacement}
            maxLength={2048}
            rows={2}
            onChange={(e) => update(index, { replacement: e.target.value })}
          />
          <select
            aria-label={`规则 ${index + 1} 作用范围`}
            className='w-full rounded border bg-background p-2 text-sm'
            value={rule.scope ?? 'all'}
            onChange={(e) =>
              update(index, {
                scope: e.target.value as PromptRewriteRule['scope'],
              })
            }
          >
            <option value='all'>提示词与工具描述</option>
            <option value='prompt'>仅提示词</option>
            <option value='tools'>仅工具描述</option>
          </select>
        </div>
      ))}
      <Button
        type='button'
        variant='outline'
        size='sm'
        disabled={rules.length >= 32}
        onClick={() =>
          updateRules([
            ...rules,
            {
              id: randomUUID(),
              pattern: '',
              replacement: '',
              scope: 'all',
              enabled: true,
            },
          ])
        }
      >
        添加规则（{rules.length}/32）
      </Button>
      {problem && (
        <p role='alert' className='text-xs text-destructive'>
          {problem}
        </p>
      )}
    </div>
  )
}
