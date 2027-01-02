// W-B122-FE：6.1 納管作業（2.122.0 前端線）——(1) 納管失敗清單查不到要講 (2) 每週收集等首屏 (3) 另有收集方式分隔
// (4) V2Table 全選框 (5) OS 實測註＋切清單清篩選 (7) VMware 專屬原因。實掛整頁，全假資料（10.99.x）、無網路。
import { enableAutoUnmount, flushPromises, mount } from '@vue/test-utils'
import { computed, defineAsyncComponent, defineComponent, h, onBeforeUnmount, onMounted, reactive, ref, Suspense, watch } from 'vue'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import * as ipf from '../utils/ipFilter'
import { sortRows, useSort } from '../composables/useSort'
import { lookupPendingMiss } from '../utils/hostOnboard'
import V2Table from '../components/v2/Table.vue'

enableAutoUnmount(afterEach)
const route = reactive({ query: {} as Record<string, any>, hash: '' })
const PENDING = {
  actionable_tabs: ['ssh', 'winrm', 'agent'], pending_tabs: ['ssh', 'winrm', 'agent', 'ocp', 'storage'],
  tab_label: { ssh: 'SSH 收集', winrm: 'WinRM 收集', agent: 'Push Agent', ocp: 'OCP 收集', storage: '儲存設備' },
  results: [
    { ip: '10.99.70.1', hostname: 'web01', tab: 'ssh', route: 'ssh', status: 'needs_credential', environment: '正式', os_text: 'RHEL 8', os_source: '實測', os_group: 'Linux' },
    { ip: '10.99.70.4', hostname: 'win04', tab: 'winrm', route: 'winrm', status: 'win_pending', environment: '測試', os_text: 'Windows 2019', os_source: 'DYN', os_group: 'Windows' },
    { ip: '10.99.70.9', hostname: 'ocp09', tab: 'ocp', route: 'ssh', status: 'needs_credential', environment: '測試', ocp: { cluster: null, why: 'x' } },
  ],
}
let calls: string[] = []
let machine: any = { mode: 'none' }
let failures: any = { items: [] }
let boom: string[] = []
const apiFetch = async (url: string) => {
  calls.push(url)
  if (boom.includes(url)) throw new Error('逾時')
  if (url === '/api/v2/onboard/pending') return JSON.parse(JSON.stringify(PENDING))
  if (url === '/api/v2/machine') return machine
  if (url === '/api/onboard/failures') return failures
  if (url === '/api/collect/dispatch/coverage/segment') return { items: [] }
  if (url === '/api/v2/hosts') return { total: 0 }
  return {}
}
const Table = defineComponent({ props: ['rows', 'cols', 'selected', 'selectable', 'prefix', 'rowKey', 'empty', 'max', 'canSelect'], emits: ['update:selected'], setup(p) {
  return () => h('div', { class: 'tbl' }, (p.rows ?? []).map((r: any) => h('div', { class: 'row', 'data-ip': r.ip }, r.ip)))
} })
const Spy = (cls: string) => defineComponent({ props: ['ips', 'ip', 'cluster', 'to', 'ready'], setup(p) { return () => h('div', { class: cls, 'data-ready': String(p.ready) }) } })
const Pass = defineComponent({ setup(_, { slots }) { return () => h('div', slots.default?.()) } })
const Page = defineComponent({ props: ['modelValue', 'tabs', 'width'], setup(_, { slots }) { return () => h('div', [slots.title?.(), slots.conclusion?.(), slots.tab?.()]) } })
const Link = defineComponent({ props: ['to'], setup(p, { slots, attrs }) { return () => h('a', { ...attrs, href: typeof p.to === 'string' ? p.to : JSON.stringify(p.to) }, slots.default?.()) } })

beforeEach(() => {
  route.query = {}; route.hash = ''; calls = []; machine = { mode: 'none' }; failures = { items: [] }; boom = []
  for (const [k, v] of Object.entries({ ...ipf, ref, reactive, computed, onMounted, onBeforeUnmount, watch, defineAsyncComponent, useSort, sortRows })) vi.stubGlobal(k, v)
  vi.stubGlobal('definePageMeta', () => {})
  vi.stubGlobal('useToast', () => ({ showToast: () => {} }))
  vi.stubGlobal('useAuth', () => ({ isAdmin: ref(true), isViewer: ref(false) }))
  vi.stubGlobal('useNavVisibility', () => ({ canSee: () => true }))
  vi.stubGlobal('useRoute', () => route)
  vi.stubGlobal('useRouter', () => ({ replace: (x: any) => { route.query = x.query ?? route.query } }))
  vi.stubGlobal('useRuntimeConfig', () => ({ public: { apiBase: '' } }))
  vi.stubGlobal('useTableExport', () => ({ exportTable: () => {}, busy: ref(false) }))
  vi.stubGlobal('useGuardedFetch', () => ({ guardedFetch: async () => ({}) }))
  vi.stubGlobal('useV2ExportName', () => ref('x'))
  vi.stubGlobal('useApi', () => ({ apiFetch }))
})
afterEach(() => vi.unstubAllGlobals())

const stubs = { InfoNote: { template: '<i />' }, V2Table: Table, NuxtLink: Link, ClientOnly: Pass, V2Page: Page, V2OcpTag: Spy('ocp'),
  V2WeeklyCollectTodo: Spy('weekly'),
  BatchProbeModal: Spy('probe-modal'), PrecheckModal: Spy('precheck-modal'), PreinfoPanel: Spy('preinfo'),
  OnboardModal: Spy('om'), BatchOnboardModal: Spy('bom'), WinOnboardModal: Spy('wom'), RevokeModal: Spy('rm'), WinRevokeModal: Spy('wrm'),
  V2BatchAuto: Spy('ba'), V2BizLinks: Spy('biz') }

async function mountOnboard(query: Record<string, string> = {}) {
  route.query = { tab: 'pending', ...query }
  const O = (await import('../pages/v2/onboard.vue')).default
  const w = mount(defineComponent({ setup: () => () => h(Suspense, null, { default: () => h(O) }) }), { global: { stubs } })
  await flushPromises(); await flushPromises()
  return w
}
const wait = async (ms = 520) => { await new Promise(r => setTimeout(r, ms)); await flushPromises() }
const missText = (w: any) => w.find('[data-test="pend-miss"]').text()
const reg = { mode: 'machine', key: 'K-77', name: 'app77', alive: { onboarded: false }, who_is: { ips: ['10.99.77.7'] } }

describe('(1) 納管失敗清單查不到：registered／candidates 提前回傳也要講', () => {
  it('單元：registered 帶 failErr；candidates 帶 failErr；清單查得到就沒有 failErr', async () => {
    const api = (m: any, failBoom: boolean) => vi.fn(async (u: string) => { if (u === '/api/onboard/failures' && failBoom) throw new Error('逾時'); return u === '/api/v2/machine' ? m : u === '/api/onboard/failures' ? { items: [] } : { items: [] } })
    expect(await lookupPendingMiss(api(reg, true), 'x')).toMatchObject({ state: 'registered', failErr: '逾時' })
    expect(await lookupPendingMiss(api({ mode: 'candidates', total: 2, candidates: [{ hostname: 'a' }, { hostname: 'b' }] }, true), 'a')).toMatchObject({ state: 'candidates', failErr: '逾時' })
    expect((await lookupPendingMiss(api(reg, false), 'x')).failErr).toBeUndefined()
  })
  it('畫面：納管失敗清單查不到時，registered 那句後面一併寫「納管失敗清單查不到」＋重新查詢；查得到就沒有', async () => {
    machine = reg; boom = ['/api/onboard/failures']
    const w = await mountOnboard({ ip: '10.99.77.7' }); await wait()
    expect(missText(w)).toContain('資產庫有這台')
    expect(w.find('[data-test="pend-miss-fail-err"]').text()).toContain('納管失敗清單查不到（逾時）')
    expect(w.find('[data-test="pend-miss-fail-retry"]').exists()).toBe(true)
    w.unmount(); boom = []
    const w2 = await mountOnboard({ ip: '10.99.77.7' }); await wait()
    expect(w2.find('[data-test="pend-miss-fail-err"]').exists()).toBe(false)
  })
})

describe('(7) VMware 設備：專屬原因，不寫「可到主機頁直接納管」', () => {
  it('單元：machine.vmware=true → state vmware（優先於 registered）', async () => {
    const api = vi.fn(async (u: string) => (u === '/api/v2/machine' ? { ...reg, vmware: true } : { items: [] }))
    expect(await lookupPendingMiss(api, 'x')).toMatchObject({ state: 'vmware', key: 'K-77' })
  })
  it('畫面：寫「VMware 設備不納管，不列在這份清單（資料由 vCenter 匯入）」，沒有「可到主機頁直接納管」', async () => {
    machine = { ...reg, vmware: true }
    const w = await mountOnboard({ ip: '10.99.77.7' }); await wait()
    expect(w.find('[data-test="pend-miss-vmware"]').text()).toContain('VMware 設備不納管，不列在這份清單（資料由 vCenter 匯入）')
    expect(missText(w)).not.toContain('可到主機頁直接納管')
    expect(missText(w)).not.toContain('資產庫有這台')
  })
})

describe('(2) 每週收集一行：等首屏目前頁籤載完才給 ready', () => {
  it('待納管還沒回來＝ready false；回來後＝true', async () => {
    let release!: (v: any) => void
    const slow = new Promise(r => { release = r })
    vi.stubGlobal('useApi', () => ({ apiFetch: (u: string, o?: any) => (u === '/api/v2/onboard/pending' ? slow : apiFetch(u)) }))
    route.query = { tab: 'pending' }
    const O = (await import('../pages/v2/onboard.vue')).default
    const w = mount(defineComponent({ setup: () => () => h(Suspense, null, { default: () => h(O) }) }), { global: { stubs } })
    await flushPromises(); await flushPromises()
    expect(w.find('.weekly').attributes('data-ready')).toBe('false')
    release(JSON.parse(JSON.stringify(PENDING)))
    await flushPromises(); await flushPromises()
    expect(w.find('.weekly').attributes('data-ready')).toBe('true')
  })
})

describe('(3) 前三條可處理路線與後面另有收集方式的清單之間要有分隔', () => {
  it('「另有收集方式」標籤只出現一次，在 Push Agent 之後、OCP 之前', async () => {
    const w = await mountOnboard()
    const sep = w.findAll('[data-test="pend-sep"]')
    expect(sep.length).toBe(1)
    expect(sep[0].text()).toContain('另有收集方式')
    const html = w.html()
    expect(html.indexOf('data-test="pend-tab-agent"')).toBeLessThan(html.indexOf('data-test="pend-sep"'))
    expect(html.indexOf('data-test="pend-sep"')).toBeLessThan(html.indexOf('data-test="pend-tab-ocp"'))
    // W-B122-FE-R1：分隔標籤用自己的 class，不可跟頁面上當空白間隔用的 .sep（寬 12px）共用——共用會被鎖成 12px 寬、字折成直的
    expect(sep[0].classes()).toContain('route-sep')
    expect(sep[0].classes()).not.toContain('sep')
  })
})

describe('(5) OS「實測」短註；切到別份清單前清掉環境等篩選', () => {
  it('列裡有「實測」就有註；篩到只剩非實測列就沒有', async () => {
    const w = await mountOnboard()
    expect(w.find('[data-test="pend-measured-note"]').exists()).toBe(true)
    await w.find('[data-test="pend-os-Windows"]').trigger('click'); await flushPromises()
    expect(w.find('[data-test="pend-measured-note"]').exists()).toBe(false)
  })
  it('環境選「正式」、搜到 OCP 節點（測試）→ 按「OCP 收集」切過去後環境篩選已清，真的看得到那筆', async () => {
    const w = await mountOnboard()
    await w.findAll('button.chip.env').find((b: any) => b.text().startsWith('正式'))!.trigger('click'); await flushPromises()
    route.query = { tab: 'pending', ip: '10.99.70.9' }; await flushPromises(); await wait()
    expect(w.findAll('.row').length).toBe(0)
    await w.find('[data-test="pend-other-go"]').trigger('click')
    route.query = JSON.parse(w.find('[data-test="pend-other-go"]').attributes('href') || '{}').query ?? route.query   // X23：篩選寫在網址，清掉靠連結本身帶空值
    await flushPromises()
    expect(w.findAll('.row').map((x: any) => x.attributes('data-ip'))).toEqual(['10.99.70.9'])
  })
})

describe('(4) V2Table 表頭全選框：沒有任何可勾列時不可顯示已勾', () => {
  const rows = [{ key: 'a', name: 'a' }, { key: 'b', name: 'b' }]
  const tstubs = { SortTh: { template: '<th><slot /></th>' }, InfoNote: { template: '<i />' }, NuxtLink: { template: '<a><slot /></a>' } }
  const mnt = (canSelect: (r: any) => boolean, selected: Record<string, boolean> = {}) =>
    mount(V2Table, { props: { rows, cols: [{ k: 'name', label: '名稱' }], selectable: true, rowKey: 'key', canSelect, selected }, global: { stubs: tstubs } })
  const head = (w: any) => (w.find('th.cb input').element as HTMLInputElement).checked
  it('全部列都不可勾 → 未勾；有可勾列且全勾 → 已勾；有可勾列但沒全勾 → 未勾', () => {
    expect(head(mnt(() => false))).toBe(false)
    expect(head(mnt(() => true, { a: true, b: true }))).toBe(true)
    expect(head(mnt(r => r.key === 'a', { a: true }))).toBe(true)
    expect(head(mnt(() => true, { a: true }))).toBe(false)
  })
})
