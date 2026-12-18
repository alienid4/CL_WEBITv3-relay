// W-U102C：涵蓋台數與空表文字（「沒收到」「沒有符合」「已收 N 台，沒有…」「讀取失敗」四種不可混）
import { mount, flushPromises, type VueWrapper } from '@vue/test-utils'
import { computed, defineComponent, h, nextTick, onMounted, reactive, ref, Suspense, watch } from 'vue'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { collectEntry, countText, coverageEmpty, covStatus, emptyProps, gateTodo, tabNum, type CovStatus } from '../utils/coverageGate'
import Coverage from '../components/v2/Coverage.vue'
import Table from '../components/v2/Table.vue'
import Service from '../pages/v2/inventory/service.vue'
import Risk from '../pages/v2/risk.vue'
import { useSort } from '../composables/useSort'
import { useLatest } from '../composables/useLatest'
import { pickRiskTab, riskTabKeys } from '../utils/riskTabs'
import { candRows } from '../utils/hkCandidates'

const wrappers: VueWrapper[] = []
afterEach(() => { wrappers.splice(0).forEach(w => w.unmount()); vi.unstubAllGlobals() })

const SUM = (ok: number, stale = 0, scope = 5) => ({ kind: 'spec', counts: { ok, stale, failed: 0, pending: scope - ok - stale, unmanaged: 0, unsupported: 0, excluded: 0 },
  scope_total: scope, valid: ok, pct: scope ? Math.round(ok * 1000 / scope) / 10 : null, in_scope_states: ['ok', 'stale', 'failed', 'pending', 'unmanaged'],
  state_labels: { ok: '有資料', stale: '資料過期', failed: '收集失敗', pending: '已納管尚無資料', unmanaged: '未納管', unsupported: '不支援', excluded: '排除' },
  label: 'x', formula: 'x', source: 'x', stale_days: 8, platforms: ['Linux'], generated_at: '2026-12-16 10:00:00' })
const cov = (k: CovStatus['k'], received = 0, stale = 0, scope = 5): CovStatus => ({ kind: 'spec', k, received, stale, scope })

describe('涵蓋台數狀態（covStatus）', () => {
  it('讀取失敗 → error，不是 none', () => { expect(covStatus('spec', null, '資料覆蓋率載入失敗').k).toBe('error') })
  it('還沒讀到 → loading', () => { expect(covStatus('spec', null, '').k).toBe('loading') })
  it('一台都沒有資料（含過期）→ none', () => { expect(covStatus('spec', SUM(0), '').k).toBe('none') })
  it('只有過期資料 → some（有收到，只是過期）', () => { const s = covStatus('spec', SUM(0, 2), ''); expect(s.k).toBe('some'); expect(s.stale).toBe(2) })
  it('有收到 → some，已收／應收照後端數字', () => { const s = covStatus('spec', SUM(3, 0, 7), ''); expect(s).toMatchObject({ k: 'some', received: 3, scope: 7 }) })
  it('欄位缺了讀不懂 → error，不可當成 0 台', () => { expect(covStatus('spec', { counts: {} }, '').k).toBe('error'); expect(covStatus('spec', { scope_total: 5 }, '').k).toBe('error') })
})

describe('空表文字（coverageEmpty）', () => {
  it('a. 一台都沒收到 → 「沒收到」＋連結', () => {
    const v = coverageEmpty(cov('none'), { what: '硬體故障', to: '/v2/onboard' })
    expect(v).toMatchObject({ kind: 'none', text: '沒收到', to: '/v2/onboard' })
    expect(v.linkLabel).toBe('去納管／收集')
  })
  it('a. 連結目標被藏起來（to=null）→ 只寫「沒收到」，不給連結', () => {
    const v = coverageEmpty(cov('none'), { what: '硬體故障', to: null })
    expect(v).toMatchObject({ text: '沒收到', to: null, linkLabel: '' })
  })
  it('b. 有收到、篩選後沒有符合（篩選前有資料）→ 「沒有符合的…」，不管涵蓋數', () => {
    expect(coverageEmpty(cov('some', 3), { what: '服務', hasBase: true }).text).toBe('沒有符合的服務')
    expect(coverageEmpty(undefined, { what: '服務', hasBase: true }).text).toBe('沒有符合的服務')
  })
  it('b. 有篩選條件但篩選前數量不明：有收到才寫「沒有符合」，沒收到寫「沒收到」', () => {
    expect(coverageEmpty(cov('some', 3), { what: '軟體', queried: true }).text).toBe('沒有符合的軟體')
    expect(coverageEmpty(cov('none'), { what: '軟體', queried: true, to: '/v2/collect' }).text).toBe('沒收到')
  })
  it('c. 有收到、真的沒有 → 「已收 N 台，沒有…」', () => {
    expect(coverageEmpty(cov('some', 4), { what: '硬體故障' }).text).toBe('已收 4 台，沒有硬體故障')
    expect(coverageEmpty(cov('some', 4, 2), { what: '硬體故障' }).text).toBe('已收 4 台（另 2 台過期），沒有硬體故障')
  })
  it('讀取失敗不可顯示成 0 台或「沒有」', () => {
    const v = coverageEmpty(cov('error'), { what: '硬體故障' })
    expect(v.kind).toBe('error')
    expect(v.text).toBe('涵蓋台數讀取失敗')
    expect(v.text).not.toMatch(/沒有|0 台/)
    // 就算有篩選條件也一樣：讀不到就是不知道
    expect(coverageEmpty(cov('error'), { what: '軟體', queried: true }).text).toBe('涵蓋台數讀取失敗')
  })
  it('還在讀 → 載入中，不先寫「沒有」', () => {
    expect(coverageEmpty(cov('loading'), { what: '硬體故障' }).text).toBe('載入中…')
    expect(coverageEmpty(null, { what: '硬體故障' }).text).toBe('載入中…')
  })
  it('emptyProps 給 V2Table 的三個屬性；collectEntry 優先 6.1、被藏就換 6.2、都藏就 null', () => {
    expect(emptyProps(cov('none'), { what: 'x', to: '/v2/onboard' })).toEqual({ empty: '沒收到', emptyTo: '/v2/onboard', emptyLinkLabel: '去納管／收集' })
    expect(collectEntry(() => true)).toBe('/v2/onboard')
    expect(collectEntry(p => p !== '/v2/onboard')).toBe('/v2/collect')
    expect(collectEntry(() => false)).toBeNull()
  })
})

describe('V2Coverage 元件：頁首「已收 N 台／應收 M 台」與 state 事件', () => {
  function mountCov(fetcher: (p: string, o: any) => any) {
    for (const [k, v] of Object.entries({ ref, computed, watch, onMounted })) vi.stubGlobal(k, v)
    vi.stubGlobal('useApi', () => ({ apiFetch: vi.fn(async (p: string, o: any) => fetcher(p, o)) }))
    const states: CovStatus[] = []
    const w = mount(Coverage, { props: { kind: 'spec', onState: (s: CovStatus) => states.push(s) }, global: { stubs: { InfoNote: true, V2Table: true } } })
    wrappers.push(w)
    return { w, states }
  }
  it('讀得到 → 「已收 3 台／應收 7 台」，state=some', async () => {
    const { w, states } = mountCov(() => SUM(3, 0, 7))
    await flushPromises()
    expect(w.find('[data-test="cov-recv"]').text().replace(/\s+/g, '')).toBe('已收3台／應收7台')
    expect(states.at(-1)).toMatchObject({ k: 'some', received: 3, scope: 7 })
  })
  it('一台都沒收到 → 「已收 0 台／應收 5 台」，state=none', async () => {
    const { w, states } = mountCov(() => SUM(0, 0, 5))
    await flushPromises()
    expect(w.find('[data-test="cov-recv"]').text().replace(/\s+/g, '')).toBe('已收0台／應收5台')
    expect(states.at(-1)?.k).toBe('none')
  })
  it('讀取失敗 → 顯示失敗原因、state=error，不出現「已收 0 台」', async () => {
    const { w, states } = mountCov(() => { throw Object.assign(new Error('boom'), { status: 500 }) })
    await flushPromises()
    expect(w.text()).toContain('載入失敗')
    expect(w.text()).not.toContain('已收 0 台')
    expect(w.find('[data-test="cov-recv"]').exists()).toBe(false)
    expect(states.at(-1)?.k).toBe('error')
  })
  it('kind 換了（1.3 切頁籤）→ 重新讀', async () => {
    const calls: string[] = []
    for (const [k, v] of Object.entries({ ref, computed, watch, onMounted })) vi.stubGlobal(k, v)
    vi.stubGlobal('useApi', () => ({ apiFetch: vi.fn(async (_p: string, o: any) => { calls.push(o.query.kind); return SUM(1) }) }))
    const w = mount(Coverage, { props: { kind: 'spec' }, global: { stubs: { InfoNote: true, V2Table: true } } })
    wrappers.push(w)
    await flushPromises()
    await w.setProps({ kind: 'storage' })
    await flushPromises()
    expect(calls).toEqual(['spec', 'storage'])
  })
})

describe('V2Table 空表連結', () => {
  const NuxtLink = defineComponent({ props: ['to'], setup(p, { slots }) { return () => h('a', { class: 'nl', 'data-to': p.to }, slots.default?.()) } })
  function mountTable(props: any) {
    for (const [k, v] of Object.entries({ ref, computed, watch })) vi.stubGlobal(k, v)
    vi.stubGlobal('useAuth', () => ({ isViewer: ref(false) }))
    vi.stubGlobal('useSort', useSort)
    vi.stubGlobal('useTableExport', () => ({ exportTable: () => {}, busy: ref(false) }))
    vi.stubGlobal('useV2ExportName', () => (s: string) => s)
    vi.stubGlobal('useToast', () => ({ showToast: () => {} }))
    const w = mount(Table, { props: { rows: [], cols: [{ k: 'a', label: 'A' }], ...props }, global: { stubs: { NuxtLink, SortTh: true, InfoNote: true } } })
    wrappers.push(w)
    return w
  }
  it('給 emptyTo 才出現連結', () => {
    const w = mountTable({ empty: '沒收到', emptyTo: '/v2/onboard', emptyLinkLabel: '去納管／收集' })
    expect(w.text()).toContain('沒收到')
    expect(w.find('a[data-test="empty-link"]').attributes('data-to')).toBe('/v2/onboard')
    const w2 = mountTable({ empty: '沒收到', emptyTo: null })
    expect(w2.find('a[data-test="empty-link"]').exists()).toBe(false)
  })
})

describe('7.4 服務盤點：空表四種文字（整頁掛載，flow 把 cov 當 slot 參數交下來）', () => {
  async function fixture(c: CovStatus | undefined, items: any[], visible = true, query: Record<string, string> = {}) {
    for (const [k, v] of Object.entries({ computed, ref, watch })) vi.stubGlobal(k, v)
    vi.stubGlobal('definePageMeta', () => {})
    const route = reactive({ query: { tab: 'list', ...query } })
    vi.stubGlobal('useRoute', () => route)
    vi.stubGlobal('useRouter', () => ({ push: vi.fn() }))
    vi.stubGlobal('useAuth', () => ({ isViewer: ref(true) }))
    vi.stubGlobal('useToast', () => ({ showToast: vi.fn() }))
    vi.stubGlobal('useGuardedFetch', () => ({ guardedFetch: vi.fn() }))
    vi.stubGlobal('useNavVisibility', () => ({ canSee: (p: string) => visible && p === '/v2/onboard' }))
    vi.stubGlobal('useApi', () => ({ apiFetch: vi.fn(async () => ({ items, summary: { live: items.length, current: items.length, stale: 0, hosts: items.length, exposed: 0, confirmed: 0, gone: 0 } })) }))
    const flow = defineComponent({ setup(_, { slots }) { return () => h('main', slots.extra?.({ tab: 'list', cov: c })) } })
    const table = defineComponent({ props: ['rows', 'empty', 'emptyTo', 'emptyLinkLabel'], setup(p) { return () => h('section', { class: 'rows' }, p.rows?.length ? p.rows.map((r: any) => h('div', r.host)) : [p.empty, p.emptyTo ? h('a', { class: 'go', href: p.emptyTo }, p.emptyLinkLabel) : null]) } })
    const w = mount(Service, { global: { components: { V2InventoryFlow: flow, V2Table: table }, stubs: { InfoNote: true } } })
    wrappers.push(w)
    await flushPromises()
    return w
  }
  it('一台都沒收到 → 沒收到＋連結', async () => {
    const w = await fixture(cov('none'), [])
    expect(w.find('.rows').text()).toContain('沒收到')
    expect(w.find('.rows a.go').attributes('href')).toBe('/v2/onboard')
  })
  it('一台都沒收到、納管頁被藏起來 → 只有「沒收到」，沒有連結', async () => {
    const w = await fixture(cov('none'), [], false)
    expect(w.find('.rows').text()).toBe('沒收到')
    expect(w.find('.rows a.go').exists()).toBe(false)
  })
  it('有收到、真的沒有 → 已收 N 台，沒有服務', async () => {
    const w = await fixture(cov('some', 6), [])
    expect(w.find('.rows').text()).toBe('已收 6 台，沒有服務')
  })
  it('有收到、卡片下鑽後沒有 → 沒有符合的服務', async () => {
    const w = await fixture(cov('some', 6), [], true, { card: 'gone' })
    expect(w.find('.rows').text()).toBe('沒有符合的服務')
  })
  it('涵蓋台數讀取失敗 → 涵蓋台數讀取失敗，不寫沒有、不寫 0 台', async () => {
    const w = await fixture(cov('error'), [])
    expect(w.find('.rows').text()).toBe('涵蓋台數讀取失敗')
  })
  it('沒收到時，數字卡不寫 0、右上角不寫「0 筆・0 台」', async () => {
    const w = await fixture(cov('none'), [])
    expect(w.text()).not.toMatch(/現行 0|0 筆・0 台/)
    expect(w.text()).toContain('現行 —')
    expect(w.text()).toContain('沒收到')
  })
})

describe('結論行／頁籤數字／要你處理的文字（utils）', () => {
  it('countText：有收到才寫台數', () => {
    expect(countText(cov('some', 3), 0)).toBe('0 台')
    expect(countText(cov('none'), 0)).toBe('沒收到')
    expect(countText(cov('error'), 0)).toBe('讀取失敗')
    expect(countText(cov('loading'), 0)).toBe('…')
  })
  it('tabNum：沒收到—、讀取失敗、載入中不顯示數字、有收到才給數字', () => {
    expect(tabNum(cov('some', 3), 2)).toBe('2')
    expect(tabNum(cov('none'), 0)).toBe('—')
    expect(tabNum(cov('error'), 0)).toBe('讀取失敗')
    expect(tabNum(cov('loading'), 0)).toBe('')
  })
  it('gateTodo：有收到→null；沒收到→「還沒收到資料」＋按鈕；連結被藏→沒有按鈕；讀取失敗→不寫沒有', () => {
    expect(gateTodo(cov('some', 3), '/v2/onboard')).toBeNull()
    expect(gateTodo(cov('none'), '/v2/onboard')).toEqual({ text: '還沒收到資料', label: '去納管／收集', to: '/v2/onboard' })
    expect(gateTodo(cov('none'), null)).toEqual({ text: '還沒收到資料', label: '', to: null })
    expect(gateTodo(cov('error'), '/v2/onboard')?.text).toBe('涵蓋台數讀取失敗')
  })
})

describe('7.2／7.3／7.4 共用流程：沒收到時「要你處理」不寫沒有', () => {
  const pass = defineComponent({ setup(_, { slots }) { return () => h('span', slots.default?.()) } })
  const NuxtLink = defineComponent({ props: ['to'], setup(p, { slots }) { return () => h('a', { class: 'nl', 'data-to': JSON.stringify(p.to) }, slots.default?.()) } })
  const PageStub = defineComponent({ props: ['modelValue', 'tabs'], setup(p, { slots }) { return () => h('main', [slots.title?.(), slots.conclusion?.(), slots.default?.(), slots.tab?.()]) } })
  async function mountFlow(c: CovStatus, visible = true) {
    for (const [k, v] of Object.entries({ ref, computed, watch, onMounted, reactive })) vi.stubGlobal(k, v)
    const route = reactive({ query: { tab: 'tasks' } })
    vi.stubGlobal('useRoute', () => route)
    vi.stubGlobal('useRouter', () => ({ replace: vi.fn() }))
    vi.stubGlobal('useRuntimeConfig', () => ({ public: { apiBase: '' } }))
    vi.stubGlobal('useApi', () => ({ apiFetch: vi.fn(async () => ({ items: [], can_edit: false })) }))
    vi.stubGlobal('useGuardedFetch', () => ({ guardedFetch: vi.fn() }))
    vi.stubGlobal('useToast', () => ({ showToast: vi.fn() }))
    vi.stubGlobal('useAuth', () => ({ isViewer: ref(true) }))
    vi.stubGlobal('useSort', useSort)
    vi.stubGlobal('useTableExport', () => ({ exportTable: vi.fn(), busy: ref(false) }))
    vi.stubGlobal('useV2ExportName', () => (s: string) => s)
    vi.stubGlobal('useNavVisibility', () => ({ canSee: (p: string) => visible && p === '/v2/onboard' }))
    const CovStub = defineComponent({ props: ['kind'], emits: ['state'], setup(_p, { emit }) { onMounted(() => emit('state', c)); return () => h('i') } })
    const Flow = (await import('../components/v2/InventoryFlow.vue')).default
    const root = defineComponent({ render: () => h(Suspense, null, { default: () => h(Flow, { kind: 'account', no: '7.2', title: '帳號盤點' }) }) })
    const w = mount(root, { global: { stubs: { V2Page: PageStub, V2Table: Table, V2Coverage: CovStub, InfoNote: pass, NuxtLink, SortTh: true } } })
    wrappers.push(w)
    await flushPromises(); await flushPromises()
    return w
  }
  it('沒收到 → 「還沒收到資料」＋去納管／收集按鈕，不寫「沒有要你處理的事」', async () => {
    const w = await mountFlow(cov('none'))
    const t = w.find('[data-testid="flow-todo"]')
    expect(t.text()).toContain('還沒收到資料')
    expect(t.text()).not.toContain('沒有要你處理的事')
    expect(t.find('a.nl').attributes('data-to')).toBe('"/v2/onboard"')
  })
  it('沒收到、納管與收集頁都被藏起來 → 只有文字，沒有按鈕', async () => {
    const w = await mountFlow(cov('none'), false)
    const t = w.find('[data-testid="flow-todo"]')
    expect(t.text()).toContain('還沒收到資料')
    expect(t.find('a.nl').exists()).toBe(false)
    expect(t.find('button').exists()).toBe(false)
  })
  it('讀取失敗 → 不寫「沒有要你處理的事」', async () => {
    const w = await mountFlow(cov('error'))
    expect(w.find('[data-testid="flow-todo"]').text()).toContain('涵蓋台數讀取失敗')
    expect(w.find('[data-testid="flow-todo"]').text()).not.toContain('沒有要你處理的事')
  })
  it('有收到 → 照舊「沒有要你處理的事」', async () => {
    const w = await mountFlow(cov('some', 3))
    expect(w.find('[data-testid="flow-todo"]').text()).toContain('沒有要你處理的事')
  })
})

describe('1.3 設備風險：結論行、頁籤數字、要你處理、磁碟快滿（R1）', () => {
  const pass = defineComponent({ setup(_, { slots }) { return () => h('span', slots.default?.()) } })
  const NuxtLink = defineComponent({ props: ['to'], setup(p, { slots }) { return () => h('a', { class: 'nl', 'data-to': JSON.stringify(p.to) }, slots.default?.()) } })
  const PageStub = defineComponent({ props: ['modelValue', 'tabs'], setup(p, { slots }) { return () => h('main', [h('nav', (p.tabs ?? []).map((t: any) => h('b', { class: 'tabk', 'data-k': t.k }, t.label))), slots.title?.(), slots.conclusion?.(), slots.default?.(), slots.tab?.()]) } })
  async function mountRisk(tab: string, spec: CovStatus | null, diskHosts: number | null, visible = true) {
    for (const [k, v] of Object.entries({ ref, reactive, computed, watch, onMounted, nextTick, pickRiskTab, riskTabKeys, candRows, onBeforeUnmount: () => {} })) vi.stubGlobal(k, v)
    vi.stubGlobal('definePageMeta', () => {})
    vi.stubGlobal('useRoute', () => reactive({ query: { tab } }))
    vi.stubGlobal('useRouter', () => ({ replace: vi.fn() }))
    vi.stubGlobal('useAuth', () => ({ isViewer: ref(false), canWrite: ref(true) }))
    vi.stubGlobal('useToast', () => ({ showToast: vi.fn() }))
    vi.stubGlobal('useGuardedFetch', () => ({ guardedFetch: vi.fn() }))
    vi.stubGlobal('useSort', useSort)
    vi.stubGlobal('useV2ExportName', () => (s: string) => s)
    vi.stubGlobal('useTableExport', () => ({ exportTable: vi.fn(), busy: ref(false) }))
    vi.stubGlobal('useLatest', useLatest)
    vi.stubGlobal('useRuntimeConfig', () => ({ public: { apiBase: '' } }))
    vi.stubGlobal('useNavVisibility', () => ({ canSee: (p: string) => visible && p === '/v2/onboard' }))
    const hw = { rows: [], coverage: diskHosts === null ? [] : [{ source: '健康基準', hosts: diskHosts }] }
    const risk = { uptime_enabled: true, settings: { uptime_days: 400 }, data_stale_days: 8, uptime: { count: 0, rows: [], collected: 0, with_uptime: 0, unreadable_count: 0, unreadable: [] },
      hardware: hw, spof: { count: 0, rows: [], undetermined: [], undetermined_count: 0, decidable_count: 0, systems_with_prod: 0 }, contract: { has_data: false, total: 0, counts: {}, rows: [] } }
    vi.stubGlobal('useApi', () => ({ apiFetch: vi.fn(async (u: string) => (u === '/api/risk' ? risk : u === '/api/v2/track/acks' ? { items: {} } : {})) }))
    const kinds: string[] = []
    const CovStub = defineComponent({ props: ['kind'], emits: ['state'], setup(p, { emit }) { kinds.push(p.kind); onMounted(() => { if (spec) emit('state', spec) }); return () => h('i', { class: 'cov', 'data-kind': p.kind }) } })
    const Wrap = defineComponent({ setup() { return () => h(Suspense, null, { default: () => h(Risk) }) } })
    const w = mount(Wrap, { global: { stubs: { V2Page: PageStub, V2Table: Table, V2Coverage: CovStub, InfoNote: pass, NuxtLink, ClientOnly: pass } } })
    wrappers.push(w)
    await flushPromises(); await flushPromises()
    return { w, kinds }
  }
  const concl = (w: VueWrapper) => w.find('[data-testid="risk-concl"]').text()
  const tabs = (w: VueWrapper) => Object.fromEntries(w.findAll('.tabk').map(t => [t.attributes('data-k'), t.text()]))
  it('一台都沒收到：結論行寫「沒收到」、頁籤數字「—」、要你處理寫「還沒收到資料」＋按鈕', async () => {
    const { w } = await mountRisk('hardware', { ...cov('none'), kind: 'spec' }, 0)
    expect(concl(w)).toBe('磁碟快滿 沒收到・硬體故障 沒收到')
    expect(concl(w)).not.toContain('0 台')
    expect(tabs(w)).toMatchObject({ disk: '磁碟快滿 —', hardware: '硬體故障 —', uptime: '逾期未重開機 —' })
    const t = w.find('[data-testid="risk-hw-todo"]')
    expect(t.text()).toContain('還沒收到資料'); expect(t.text()).not.toContain('沒有要你處理的事')
    expect(t.find('a.nl').attributes('data-to')).toBe('"/v2/onboard"')
    expect(w.find('table').text()).toContain('沒收到')
  })
  it('連結目標被藏起來：要你處理只有文字，沒有按鈕', async () => {
    const { w } = await mountRisk('hardware', { ...cov('none'), kind: 'spec' }, 0, false)
    const t = w.find('[data-testid="risk-hw-todo"]')
    expect(t.text()).toContain('還沒收到資料'); expect(t.find('a.nl').exists()).toBe(false)
  })
  it('涵蓋數讀取失敗：結論行、頁籤、要你處理都寫「讀取失敗」，不顯示 0', async () => {
    const { w } = await mountRisk('hardware', { ...cov('error'), kind: 'spec' }, 3)
    expect(concl(w)).toContain('硬體故障 讀取失敗'); expect(concl(w)).not.toContain('硬體故障 0')
    expect(tabs(w).hardware).toBe('硬體故障 讀取失敗')
    expect(w.find('[data-testid="risk-hw-todo"]').text()).toContain('涵蓋台數讀取失敗')
    expect(w.find('[data-testid="risk-hw-todo"]').text()).not.toContain('沒有要你處理的事')
  })
  it('有收到：才寫數字，要你處理照舊「沒有要你處理的事」', async () => {
    const { w } = await mountRisk('hardware', { ...cov('some', 4), kind: 'spec' }, 3)
    expect(concl(w)).toBe('磁碟快滿 0 台・硬體故障 0 台')
    expect(tabs(w).hardware).toBe('硬體故障 0')
    expect(w.find('[data-testid="risk-hw-todo"]').text()).toContain('沒有要你處理的事')
    expect(w.find('table').text()).toContain('已收 4 台，沒有硬體故障')
  })
  it('磁碟快滿：用 /api/risk 的「健康基準」台數；已看 N 台、不並列 storage 涵蓋數', async () => {
    const { w, kinds } = await mountRisk('disk', { ...cov('some', 4), kind: 'spec' }, 5)
    expect(w.find('[data-testid="risk-disk-seen"]').text()).toContain('已看 5 台')
    expect(w.find('table').text()).toContain('已看 5 台，沒有磁碟快滿')
    expect(kinds).not.toContain('storage')
  })
  it('磁碟快滿：健康快照 0 台 → 沒收到（＋連結），卡片不寫 0 台，要你處理寫還沒收到資料', async () => {
    const { w } = await mountRisk('disk', { ...cov('some', 4), kind: 'spec' }, 0)
    expect(w.find('table').text()).toContain('沒收到')
    expect(w.find('[data-testid="risk-disk-seen"]').text()).toContain('沒收到')
    expect(w.find('.cards').text()).not.toContain('0 台')
    expect(w.find('[data-testid="risk-todo"]').text()).toContain('還沒收到資料')
    expect(concl(w)).toContain('磁碟快滿 沒收到'); expect(concl(w)).toContain('硬體故障 0 台')   // 兩個來源各自判斷
  })
  it('磁碟快滿：回應裡沒有健康基準台數 → 讀取失敗，不寫沒收到也不寫沒有', async () => {
    const { w } = await mountRisk('disk', { ...cov('some', 4), kind: 'spec' }, null)
    expect(w.find('table').text()).toContain('涵蓋台數讀取失敗')
    expect(concl(w)).toContain('磁碟快滿 讀取失敗')
  })
  it('逾期未重開機、資料來源頁籤掛 spec 涵蓋數', async () => {
    const a = await mountRisk('uptime', { ...cov('some', 4), kind: 'spec' }, 5)
    expect(a.kinds).toEqual(['spec'])
    expect(a.w.find('table').text()).toContain('已收 4 台，沒有逾期未重開機的主機')
  })
})

