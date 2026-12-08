import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it, vi } from 'vitest'
import { copyDefaults, copyLabels } from './crag-catalog'
import { PreviewCanvas } from './crag-preview'
import {
  ancestorOrigin,
  parseDraftMessage,
  validOrigin,
} from './crag-preview-protocol'

const plan = {
  sku: 'draft-1',
  term: '1m',
  amount_minor: 100,
  slot_limit: 1,
}
const message = {
  type: 'crag-preview:draft',
  draft: { plans: [plan] },
  theme: 'light',
  edit: true,
  seq: 1,
  selected: 'draft-1',
}

describe('CRAG draft boundary', () => {
  it('accepts unfinished prices and slots without presenting a free plan', () => {
    expect(
      parseDraftMessage({
        ...message,
        draft: { plans: [{ ...plan, amount_minor: null, slot_limit: null }] },
      })
    ).not.toBeNull()
    const html = renderToStaticMarkup(
      <PreviewCanvas
        draft={{ plans: [{ ...plan, amount_minor: 0, slot_limit: 0 }] }}
        selected={null}
        onPick={vi.fn()}
      />
    )
    expect(html).toContain('未定价')
    expect(html).toContain('槽位待填写')
    expect(html).not.toContain('¥0')
  })

  it('shows the Telegram group on the preview canvas', () => {
    const html = renderToStaticMarkup(
      <PreviewCanvas
        draft={{ plans: [plan] }}
        selected={null}
        onPick={vi.fn()}
      />
    )
    expect(html).toContain('href="https://t.me/vm2api"')
    expect(html).toContain('TG 群')
  })

  it('rejects invalid theme, edit and duplicate draft ids', () => {
    expect(parseDraftMessage({ ...message, theme: 'system' })).toBeNull()
    expect(parseDraftMessage({ ...message, edit: 'true' })).toBeNull()
    expect(
      parseDraftMessage({ ...message, draft: { plans: [plan, plan] } })
    ).toBeNull()
  })

  it.each([
    null,
    [],
    'draft',
    {},
    { ...message, draft: null },
    { ...message, draft: { plans: {} } },
    { ...message, seq: -1 },
    { ...message, seq: 0.5 },
    { ...message, selected: {} },
    { ...message, theme: undefined },
    { ...message, edit: undefined },
  ])('rejects malformed envelopes: %j', (invalid) => {
    expect(parseDraftMessage(invalid)).toBeNull()
  })

  it.each([
    { sku: '' },
    { sku: 'custom' },
    { term: 'forever' },
    { name: 'a'.repeat(121) },
    { description: 'a'.repeat(501) },
    { amount_minor: -1 },
    { amount_minor: Number.MAX_SAFE_INTEGER + 1 },
    { amount_minor: '100' },
    { slot_limit: -1 },
    { slot_limit: {} },
    { remaining: -1 },
    { stock: 0.5 },
    { renewable: 'false' },
    { enabled: 0 },
    { months: 0 },
  ])('rejects invalid plan values: %j', (invalid) => {
    expect(
      parseDraftMessage({
        ...message,
        draft: { plans: [{ ...plan, ...invalid }] },
      })
    ).toBeNull()
  })

  it('bounds the catalogue and validates copy without permitting unknown keys', () => {
    const plans = Array.from({ length: 128 }, (_, index) => ({
      ...plan,
      sku: `draft-${index}`,
    }))
    expect(parseDraftMessage({ ...message, draft: { plans } })).not.toBeNull()
    expect(
      parseDraftMessage({
        ...message,
        draft: { plans: [...plans, { ...plan, sku: 'overflow' }] },
      })
    ).toBeNull()
    for (const presentation of [
      { title: {} },
      { title: 'a'.repeat(121) },
      { description: 'a'.repeat(501) },
      { unknown: 'copy' },
    ]) {
      expect(
        parseDraftMessage({ ...message, draft: { plans: [], presentation } })
      ).toBeNull()
    }
    expect(
      parseDraftMessage({
        ...message,
        seq: undefined,
        draft: { plans: [], presentation: copyDefaults, commerce: null },
      })
    ).not.toBeNull()
  })

  it('accepts presentation.layout instead of discarding the whole draft', () => {
    for (const layout of [
      {},
      null,
      { plan_columns: 3, orders_position: 'side' },
      { card_density: 'compact', show_monthly_price: false },
      { featured_sku: 'quarter', featured_label: '最超值' },
      // 取值非法与未知键都交 normalizeLayout 兜底，不该让草稿整条失效。
      { plan_columns: 9 },
      { orders_position: 'float' },
      { hero_video: 'x' },
    ]) {
      const parsed = parseDraftMessage({
        ...message,
        draft: { plans: [], presentation: { title: '订阅', layout } },
      })
      expect(parsed).not.toBeNull()
      expect(parsed?.draft.presentation?.layout).toEqual(layout)
    }
  })

  it('still rejects a layout that is not an object', () => {
    for (const layout of ['side', 3, true, []]) {
      expect(
        parseDraftMessage({
          ...message,
          draft: { plans: [], presentation: { layout } },
        })
      ).toBeNull()
    }
  })

  it('validates commerce without fabricating limits', () => {
    const commerce = {
      unit_amount_minor: 125,
      max_amount_minor: 999900,
      min_slots: 7,
      max_slots: 250,
      min_months: 3,
      max_months: 60,
    }
    expect(
      parseDraftMessage({ ...message, draft: { plans: [], commerce } })?.draft
        .commerce
    ).toEqual(commerce)
    for (const invalid of [
      {},
      { ...commerce, min_slots: 251 },
      { ...commerce, min_months: 61 },
      { ...commerce, unit_amount_minor: 0 },
      { ...commerce, custom_enabled: 'true' },
    ]) {
      expect(
        parseDraftMessage({
          ...message,
          draft: { plans: [], commerce: invalid },
        })
      ).toBeNull()
    }
    const html = renderToStaticMarkup(
      <PreviewCanvas
        draft={{ plans: [], commerce }}
        selected='custom'
        onPick={vi.fn()}
      />
    )
    expect(html).toContain('7–250 槽位')
    expect(html).toContain('3–60 个月')
  })

  it('uses the first legal ancestor, with referrer fallback only when needed', () => {
    const location = {
      ancestorOrigins: [
        'null',
        'https://admin.example',
        'https://outer.example',
      ],
    } as unknown as Location
    expect(ancestorOrigin(location, 'https://other.example/page')).toBe(
      'https://admin.example'
    )
    expect(
      ancestorOrigin({} as Location, 'https://fallback.example/page')
    ).toBe('https://fallback.example')
    expect(ancestorOrigin({} as Location, '')).toBeUndefined()
    for (const origin of ['null', '*', 'file://', 'https://admin.example/path'])
      expect(validOrigin(origin)).toBe(false)
    expect(validOrigin('http://localhost:8080')).toBe(true)
  })
})

describe('access-pass quote preview', () => {
  const commerce = {
    unit_amount_minor: 2000,
    max_amount_minor: 999900,
    min_slots: 1,
    max_slots: 100,
    min_months: 1,
    max_months: 12,
    custom_enabled: true,
    custom_renewable: true,
    access_pass: {
      enabled: true,
      amount_minor: 10000,
      bonus_slots: 2,
      bonus_days: 30,
    },
  }
  const fixedPlan = {
    ...plan,
    sku: 'fixed',
    name: '固定月卡',
    amount_minor: 50000,
    renewable: true,
  }

  function quoteFrom(html: string) {
    const quote = html.match(
      /<div aria-label="一次性授权与扩展槽位报价预览"[\s\S]*?<\/div>/
    )?.[0]
    expect(quote).toBeDefined()
    return quote!
  }

  it.each([true, false])(
    'quotes the selected fixed plan when custom_enabled=%s',
    (customEnabled) => {
      const html = renderToStaticMarkup(
        <PreviewCanvas
          draft={{
            plans: [fixedPlan],
            commerce: { ...commerce, custom_enabled: customEnabled },
          }}
          product='craggemini'
          selected='fixed'
          onPick={vi.fn()}
        />
      )
      const quote = quoteFrom(html)
      expect(quote).toContain('固定套餐（固定月卡）')
      expect(quote).toContain('<dd>¥500</dd>')
      expect(quote).toContain('¥600')
      expect(quote).not.toContain('¥120')
      expect(quote).not.toContain('月度扩展槽位（1 槽 × 1 个月）')
      expect(quote).toContain('后续续费仅按套餐锁定原价（¥500）计算')
    }
  )

  it.each([true, false])(
    'quotes the selected fixed plan for a grandfathered buyer when custom_enabled=%s',
    (customEnabled) => {
      const quote = quoteFrom(
        renderToStaticMarkup(
          <PreviewCanvas
            draft={{
              plans: [fixedPlan],
              commerce: { ...commerce, custom_enabled: customEnabled },
            }}
            product='craggemini'
            selected='fixed'
            viewerMode='grandfathered'
            onPick={vi.fn()}
          />
        )
      )
      expect(quote).toContain('老用户豁免（¥0）')
      expect(quote).toContain('固定套餐（固定月卡）')
      expect(quote).toContain('<dd>¥500</dd>')
      expect(quote).toContain('老用户仅买套餐应付（预览）')
      expect(quote).not.toContain('新用户一次结账应付（预览）')
      expect(quote).not.toContain('¥600')
      expect(quote).not.toContain('¥20')
      expect(quote).toContain('后续续费仅按套餐锁定原价（¥500）计算')
    }
  )

  it.each([
    { plans: [fixedPlan], sku: 'fixed', amount: '¥500' },
    { plans: [{ ...fixedPlan, remaining: 0 }], sku: 'custom', amount: '¥20' },
  ])(
    'selects an available purchase option when the grandfathered view hides the access pass: $sku',
    ({ plans, sku, amount }) => {
      const html = renderToStaticMarkup(
        <PreviewCanvas
          draft={{ plans, commerce }}
          product='craggemini'
          selected='access_pass'
          viewerMode='grandfathered'
          onPick={vi.fn()}
        />
      )
      expect(html).toContain(`data-sku="${sku}" data-active="true"`)
      expect(html).not.toContain('data-sku="access_pass"')
      expect(quoteFrom(html)).toContain(`<dd>${amount}</dd>`)
      expect(quoteFrom(html)).not.toContain('新用户首次开通应付（预览）')
    }
  )

  it('does not quote a hidden access pass when a grandfathered buyer has no extension options', () => {
    const quote = quoteFrom(
      renderToStaticMarkup(
        <PreviewCanvas
          draft={{
            plans: [],
            commerce: { ...commerce, custom_enabled: false },
          }}
          product='craggemini'
          selected='access_pass'
          viewerMode='grandfathered'
          onPick={vi.fn()}
        />
      )
    )
    expect(quote).toContain('老用户豁免（¥0）')
    expect(quote).not.toContain('应付（预览）')
    expect(quote).toContain('请选择可购买且已定价的套餐或使用权。')
  })

  it('defaults to the first available fixed plan before custom extensions', () => {
    const html = renderToStaticMarkup(
      <PreviewCanvas
        draft={{
          plans: [{ ...fixedPlan, sku: 'sold-out', remaining: 0 }, fixedPlan],
          commerce,
        }}
        product='craggemini'
        selected={null}
        onPick={vi.fn()}
      />
    )
    expect(html).toContain('data-sku="fixed" data-active="true"')
    expect(quoteFrom(html)).toContain('¥600')
  })

  it('defaults to custom extensions when no fixed plan is available', () => {
    const html = renderToStaticMarkup(
      <PreviewCanvas
        draft={{
          plans: [{ ...fixedPlan, remaining: 0 }],
          commerce,
        }}
        product='craggemini'
        selected={null}
        onPick={vi.fn()}
      />
    )
    expect(html).toContain('data-sku="custom" data-active="true"')
    expect(quoteFrom(html)).toContain('¥120')
  })

  it('quotes only the pass when explicitly selected beside fixed and custom plans', () => {
    const quote = quoteFrom(
      renderToStaticMarkup(
        <PreviewCanvas
          draft={{ plans: [fixedPlan], commerce }}
          product='craggemini'
          selected='access_pass'
          onPick={vi.fn()}
        />
      )
    )
    expect(quote).toContain('新用户首次开通应付（预览）')
    expect(quote).toContain('¥100')
    expect(quote).not.toContain('¥600')
    expect(quote).not.toContain('老用户仅买')
    expect(quote).toContain('后续可按需单独购买月度扩展槽位')
  })

  it('suppresses only the totals that exceed the order limit', () => {
    const quote = quoteFrom(
      renderToStaticMarkup(
        <PreviewCanvas
          draft={{
            plans: [fixedPlan],
            commerce: { ...commerce, max_amount_minor: 55000 },
          }}
          product='craggemini'
          selected='fixed'
          onPick={vi.fn()}
        />
      )
    )
    expect(quote).not.toContain('新用户一次结账应付（预览）')
    expect(quote).toContain('老用户仅买套餐应付（预览）')
    expect(quote).toContain('未使用优惠码时金额超过订单上限')
    expect(quote).not.toContain('锁定原价')
  })

  it.each([
    { selected: 'custom', max: 3000, minSlots: 2, pass: 10000 },
    { selected: 'access_pass', max: 9000, minSlots: 1, pass: 10000 },
    {
      selected: 'custom',
      max: Number.MAX_SAFE_INTEGER,
      minSlots: Number.MAX_SAFE_INTEGER,
      pass: 10000,
    },
  ])(
    'does not show an invalid total for $selected',
    ({ selected, max, minSlots, pass }) => {
      const quote = quoteFrom(
        renderToStaticMarkup(
          <PreviewCanvas
            draft={{
              plans: [],
              commerce: {
                ...commerce,
                max_amount_minor: max,
                min_slots: minSlots,
                max_slots: minSlots,
                access_pass: { ...commerce.access_pass, amount_minor: pass },
              },
            }}
            product='craggemini'
            selected={selected}
            onPick={vi.fn()}
          />
        )
      )
      expect(quote).not.toContain('应付（预览）')
      expect(quote).not.toContain('锁定原价')
      expect(quote).toContain('未使用优惠码时金额超过订单上限')
    }
  )

  it('accepts a total exactly at the order limit', () => {
    const quote = quoteFrom(
      renderToStaticMarkup(
        <PreviewCanvas
          draft={{
            plans: [fixedPlan],
            commerce: { ...commerce, max_amount_minor: 60000 },
          }}
          product='craggemini'
          selected='fixed'
          onPick={vi.fn()}
        />
      )
    )
    expect(quote).toContain('新用户一次结账应付（预览）')
    expect(quote).toContain('¥600')
  })

  it('does not quote an over-limit extension for a grandfathered buyer', () => {
    const quote = quoteFrom(
      renderToStaticMarkup(
        <PreviewCanvas
          draft={{
            plans: [fixedPlan],
            commerce: { ...commerce, max_amount_minor: 40000 },
          }}
          selected='fixed'
          viewerMode='grandfathered'
          onPick={vi.fn()}
        />
      )
    )
    expect(quote).not.toContain('应付（预览）')
    expect(quote).toContain('未使用优惠码时金额超过订单上限')
  })

  it.each(['new', 'grandfathered'] as const)(
    'does not promise a locked renewal price for a nonrenewable fixed plan in the %s view',
    (viewerMode) => {
      const quote = quoteFrom(
        renderToStaticMarkup(
          <PreviewCanvas
            draft={{
              plans: [{ ...fixedPlan, renewable: false }],
              commerce,
            }}
            product='craggemini'
            selected='fixed'
            viewerMode={viewerMode}
            onPick={vi.fn()}
          />
        )
      )
      expect(quote).toContain(viewerMode === 'new' ? '¥600' : '¥500')
      expect(quote).not.toContain('锁定原价')
      expect(quote).toContain('所选购买选项不支持续费')
    }
  )

  it.each([
    { selected: null, plans: [], custom_enabled: false },
    { selected: 'custom', plans: [fixedPlan], custom_enabled: false },
    { selected: 'missing', plans: [fixedPlan], custom_enabled: true },
    {
      selected: 'fixed',
      plans: [{ ...fixedPlan, enabled: false }],
      custom_enabled: true,
    },
    {
      selected: 'fixed',
      plans: [{ ...fixedPlan, remaining: 0 }],
      custom_enabled: false,
    },
    {
      selected: 'fixed',
      plans: [{ ...fixedPlan, amount_minor: null }],
      custom_enabled: true,
    },
    {
      selected: 'fixed',
      plans: [{ ...fixedPlan, amount_minor: 0 }],
      custom_enabled: true,
    },
  ])(
    'does not fabricate a payable total for an unavailable selection: %j',
    (draft) => {
      const quote = quoteFrom(
        renderToStaticMarkup(
          <PreviewCanvas
            draft={{
              plans: draft.plans,
              commerce: { ...commerce, custom_enabled: draft.custom_enabled },
            }}
            product='craggemini'
            selected={draft.selected}
            onPick={vi.fn()}
          />
        )
      )
      expect(quote).not.toContain('应付（预览）')
      expect(quote).not.toContain('锁定原价')
      expect(quote).toContain('请选择可购买且已定价的套餐或使用权。')
    }
  )
})

describe('draft canvas shared presentation', () => {
  it('keeps unfinished commerce cards distinct from zero-priced published plans', () => {
    const html = renderToStaticMarkup(
      <PreviewCanvas
        draft={{
          plans: [{ ...plan, amount_minor: 0, slot_limit: 0 }],
          commerce: {
            unit_amount_minor: 100,
            max_amount_minor: 10000,
            max_slots: 10,
            max_months: 12,
            custom_enabled: false,
          },
        }}
        selected={plan.sku}
        onPick={vi.fn()}
      />
    )
    expect(html).toContain('未定价')
    expect(html).toContain('槽位待填写')
    expect(html).not.toContain('¥0')
    expect(html).toContain('rounded-xl')
    expect(html).toContain('bg-primary/5')
  })

  it('keeps sold-out plans editable and isolates the selected delisted plan', () => {
    const draft = {
      plans: [
        { ...plan, remaining: 0 },
        { ...plan, sku: 'hidden', enabled: false, name: '下架套餐' },
      ],
    }
    const buyer = renderToStaticMarkup(
      <PreviewCanvas draft={draft} selected='hidden' onPick={vi.fn()} />
    )
    expect(buyer).not.toContain('下架套餐')
    expect(buyer).toContain('disabled=""')
    const editor = renderToStaticMarkup(
      <PreviewCanvas draft={draft} selected='hidden' edit onPick={vi.fn()} />
    )
    expect(editor).toContain('已售罄')
    expect(editor).toContain('下架套餐编辑区')
    expect(editor).not.toContain('disabled=""')
    expect(editor).toContain('仅预览，不可购买')
  })

  it('renders all eight copy fields and escapes draft text', () => {
    const draft = {
      plans: [
        { ...plan, name: '<b>名称</b>', description: '<script>说明</script>' },
      ],
      presentation: { title: '<img src=x>' },
    }
    const html = renderToStaticMarkup(
      <PreviewCanvas draft={draft} selected={null} edit onPick={vi.fn()} />
    )
    for (const label of Object.values(copyLabels))
      expect(html).toContain(`编辑${label}`)
    expect(html).toContain('&lt;img src=x&gt;')
    expect(html).toContain('&lt;b&gt;名称&lt;/b&gt;')
    expect(html).not.toContain('<script>')
    expect(html).not.toContain('contenteditable')
    expect(html).not.toMatch(/<button[^>]*>创建订单<\/button>/)
  })

  it('renders the new dual-product buyer page morphology for CRAG and CRAGGemini', () => {
    const parsed = parseDraftMessage({
      ...message,
      product: 'craggemini',
      draft: {
        plans: [
          {
            sku: 'craggemini-1m-10',
            term: '1m',
            amount_minor: 10000,
            slot_limit: 10,
            product: 'craggemini',
            stackable: true,
            name: 'CRAGGemini 1个月兑换码 · 10 槽',
          },
        ],
      },
    })
    expect(parsed).not.toBeNull()
    expect(parsed?.product).toBe('craggemini')
    expect(
      parseDraftMessage({
        ...message,
        product: 'unknown-product',
      })
    ).toBeNull()
    expect(
      parseDraftMessage({
        ...message,
        draft: { plans: [{ ...plan, product: 'unknown-product' }] },
      })
    ).toBeNull()

    const cragHtml = renderToStaticMarkup(
      <PreviewCanvas
        draft={{ plans: [plan] }}
        product='crag-v2'
        selected={null}
        onPick={vi.fn()}
      />
    )
    expect(cragHtml).toContain('Claude CRAG')
    expect(cragHtml).toContain('CRAGGemini')
    expect(cragHtml).toContain('CRAG 订阅与运行概况')
    expect(cragHtml).toContain('宿主机身份与云端历史订单')
    expect(cragHtml).toContain('迁移宿主机 ID')
    expect(cragHtml).toContain('微信支付')
    expect(cragHtml).toContain('支付宝')
    expect(cragHtml).toContain('本机订阅')
    expect(cragHtml).not.toContain('CRAGGemini 云端鉴权下载')

    const geminiHtml = renderToStaticMarkup(
      <PreviewCanvas
        draft={{ plans: [] }}
        product='craggemini'
        selected={null}
        onPick={vi.fn()}
      />
    )
    expect(geminiHtml).toContain('CRAGGemini 订阅')
    expect(geminiHtml).toContain('CRAGGemini 订阅与席位概况')
    expect(geminiHtml).toContain('CRAGGemini 云端鉴权下载')
    expect(geminiHtml).toContain('一键下载并安装到系统')
    expect(geminiHtml).toContain('下载完整安装包 (.tar.gz)')
    expect(geminiHtml).not.toContain('下载文件')
    expect(geminiHtml).not.toContain('获取全部 5 个必要文件链接')
    expect(geminiHtml).toContain('CRAGGemini 宿主机身份与云端历史订单')
    expect(geminiHtml).toContain('本机 CRAGGemini 订阅')
    expect(geminiHtml).toContain('按订单号取回订阅')
  })

  it('validates and renders CRAGGemini one-time access pass and monthly extension slots', () => {
    const geminiCommerce = {
      unit_amount_minor: 2000,
      max_amount_minor: 999900,
      min_slots: 1,
      max_slots: 100,
      min_months: 1,
      max_months: 12,
      custom_enabled: true,
      custom_renewable: true,
      access_pass: {
        enabled: true,
        amount_minor: 10000,
        bonus_slots: 2,
        bonus_days: 30,
        name: 'CRAGGemini 使用权',
        description:
          '一次性开通永久使用权，赠送 2 个槽位（30 天有效，不计入后续续费）。',
      },
    }

    const parsed = parseDraftMessage({
      ...message,
      product: 'craggemini',
      draft: { plans: [], commerce: geminiCommerce },
    })
    expect(parsed).not.toBeNull()
    expect(parsed?.draft.commerce?.access_pass).toEqual(
      geminiCommerce.access_pass
    )

    for (const badPass of [
      null,
      'yes',
      { ...geminiCommerce.access_pass, enabled: 'true' },
      { ...geminiCommerce.access_pass, amount_minor: 0 },
      { ...geminiCommerce.access_pass, bonus_slots: -1 },
      { ...geminiCommerce.access_pass, bonus_days: 0 },
      { ...geminiCommerce.access_pass, name: 'a'.repeat(121) },
      { ...geminiCommerce.access_pass, description: 'a'.repeat(501) },
    ]) {
      expect(
        parseDraftMessage({
          ...message,
          product: 'craggemini',
          draft: {
            plans: [],
            commerce: { ...geminiCommerce, access_pass: badPass },
          },
        })
      ).toBeNull()
    }

    // Combined checkout preview (plans: [], custom selected): ¥100 pass + ¥20 extension = ¥120 new user / ¥20 grandfathered.
    const combinedHtml = renderToStaticMarkup(
      <PreviewCanvas
        draft={{ plans: [], commerce: geminiCommerce }}
        product='craggemini'
        selected='custom'
        onPick={vi.fn()}
      />
    )
    expect(combinedHtml).toContain('新用户首次必选 · 一次性永久授权')
    expect(combinedHtml).toContain('一次买断 · 永久有效')
    expect(combinedHtml).toContain('一次付费 · 永不续费')
    expect(combinedHtml).toContain('待开通 · 需购买一次性授权')
    expect(combinedHtml).toContain('CRAGGemini 使用权')
    expect(combinedHtml).toContain('¥100')
    expect(combinedHtml).toContain('赠送 2 个槽位 · 30 天有效')
    expect(combinedHtml).toContain('开通即解锁云端专线一键安装与离线包下载')
    expect(combinedHtml).toContain('¥20')
    expect(combinedHtml).toContain('¥120')
    expect(combinedHtml).toContain('老用户（已享授权豁免）')
    expect(combinedHtml).toContain('支持整单抵扣')
    expect(combinedHtml).toContain('后续续费仅按扩展槽位锁定原价（¥20）计算')
    expect(combinedHtml).toContain('一键切机')
    expect(combinedHtml).not.toContain('暂无可购买的套餐')

    // Standalone access-pass selection preview: ¥100 payable only, still not empty even if custom_enabled=false.
    const passOnlyHtml = renderToStaticMarkup(
      <PreviewCanvas
        draft={{
          plans: [],
          commerce: { ...geminiCommerce, custom_enabled: false },
        }}
        product='craggemini'
        selected='access_pass'
        onPick={vi.fn()}
      />
    )
    expect(passOnlyHtml).toContain('data-sku="access_pass"')
    expect(passOnlyHtml).toContain('data-active="true"')
    expect(passOnlyHtml).toContain('已选：单独开通一次性授权（¥100）')
    expect(passOnlyHtml).toContain('新用户首次开通应付（预览）')
    expect(passOnlyHtml).toContain('未解锁 · 需先开通永久授权（预览）')
    expect(passOnlyHtml).toContain('立即开通一次性授权（¥100）')
    expect(passOnlyHtml).not.toContain('暂无可购买的套餐')
    expect(passOnlyHtml).not.toMatch(/<button[^>]*>创建订单<\/button>/)

    // Grandfathered buyer perspective hides threshold card and unlocks CF download preview.
    const grandfatheredHtml = renderToStaticMarkup(
      <PreviewCanvas
        draft={{ plans: [], commerce: geminiCommerce }}
        product='craggemini'
        selected='custom'
        viewerMode='grandfathered'
        onPick={vi.fn()}
      />
    )
    expect(grandfatheredHtml).toContain('已享永久授权（老用户豁免）')
    expect(grandfatheredHtml).toContain('老用户豁免（¥0）')
    expect(grandfatheredHtml).toContain('老用户仅买扩展应付（预览）')
    expect(grandfatheredHtml).toContain('¥20')
    expect(grandfatheredHtml).not.toContain('¥120')
    expect(grandfatheredHtml).toContain('已解锁 · CF 专线（预览）')
    expect(grandfatheredHtml).toContain('v0.6.18（最新）')
    expect(grandfatheredHtml).not.toContain('新用户首次必选 · 一次性永久授权')
    expect(grandfatheredHtml).not.toContain('立即开通一次性授权')

    // Edit mode exposes inline access-pass fields and price focus trigger.
    const editHtml = renderToStaticMarkup(
      <PreviewCanvas
        draft={{ plans: [], commerce: geminiCommerce }}
        product='craggemini'
        selected='access_pass'
        edit
        onPick={vi.fn()}
      />
    )
    expect(editHtml).toContain('编辑使用权名称')
    expect(editHtml).toContain('编辑使用权说明')
    expect(editHtml).toContain('aria-label="编辑使用权价格"')
  })
})
