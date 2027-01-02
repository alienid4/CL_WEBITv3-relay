// U231①：頁籤依賴的功能模組停用時，留在原地講清楚要啟用哪個模組，不導到功能開關頁。
import { readdirSync } from 'node:fs'
import { resolve } from 'node:path'
import { enableAutoUnmount, flushPromises, mount } from '@vue/test-utils'
import { computed, defineAsyncComponent, defineComponent, h, nextTick, onBeforeUnmount, onMounted, provide, reactive, ref, Suspense, watch } from 'vue'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { moduleForRoute, tabModuleForRoute } from '../utils/featureRoutes'
import { createMemoryHistory, createRouter } from 'vue-router'
import * as ipf from '../utils/ipFilter'
import { useSort, sortRows } from '../composables/useSort'
import { useLatest } from '../composables/useLatest'

// 設定頁的單據／網段／操作紀錄是動態載入元件：換成可辨識的替身
vi.mock('~/components/v2/Documents.vue', () => ({ __esModule: true, __isTeleport: false, __isKeepAlive: false, default: { render: () => h('div', { 'data-stub': 'documents' }) } }))
vi.mock('~/components/v2/Segments.vue', () => ({ __esModule: true, __isTeleport: false, __isKeepAlive: false, default: { render: () => h('div', { 'data-stub': 'segments' }) } }))
vi.mock('~/components/v2/Activity.vue', () => ({ __esModule: true, __isTeleport: false, __isKeepAlive: false, default: { render: () => h('div', { 'data-stub': 'activity' }) } }))

const off = new Set<string>()
const admin = ref(true)
const route = reactive({ path: '/v2/onboard', query: {} as Record<string, any>, params: { id: '7' } })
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

describe('子路徑只有事件明細的影響評估頁籤留在原地，其餘照舊導走', () => {
  it('/v2/incident/<id>?tab=impact：影響範圍查詢停用＝不導走（管理員、一般帳號）', async () => {
    off.clear(); off.add('blast')
    expect(tabModuleForRoute('/v2/incident/5', { tab: 'impact' })).toBe('blast')
    await run('/v2/incident/5', { tab: 'impact' })
    admin.value = false
    await run('/v2/incident/5/', { tab: 'impact' })
    expect(go).toEqual([])
  })

  it('例外不擴大：更深的子路徑、其他頁籤級頁面的子路徑照舊導走', async () => {
    for (const [path, query, key] of [['/v2/incident/5/print', { tab: 'impact' }, 'blast'], ['/v2/onboard/5', { tab: 'gaps' }, 'report_system'],
      ['/v2/audit/5', { tab: 'golive' }, 'golive'], ['/v2/datafix/5', { tab: 'quality' }, 'data_quality'], ['/v2/settings/5', { st: 'import' }, 'import']] as const) {
      off.clear(); off.add(key); go.length = 0
      expect(tabModuleForRoute(path, query), path).toBeNull()
      await run(path, query)
      expect(go.length, path).toBe(1)
    }
  })

  it('掃過 pages/v2 全部頁面：只有接了停用判斷的頁會留在原地', () => {
    const root = resolve(__dirname, '../pages/v2')
    const paths = (readdirSync(root, { recursive: true }) as string[]).map(f => String(f).replace(/\\/g, '/')).filter(f => f.endsWith('.vue'))
      .map(f => `/v2/${f.replace(/\.vue$/, '').replace(/(^|\/)index$/, '').replace(/\[\w+\]/g, '1')}`.replace(/\/$/, ''))
    expect(paths).toContain('/v2/incident/1')
    const stay = new Set<string>()
    for (const p of paths) for (const [, q] of TABS) if (tabModuleForRoute(p, q)) stay.add(p)
    expect([...stay].sort()).toEqual(['/v2/audit', '/v2/datafix', '/v2/incident', '/v2/incident/1', '/v2/onboard', '/v2/settings'])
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
  '/v2/incident/7': () => import('../pages/v2/incident/[id].vue'),
}
// 事件明細 /api/incidents/7 的假回應（一台有機櫃位置的實體機，影響評估的四種檢視都畫得出東西）
const VIEW = { event: { id: 7, type: '主機', title: 't', status: 'open', started_at: '2026-11-20 09:00:00', category: 'planned', mode: 'drill' },
  expand: { scope_text: '1 台', counts: { machines: 1, physical: 1, vms: 0, systems: 0, no_phone: 0, single_psu: 0, psu_unknown: 0 }, systems: [],
    machines: [{ key: 'h1', name: 'h1', ip: '10.99.1.1', host_key: 'h1', room: 'R1', rack: 'A1', u: '1', host_u: '1', is_vm: false }] },
  tasks: [], teams: [], statuses: [], last_run: null }

async function openPage(path: string, query: Record<string, string>, url = path) {
  route.path = url; route.query = { ...query }
  const api = async (u: string) => {
    calls.push(u)
    if (u === '/api/reports/scan-gaps') return GAPS
    if (u === '/api/incidents/7') return VIEW
    if (u === '/api/v2/incident/7/notify') return { no_phone: [], contacts: [], mail: { subject: 's', body: 'b' } }
    if (u === '/api/racks/datacenter') return { rooms: [] }
    if (u.startsWith('/api/incidents/7/')) return []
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
      V2ScanResults: stubC('scan'), RackElevation: stubC('rack'), SortTh: stubC('th'), V2DataQuality: stubC('quality'), V2SanImpact: stubC('san'), V2Imports: stubC('import'), V2Embed: Pass, V2Table: stubC('table') },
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
  ['/v2/incident/7', { tab: 'impact' }, 'blast', 'a.chip', /blast/],
  ['/v2/incident/7', { tab: 'impact', iv: 'racks' }, 'blast', '[data-stub="rack"]', /blast/],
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

  // 系統設定的管理員專用頁籤，一般帳號看不到（實際顯示的是單據檔案室），另一條驗
  const adminOnly = (q: Record<string, string>) => q.st === 'import' || q.st === 'activity'
  it.each(PAGE_TABS.filter(([, q]) => adminOnly(q)))('%s %o 停用 %s：一般帳號看不到那頁，畫的是單據、不要該模組資料', async (path, query, key, mark, req) => {
    off.clear(); off.add(key); admin.value = false
    const w = await openPage(path, query)
    expect(w.find('[data-test="tab-module-off"]').exists()).toBe(false)
    expect(w.find('[data-stub="documents"]').exists()).toBe(true)
    expect(w.find(mark).exists()).toBe(false)
    expect(calls.filter(u => req!.test(u))).toEqual([])
  })

  it.each(PAGE_TABS.filter(([, q]) => !adminOnly(q)))('%s %o 停用 %s：一般帳號請洽管理員、不畫內容、不要資料', async (path, query, key, mark, req) => {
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

describe('事件明細：影響範圍查詢停用時', () => {
  beforeEach(() => { calls.length = 0; off.clear(); off.add('blast') })

  it.each([['scope', '貼上告警找共同點'], ['check', '每一輪'], ['notify', '通知信草稿'], ['tasks', '匯出（0 筆）'], ['close', '時間軸']])(
    '其他頁籤 %s 照常可用、不導走', async (tab, text) => {
      await run('/v2/incident/7', { tab })
      expect(go).toEqual([])
      const w = await openPage('/v2/incident/7', { tab })
      expect(w.find('[data-test="tab-module-off"]').exists()).toBe(false)
      expect(w.text()).toContain(text)
    })

  it('影響評估：只有事件本身要的請求，沒有多發任何一支', async () => {
    const w = await openPage('/v2/incident/7', { tab: 'impact', iv: 'racks' })
    expect([...calls].sort()).toEqual(['/api/incidents/7', '/api/racks/datacenter'])
    expect(w.text()).not.toContain('範圍內主機所屬業務系統')
  })

  it('在頁內切頁籤：切到影響評估只剩訊息，切回來內容照舊', async () => {
    const w = await openPage('/v2/incident/7', { tab: 'scope' })
    expect(w.text()).toContain('貼上告警找共同點')
    route.query = { tab: 'impact' }; await flushPromises()
    expect(w.find('[data-test="tab-module-off"]').exists()).toBe(true)
    expect(w.find('a.chip').exists()).toBe(false)
    route.query = { tab: 'scope' }; await flushPromises()
    expect(w.find('[data-test="tab-module-off"]').exists()).toBe(false)
    expect(w.text()).toContain('貼上告警找共同點')
  })
})

// 路由器不分大小寫、容許結尾斜線：路由器認得是同一頁的寫法，守門也要認得。用 pages/ 的真實清單建路由器當對照。
const pageFiles = (readdirSync(resolve(__dirname, '../pages'), { recursive: true }) as string[]).map(f => String(f).replace(/\\/g, '/')).filter(f => f.endsWith('.vue'))
const patterns = pageFiles.map(f => `/${f.replace(/\.vue$/, '').replace(/(^|\/)index$/, '')}`.replace(/(.)\/$/, '$1'))
const router = createRouter({ history: createMemoryHistory(), routes: patterns.map(p => ({ path: p.replace(/\[(\w+)\]/g, ':$1'), component: { render: () => null } })) })
const samples = patterns.map(p => p.replace(/\[\w+\]/g, 'ab1'))
const hit = (p: string) => router.resolve(p).matched[0]?.path
const variants = (p: string): string[] => (p === '/' ? [] : [p.toUpperCase(), p.replace(/\/(\w)/g, (_, c) => `/${c.toUpperCase()}`), `${p}/`, `${p.toUpperCase()}/`])
const QUERIES: Array<Record<string, string>> = [{}, ...TABS.map(t => t[1])]

describe('大小寫與結尾斜線變體', () => {
  it('全部頁面：路由器認得的變體，守門判定跟標準網址相同', () => {
    const seen = new Set<string>()
    for (const p of samples) for (const v of variants(p)) {
      expect(hit(v), v).toBe(hit(p))
      for (const q of QUERIES) {
        const key = moduleForRoute(p, q)
        if (key) seen.add(key)
        expect([v, q, moduleForRoute(v, q), tabModuleForRoute(v, q)]).toEqual([v, q, key, tabModuleForRoute(p, q)])
      }
    }
    // 每一個模組開關都有被上面掃到（規則新增了模組卻沒有頁面可驗會在這裡看得出來）
    expect([...seen].sort()).toEqual(['accounts', 'activity', 'adopt', 'assets', 'blast', 'dashboard', 'data_quality', 'documents', 'eos', 'golive',
      'import', 'report_system', 'segments', 'services', 'topology'])
  })

  it('重複斜線、編碼過的固定段：路由器本來就認不得（不是同一頁）', () => {
    for (const u of ['/v2//incident/7', '/v2/incident/7//', '/v2/%69ncident/7', '/v2/incident%2F7']) expect(hit(u), u).toBeUndefined()
  })

  const RULES: Array<[string, Record<string, string>, string]> = [
    ['/v2', {}, 'dashboard'], ['/v2/hosts', {}, 'assets'], ['/v2/asset/ab1', {}, 'assets'], ['/v2/golive/ab1', {}, 'golive'], ['/v2/incident', {}, ''],
    ['/assets', {}, 'assets'], ['/drift', {}, 'golive'], ['/print/labels', {}, 'topology'], ['/v2/incident/7', { tab: 'impact' }, 'blast'],
    ...TABS.map(([p, q, k]) => [p, q as Record<string, string>, k] as [string, Record<string, string>, string]),
  ]
  it.each(RULES)('守門行為：%s %o', async (p, q, key) => {
    for (const isAdm of [true, false]) {
      admin.value = isAdm
      off.clear(); if (key) off.add(key)
      go.length = 0
      await run(p, q)
      const want = [...go]
      for (const v of variants(p)) {
        go.length = 0
        await run(v, q)
        expect(go, v).toEqual(want)
      }
      off.clear(); go.length = 0
      for (const v of variants(p)) await run(v, q)
      expect(go, '啟用時照常進得去').toEqual([])
    }
  })

  it.each(['/v2/Incident/7', '/V2/incident/7', '/V2/INCIDENT/7/'])('事件明細 %s：影響範圍查詢停用時不畫內容', async (url) => {
    off.clear(); off.add('blast'); calls.length = 0
    const w = await openPage('/v2/incident/7', { tab: 'impact' }, url)
    expect(w.find('[data-test="tab-module-off"]').exists()).toBe(true)
    expect(w.find('a.chip').exists()).toBe(false)
  })
})

describe('U238：網址沒帶頁籤參數時，照實際顯示的預設頁籤判斷', () => {
  const Link = defineComponent({ props: ['to'], setup(p, { slots }) { return () => h('a', { href: p.to as string }, slots.default?.()) } })
  const calls: string[] = []

  async function openPage(path: string, query: Record<string, any>) {
    calls.length = 0
    route.path = path; route.query = query
    for (const [k, v] of Object.entries({ onMounted, watch, defineComponent, defineAsyncComponent, onBeforeUnmount, nextTick, reactive })) vi.stubGlobal(k, v)
    vi.stubGlobal('definePageMeta', () => {})
    vi.stubGlobal('useRouter', () => ({ replace: () => {}, push: () => {} }))
    vi.stubGlobal('useRuntimeConfig', () => ({ public: {} }))
    vi.stubGlobal('useApi', () => ({ apiFetch: async (u: string) => { calls.push(u); return {} } }))
    const Settings = (await import('../pages/v2/settings.vue')).default
    const Page = (await import('../components/v2/Page.vue')).default
    const w = mount(defineComponent({ setup: () => () => h(Suspense, null, { default: () => h(Settings) }) }),
      { shallow: false, global: { components: { V2Page: Page, NuxtLink: Link,
        V2Imports: defineComponent({ setup() { calls.push('/api/import/batches'); return () => h('div', { 'data-stub': 'imports' }) } }) },
      stubs: { V2Embed: defineComponent({ setup(_, { slots }) { return () => h('div', slots.default?.()) } }), InfoNote: true, QuietWindowBar: true } } })
    await flushPromises()
    await new Promise(r => setTimeout(r, 0))
    await flushPromises()
    return w
  }
  const msg = (w: any) => w.find('[data-test="tab-module-off"]')

  it.each([
    ['不帶參數', {}], ['參數大小寫不合（落到預設頁籤）', { st: 'Import' }], ['認不得的參數', { st: 'nope' }], ['參數重複', { st: ['notify', 'dev'] }],
  ])('管理員%s：預設是資料匯入，停用就不畫、不發請求、講要啟用哪個', async (_, query) => {
    off.clear(); off.add('import')
    flags.value = [{ module_key: 'import', label: '資料匯入模組', enabled: 0 }]
    const w = await openPage('/v2/settings', query)
    expect(msg(w).text()).toContain('要先啟用「資料匯入模組」模組')
    expect(w.find('[data-stub="imports"]').exists()).toBe(false)
    expect(calls).toEqual([])
  })

  it('管理員、匯入開著：預設頁籤照畫（上一條的對照）', async () => {
    off.clear()
    const w = await openPage('/v2/settings', {})
    expect(msg(w).exists()).toBe(false)
    expect(w.find('[data-stub="imports"]').exists()).toBe(true)
    expect(calls).toContain('/api/import/batches')
  })

  it('非管理員不帶參數：預設是單據檔案室，停用單據就不畫', async () => {
    admin.value = false
    off.clear(); off.add('documents')
    const w = await openPage('/v2/settings', {})
    expect(msg(w).exists()).toBe(true)
    expect(w.find('[data-stub="documents"]').exists()).toBe(false)
  })

  it('非管理員不帶參數、單據開著：照畫；只停匯入不擋他', async () => {
    admin.value = false
    off.clear(); off.add('import')
    const w = await openPage('/v2/settings', {})
    expect(msg(w).exists()).toBe(false)
    expect(w.find('[data-stub="documents"]').exists()).toBe(true)
  })

  it('非管理員帶 st=import（看不到那頁，實際顯示單據）：不拿匯入開關擋單據', async () => {
    admin.value = false
    off.clear(); off.add('import')
    const w = await openPage('/v2/settings', { st: 'import' })
    expect(msg(w).exists()).toBe(false)
    expect(w.find('[data-stub="documents"]').exists()).toBe(true)
  })
})

describe('U238：五個頁籤頁與事件明細的預設頁籤不屬任何模組', () => {
  it.each([
    ['/v2/audit', { tab: 'config' }], ['/v2/datafix', { tab: 'units' }], ['/v2/incident', { tab: 'open' }],
    ['/v2/onboard', { tab: 'pending' }], ['/v2/incident/7', { tab: 'scope' }],
  ])('%s 預設 %o', (path, query) => { expect(tabModuleForRoute(path, query)).toBeNull() })
})

describe('U238：事件明細頁首與範圍的捷徑，影響評估停用時不可點', () => {
  beforeEach(() => {
    calls.length = 0; off.clear()
    VIEW.expand.counts.no_phone = 2; (VIEW.expand.machines[0] as any).check = 'no_response'
  })
  afterEach(() => { VIEW.expand.counts.no_phone = 0; delete (VIEW.expand.machines[0] as any).check })

  const todo = (w: any) => w.find('[data-testid="ev-todo"]')
  const scopeDd = (w: any) => w.findAll('dd').find((d: any) => d.text().includes('（實體'))!

  it.each(['scope', 'notify'])('停用、在 %s 頁籤：數字照講但是純文字，沒有多的請求', async (tab) => {
    off.add('blast')
    const w = await openPage('/v2/incident/7', { tab })
    expect(todo(w).text()).toContain('1 台不通')
    expect(todo(w).text()).toContain('2 套沒有值班電話')
    expect(todo(w).findAll('a').map(a => a.text())).toEqual(['還沒測連線'])
    expect(calls.filter(u => /blast/.test(u))).toEqual([])
    if (tab === 'scope') {
      expect(scopeDd(w).text()).toContain('1 台')
      expect(scopeDd(w).find('button').exists()).toBe(false)
    }
  })

  it('停用前後請求相同', async () => {
    await openPage('/v2/incident/7', { tab: 'scope' })
    const on = [...calls].sort(); calls.length = 0
    off.add('blast')
    await openPage('/v2/incident/7', { tab: 'scope' })
    expect([...calls].sort()).toEqual(on)
  })

  it('啟用：兩顆按鈕與台數照舊可點', async () => {
    const w = await openPage('/v2/incident/7', { tab: 'scope' })
    expect(todo(w).findAll('a').map(a => a.text())).toEqual(['1 台不通', '還沒測連線', '2 套沒有值班電話'])
    expect(scopeDd(w).find('button').text()).toBe('1 台')
  })

  it('停別的模組不影響', async () => {
    off.add('import')
    const w = await openPage('/v2/incident/7', { tab: 'scope' })
    expect(todo(w).findAll('a').length).toBe(3)
  })
})
