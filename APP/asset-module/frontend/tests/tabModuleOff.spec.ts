// U231①：頁籤依賴的功能模組停用時，留在原地講清楚要啟用哪個模組，不導到功能開關頁。
import { readdirSync } from 'node:fs'
import { resolve } from 'node:path'
import { enableAutoUnmount, flushPromises, mount } from '@vue/test-utils'
import { computed, defineAsyncComponent, defineComponent, h, nextTick, onBeforeUnmount, onMounted, provide, reactive, ref, Suspense, watch } from 'vue'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { tabModuleForRoute } from '../utils/featureRoutes'
import * as ipf from '../utils/ipFilter'
import { useSort, sortRows } from '../composables/useSort'
import { useLatest } from '../composables/useLatest'

// 設定頁的單據／網段／操作紀錄是動態載入元件：換成可辨識的替身
vi.mock('~/components/v2/Documents.vue', () => ({ __esModule: true, __isTeleport: false, __isKeepAlive: false, default: { render: () => h('div', { 'data-stub': 'documents' }) } }))
vi.mock('~/components/v2/Segments.vue', () => ({ __esModule: true, __isTeleport: false, __isKeepAlive: false, default: { render: () => h('div', { 'data-stub': 'segments' }) } }))
vi.mock('~/components/v2/Activity.vue', () => ({ __esModule: true, __isTeleport: false, __isKeepAlive: false, default: { render: () => h('div', { 'data-stub': 'activity' }) } }))

const off = new Set<string>()
const admin = ref(true)
const route = reactive({ path: '/v2/onboard', query: {} as Record<string, any> })
const flags = ref([{ module_key: 'report_system', label: '系統組報告', enabled: 0 }])
const go: any[] = []
const calls: string[] = []
enableAutoUnmount(afterEach)

beforeEach(() => {
  off.clear(); off.add('report_system'); admin.value = true; go.length = 0
  route.path = '/v2/onboard'; route.query = { tab: 'gaps' }
  for (const [k, v] of Object.entries({ computed, ref, provide })) vi.stubGlobal(k, v)
  vi.stubGlobal('useRoute', () => route)
  vi.stubGlobal('useAuth', () => ({ isAdmin: admin }))
  vi.stubGlobal('useFeatureFlags', () => ({ flags, ensureLoaded: async () => {}, isEnabled: (k: string) => !off.has(k) }))
  vi.stubGlobal('defineNuxtRouteMiddleware', (f: any) => f)
  vi.stubGlobal('navigateTo', (x: any) => { go.push(x); return x })
})
afterEach(() => vi.unstubAllGlobals())

const run = async (path: string, query: Record<string, any>) => {
  const mw = (await import('../middleware/features.global')).default as any
  await mw({ path, query })
}
const TABS: Array<[string, Record<string, string>, string]> = [
  ['/v2/onboard', { tab: 'gaps' }, 'report_system'], ['/v2/onboard', { tab: 'scan' }, 'dashboard'],
  ['/v2/audit', { tab: 'golive' }, 'golive'], ['/v2/audit', { tab: 'drift' }, 'golive'],
  ['/v2/datafix', { tab: 'quality' }, 'data_quality'], ['/v2/incident', { tab: 'impact' }, 'blast'],
  ['/v2/settings', { st: 'import' }, 'import'], ['/v2/settings', { st: 'documents' }, 'documents'],
  ['/v2/settings', { st: 'segments' }, 'segments'], ['/v2/settings', { st: 'activity' }, 'activity'],
]

describe('頁籤級停用：不導走', () => {
  it.each(TABS)('%s %o', async (path, query, key) => {
    off.clear(); off.add(key)
    expect(tabModuleForRoute(path, query)).toBe(key)
    await run(path, query)
    expect(go).toEqual([])
  })

  it('整頁停用的照舊導走（直接開整頁、或整頁跟頁籤都停用）', async () => {
    off.clear(); off.add('adopt')
    await run('/v2/onboard', {})
    expect(go.length).toBe(1)
    off.add('report_system')
    await run('/v2/onboard', { tab: 'gaps' })
    expect(go.length).toBe(2)
    off.clear(); off.add('report_system')
    await run('/v2/report', {})
    expect(go.length).toBe(3)
    expect(tabModuleForRoute('/v2/report', {})).toBeNull()
    expect(tabModuleForRoute('/reports/scan-gaps', {})).toBeNull()
  })
})

describe('頁框講清楚要啟用哪個模組', () => {
  const Link = defineComponent({ props: ['to'], setup(p, { slots }) { return () => h('a', { href: p.to as string }, slots.default?.()) } })
  async function open() {
    const Page = (await import('../components/v2/Page.vue')).default
    return mount(Page, { props: { tabs: [{ k: 'gaps', label: '掃描缺口' }], modelValue: 'gaps' },
      slots: { tab: (p: any) => h('div', p.moduleOff ? '' : '內容') }, global: { components: { NuxtLink: Link } } })
  }

  it('管理員：模組名稱＋功能開關連結，內容不畫；頁籤列留著', async () => {
    const w = await open()
    const box = w.find('[data-test="tab-module-off"]')
    expect(box.text()).toContain('這一頁要先啟用「系統組報告」模組')
    expect(box.find('a').attributes('href')).toBe('/v2/settings?st=dev&sub=modules')
    expect(w.text()).not.toContain('內容')
    expect(w.find('button.tab').text()).toBe('掃描缺口')
  })

  it('非管理員：請洽管理員、沒有連結', async () => {
    admin.value = false
    const box = (await open()).find('[data-test="tab-module-off"]')
    expect(box.text()).toContain('請洽管理員')
    expect(box.find('a').exists()).toBe(false)
  })

  it('模組開著：照常顯示', async () => {
    off.clear()
    const w = await open()
    expect(w.find('[data-test="tab-module-off"]').exists()).toBe(false)
    expect(w.text()).toContain('內容')
  })
})

describe('頁面真的不畫停用模組的內容', () => {
  const Stub = (name: string) => defineComponent({ name, setup() { return () => h('div', { 'data-stub': name }) } })
  const Link = defineComponent({ props: ['to'], setup(_, { slots }) { return () => h('a', slots.default?.()) } })

  async function openAudit(tab: string) {
    route.path = '/v2/audit'; route.query = { tab }
    for (const [k, v] of Object.entries({ onMounted, watch })) vi.stubGlobal(k, v)
    vi.stubGlobal('definePageMeta', () => {})
    vi.stubGlobal('useRouter', () => ({ replace: () => {} }))
    vi.stubGlobal('useApi', () => ({ apiFetch: async () => ({ items: [], drifts: [], checks: [], summary: {} }) }))
    const Audit = (await import('../pages/v2/audit.vue')).default
    const Page = (await import('../components/v2/Page.vue')).default
    const w = mount(defineComponent({ setup: () => () => h(Suspense, null, { default: () => h(Audit) }) }),
      { global: { components: { V2Page: Page, NuxtLink: Link, V2GoliveList: Stub('golive'), V2Drift: Stub('drift'), V2ConfigAudit: Stub('config') },
        stubs: { ClientOnly: defineComponent({ setup(_, { slots }) { return () => h('div', slots.default?.()) } }), InfoNote: true, V2Coverage: true } } })
    await flushPromises()
    return w
  }

  it.each(['golive', 'drift'])('8.2 %s：模組停用只顯示要啟用哪個模組', async (tab) => {
    off.clear(); off.add('golive')
    const w = await openAudit(tab)
    expect(w.find('[data-test="tab-module-off"]').exists()).toBe(true)
    expect(w.findAll('[data-stub]').length).toBe(0)
  })

  it('8.2 模組開著：內容照舊', async () => {
    off.clear()
    const w = await openAudit('golive')
    expect(w.find('[data-test="tab-module-off"]').exists()).toBe(false)
    expect(w.find('[data-stub="golive"]').exists()).toBe(true)
  })

})

describe('子路徑頁沒接停用判斷：維持導走', () => {
  it('/v2/incident/<id>?tab=impact：影響範圍查詢停用＝導走（管理員到功能開關、一般帳號到入口）', async () => {
    off.clear(); off.add('blast')
    expect(tabModuleForRoute('/v2/incident/5', { tab: 'impact' })).toBeNull()
    await run('/v2/incident/5', { tab: 'impact' })
    admin.value = false
    await run('/v2/incident/5', { tab: 'impact' })
    expect(go).toEqual([{ path: '/v2/settings', query: { st: 'dev', sub: 'modules', disabled: 'blast' } }, { path: '/', query: { disabled: 'blast' } }])
  })

  it('掃過 pages/v2 全部頁面：只有接了停用判斷的五頁會留在原地', () => {
    const root = resolve(__dirname, '../pages/v2')
    const paths = (readdirSync(root, { recursive: true }) as string[]).map(f => String(f).replace(/\\/g, '/')).filter(f => f.endsWith('.vue'))
      .map(f => `/v2/${f.replace(/\.vue$/, '').replace(/(^|\/)index$/, '').replace(/\[\w+\]/g, '1')}`.replace(/\/$/, ''))
    expect(paths).toContain('/v2/incident/1')
    const stay = new Set<string>()
    for (const p of paths) for (const [, q] of TABS) if (tabModuleForRoute(p, q)) stay.add(p)
    expect([...stay].sort()).toEqual(['/v2/audit', '/v2/datafix', '/v2/incident', '/v2/onboard', '/v2/settings'])
  })
})

// 後端這幾個模組沒有模組檢查，前端是唯一的門：實際掛載整頁（頁框用真的 V2Page），看畫面與發出的請求
const stubC = (name: string) => defineComponent({ setup: () => () => h('div', { 'data-stub': name }) })
const Pass = defineComponent({ setup(_, { slots }) { return () => h('div', slots.default?.()) } })
const Nl = defineComponent({ props: ['to'], setup(p, { slots }) { return () => h('a', { href: typeof p.to === 'string' ? p.to : JSON.stringify(p.to) }, slots.default?.()) } })
const GAPS = { summary: { gap_segments: 3, firewall_first: 1, gap_registered_machines: 0 }, rows: [], environments: [], visible_environments: [] }
const PAGES: Record<string, () => Promise<any>> = {
  '/v2/onboard': () => import('../pages/v2/onboard.vue'), '/v2/datafix': () => import('../pages/v2/datafix.vue'),
  '/v2/incident': () => import('../pages/v2/incident/index.vue'), '/v2/settings': () => import('../pages/v2/settings.vue'),
  '/v2/audit': () => import('../pages/v2/audit.vue'),
}

async function openPage(path: string, query: Record<string, string>) {
  route.path = path; route.query = { ...query }
  const api = async (u: string) => {
    calls.push(u)
    if (u === '/api/reports/scan-gaps') return GAPS
    if (u === '/api/incidents' || u === '/api/blast/systems') return []
    if (u === '/api/blast/resolve') return { status: 'resolved', node_id: 'n1', label: 'x' }
    return { items: [], drifts: [], checks: [], results: [], summary: {}, dependents: [] }
  }
  for (const [k, v] of Object.entries({ ...ipf, ref, reactive, computed, watch, onMounted, onBeforeUnmount, nextTick, provide, defineAsyncComponent, defineComponent, useSort, sortRows, useLatest })) vi.stubGlobal(k, v)
  vi.stubGlobal('definePageMeta', () => {})
  vi.stubGlobal('useRoute', () => route)
  vi.stubGlobal('useRouter', () => ({ replace: () => {} }))
  vi.stubGlobal('useRuntimeConfig', () => ({ public: { apiBase: '' } }))
  vi.stubGlobal('useToast', () => ({ showToast: () => {} }))
  vi.stubGlobal('useAuth', () => ({ isAdmin: admin, isViewer: ref(false), canWrite: ref(true) }))
  vi.stubGlobal('useApi', () => ({ apiFetch: api }))
  vi.stubGlobal('useGuardedFetch', () => ({ guardedFetch: api }))
  vi.stubGlobal('useTableExport', () => ({ exportTable: () => {}, busy: ref(false) }))
  vi.stubGlobal('useV2ExportName', () => () => 'x')
  const Comp = (await PAGES[path]()).default
  const Page = (await import('../components/v2/Page.vue')).default
  const w = mount(defineComponent({ setup: () => () => h(Suspense, null, { default: () => h(Comp) }) }), { global: {
    components: { V2Page: Page, NuxtLink: Nl, V2GoliveList: stubC('golive'), V2Drift: stubC('drift'), V2ConfigAudit: stubC('config'),
      V2ScanResults: stubC('scan'), V2DataQuality: stubC('quality'), V2SanImpact: stubC('san'), V2Imports: stubC('import'), V2Embed: Pass, V2Table: stubC('table') },
    stubs: { ClientOnly: Pass, InfoNote: true, V2Coverage: true, QuietWindowBar: true, V2BizLinks: true, V2OcpTag: true, V2WeeklyCollectTodo: true } } })
  for (let i = 0; i < 4; i++) { await flushPromises(); await new Promise(r => setTimeout(r, 0)) }
  return w
}

// [頁, 查詢參數, 模組, 內容在畫面的記號, 該模組的資料請求]
const PAGE_TABS: Array<[string, Record<string, string>, string, string, RegExp | null]> = [
  ['/v2/onboard', { tab: 'gaps' }, 'report_system', 'a[href="/v2/onboard?tab=gaps&gk=fw"]', /^\/api\/reports\//],
  ['/v2/onboard', { tab: 'scan' }, 'dashboard', '[data-stub="scan"]', null],
  ['/v2/datafix', { tab: 'quality' }, 'data_quality', '[data-stub="quality"]', /data-quality/],
  ['/v2/incident', { tab: 'impact', iq: '10.99.1.18' }, 'blast', 'input[aria-label="影響範圍查詢"]', /^\/api\/blast\//],
  ['/v2/incident', { tab: 'impact', sub: 'san' }, 'blast', '[data-stub="san"]', /^\/api\/blast\//],
  ['/v2/settings', { st: 'import' }, 'import', '[data-stub="import"]', /import/],
  ['/v2/settings', { st: 'documents' }, 'documents', '[data-stub="documents"]', /documents/],
  ['/v2/settings', { st: 'segments' }, 'segments', '[data-stub="segments"]', /segments/],
  ['/v2/settings', { st: 'activity' }, 'activity', '[data-stub="activity"]', /activity/],
  ['/v2/audit', { tab: 'golive' }, 'golive', '[data-stub="golive"]', /^\/api\/(drift|golive)/],
  ['/v2/audit', { tab: 'drift' }, 'golive', '[data-stub="drift"]', /^\/api\/(drift|golive)/],
]

describe('停用頁籤實際掛載', () => {
  beforeEach(() => { calls.length = 0 })

  it.each(PAGE_TABS)('%s %o 停用 %s：不畫內容、不要資料；管理員有連結', async (path, query, key, mark, req) => {
    off.clear(); off.add(key); flags.value = [{ module_key: key, label: `模組${key}`, enabled: 0 }]
    const w = await openPage(path, query)
    const box = w.find('[data-test="tab-module-off"]')
    expect(box.text()).toContain(`這一頁要先啟用「模組${key}」模組`)
    expect(box.find('a').attributes('href')).toBe('/v2/settings?st=dev&sub=modules')
    expect(w.find(mark).exists()).toBe(false)
    if (req) expect(calls.filter(u => req.test(u))).toEqual([])
  })

  it.each(PAGE_TABS)('%s %o 停用 %s：一般帳號請洽管理員、不畫內容、不要資料', async (path, query, key, mark, req) => {
    off.clear(); off.add(key); admin.value = false
    const w = await openPage(path, query)
    const box = w.find('[data-test="tab-module-off"]')
    expect(box.text()).toContain('請洽管理員')
    expect(box.find('a').exists()).toBe(false)
    expect(w.find(mark).exists()).toBe(false)
    if (req) expect(calls.filter(u => req.test(u))).toEqual([])
  })

  it.each(PAGE_TABS)('%s %o 模組 %s 啟用：內容照畫', async (path, query, _key, mark, req) => {
    off.clear()
    const w = await openPage(path, query)
    expect(w.find('[data-test="tab-module-off"]').exists()).toBe(false)
    expect(w.find(mark).exists()).toBe(true)
    if (req && ['/v2/onboard', '/v2/audit'].includes(path) || (path === '/v2/incident' && query.iq)) expect(calls.filter(u => req!.test(u)).length).toBeGreaterThan(0)
  })

  it('8.2 基線偏移停用：「資料來源」也不畫', async () => {
    off.clear(); off.add('golive')
    const w = await openPage('/v2/audit', { tab: 'drift' })
    expect(w.find('[data-testid="audit-source"]').exists()).toBe(false)
    off.clear()
    const on = await openPage('/v2/audit', { tab: 'drift' })
    expect(on.find('[data-testid="audit-source"]').exists()).toBe(true)
  })

  it('8.2 停用的頁籤上不出現偏移／上線數字；切回組態檢核才補抓', async () => {
    off.clear(); off.add('golive')
    const w = await openPage('/v2/audit', { tab: 'golive' })
    expect(w.find('[data-testid="audit-concl"]').text()).not.toMatch(/偏移|上線/)
    expect(w.find('[data-testid="audit-todo"]').exists()).toBe(false)
    route.query = { tab: 'config' }
    await flushPromises()
    expect(calls.filter(u => u === '/api/drift' || u === '/api/golive').sort()).toEqual(['/api/drift', '/api/golive'])
  })
})
