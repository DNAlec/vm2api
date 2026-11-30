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
import { missingPromptPresets } from './prompt-presets'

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
  const missingPresets = missingPromptPresets(rules)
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
        <Label htmlFor='google-normalize-identity'>内置身份归一化</Label>
        <Switch
          id='google-normalize-identity'
          checked={compat.craggemini_normalize_identity !== false}
          onCheckedChange={(checked) =>
            onChange({ ...compat, craggemini_normalize_identity: checked })
          }
        />
      </div>
      <p className='text-xs leading-5 text-muted-foreground'>
        关闭后保留客户端身份，仅执行自定义规则与必要的传输清理。
      </p>
      <Label htmlFor='google-prompt-injection-scope'>注入区识别范围</Label>
      <select
        id='google-prompt-injection-scope'
        className='w-full rounded border bg-background p-2 text-sm'
        value={String(compat.craggemini_prompt_injection_scope || 'explicit')}
        onChange={(e) =>
          onChange({
            ...compat,
            craggemini_prompt_injection_scope: e.target.value,
          })
        }
      >
        <option value='explicit'>仅明确指令标签（默认）</option>
        <option value='leading'>兼容开场注入前缀</option>
      </select>
      <p className='text-xs leading-5 text-muted-foreground'>
        默认保留普通用户正文。兼容模式会将首个助手回复之前、最后一段用户文本之前的文本视为注入指令；仅在客户端用多段文本分隔预置指令和问题时启用，避免改写用户提供的文档。
      </p>
      <Label htmlFor='google-prompt-rewrite-order'>自定义规则执行顺序</Label>
      <select
        id='google-prompt-rewrite-order'
        className='w-full rounded border bg-background p-2 text-sm'
        value={String(
          compat.craggemini_prompt_rewrite_order || 'after_identity'
        )}
        onChange={(e) =>
          onChange({
            ...compat,
            craggemini_prompt_rewrite_order: e.target.value,
          })
        }
      >
        <option value='after_identity'>内置身份归一化之后（默认）</option>
        <option value='before_identity'>内置身份归一化之前（AM 兼容）</option>
      </select>
      <Label htmlFor='google-prompt-sideload'>系统提示词侧载</Label>
      <select
        id='google-prompt-sideload'
        className='w-full rounded border bg-background p-2 text-sm'
        value={String(compat.craggemini_prompt_sideload || 'off')}
        onChange={(e) =>
          onChange({ ...compat, craggemini_prompt_sideload: e.target.value })
        }
      >
        <option value='off'>关闭（默认）</option>
        <option value='auto'>自动（长提示词或框架指令）</option>
        <option value='always'>始终（符合迁移条件时）</option>
      </select>
      <p className='text-xs leading-5 text-muted-foreground'>
        将调用方系统指令作为上下文放入首条用户消息，其权限随用户消息处理；全局系统提示词保留原位。有缓存标记、签名或后置系统指令时保留原结构。关闭清理时侧载也不生效。
      </p>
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
        按所选顺序执行内置身份归一化与自定义规则。通配符模式忽略大小写，*
        匹配同行文本；\* 匹配星号，\n / \r / \t
        表示换行、回车和制表符。保留围栏代码块和工具参数；行内代码按规则开关处理。关闭清理时规则也不生效。
      </p>
      <Button
        type='button'
        variant='outline'
        size='sm'
        disabled={
          !missingPresets.length || rules.length + missingPresets.length > 32
        }
        onClick={() =>
          onChange({
            ...compat,
            craggemini_prompt_rewrite_order: 'before_identity',
            craggemini_prompt_rewrite_rules: [...rules, ...missingPresets],
          })
        }
      >
        加入 AM 兼容预置（{missingPresets.length} 条）
      </Button>
      <p className='text-xs leading-5 text-muted-foreground'>
        加入 12
        条常见客户端规则，保留已有同名规则，并切换为归一化之前执行。新预置启用行内代码匹配，注入区范围保持当前设置。含
        * 的删除规则可能删除整行，请按需启用；需要保留至少{' '}
        {missingPresets.length} 个空位。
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
          <select
            aria-label={`规则 ${index + 1} 匹配方式`}
            className='w-full rounded border bg-background p-2 text-sm'
            value={rule.matching ?? 'literal'}
            onChange={(e) =>
              update(index, {
                matching: e.target.value as PromptRewriteRule['matching'],
              })
            }
          >
            <option value='literal'>字面匹配（区分大小写）</option>
            <option value='glob'>通配符（忽略大小写）</option>
          </select>
          <div className='flex items-center justify-between gap-2'>
            <Label htmlFor={`prompt-rule-inline-${index}`}>匹配行内代码</Label>
            <Switch
              id={`prompt-rule-inline-${index}`}
              aria-label={`规则 ${index + 1} 匹配行内代码`}
              checked={rule.inlineCode === true}
              onCheckedChange={(inlineCode) => update(index, { inlineCode })}
            />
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
              matching: 'glob',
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
