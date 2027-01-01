// W-AGY-FE：6.1 待納管——搜尋提示與三份設備清單／OCP 合在一起的行為。實掛整頁，全假資料（10.99.x）、無網路。
import { enableAutoUnmount, flushPromises, mount } from '@vue/test-utils'
import { computed, defineAsyncComponent, defineComponent, h, onBeforeUnmount, onMounted, reactive, ref, Suspense, watch } from 'vue'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import * as ipf from '../utils/ipFilter'

enableAutoUnmount(afterEach)
const route = reactive({ query: {} as Record<string, any>, hash: '' })
const PENDING = {
  actionable_tabs: ['ssh', 'winrm', 'agent'], pending_tabs: ['ssh', 'winrm', 'agent', 'ocp', 'mainframe', 'storage', 'network'],
  tab_label: { ssh: 'SSH 收集', winrm: 'WinRM 收集', agent: 'Push Agent', ocp: 'OCP 收集', mainframe: '大型主機', storage: '儲存設備', network: '網路設備' },
  results: [
    { ip: '10.99.70.1', hostname: 'web01', tab: 'ssh', route: 'ssh', status: 'needs_credential', environment: '正式', os_group: 'Linux' },
    { ip: '10.99.70.2', hostname: 'web02', tab: 'ssh', route: 'ssh', status: 'needs_credential', environment: '測試', os_group: 'Windows' },
    { ip: '10.99.70.11', hostname: 'aix01', tab: 'mainframe', route: 'ssh', status: 'needs_credential', mainframe_onboardable: true },
    { ip: '10.99.70.12', hostname: 'mf-down', tab: 'mainframe', route: 'ssh', status: 'import_only', mainframe_onboardable: false },
    { ip: '10.99.70.21', hostname: 'sto01', tab: 'storage', route: 'ssh', status: 'not_onboardable', not_onboardable_kind: 'storage', environment: '正式',
      guide: { kind: 'storage', how: 'SAN 收集', page: '/v2/collect?tab=san' } },
    { ip: '10.99.70.22', hostname: 'sto02', tab: 'storage', route: 'ssh', status: 'not_onboardable', not_onboardable_kind: 'storage', environment: '測試',
      guide: { kind: 'storage', how: 'SAN 收集', page: '/v2/collect?tab=san' } },
    { ip: '10.99.70.3', hostname: 'node-w3', tab: 'ocp', route: 'ssh', status: 'not_onboardable', ocp: { cluster: null, why: 'x' } },
  ],
}
let machine: any = { mode: 'none' }; let seg: any = { items: [] }; let calls: string[] = []
const apiFetch = async (url: string) => {
  calls.push(url)
  if (url === '/api/v2/onboard/pending') return JSON.parse(JSON.stringify(PENDING))
  if (url === '/api/v2/machine') return machine
  if (url === '/api/onboard/failures') return { items: [] }
  if (url === '/api/collect/dispatch/coverage/segment') return seg
  if (url === '/api/v2/hosts') return { total: 0 }
  return {}
}
const Table = defineComponent({ props: ['rows', 'cols', 'selected', 'selectable', 'prefix', 'rowKey', 'empty', 'max', 'canSelect'], emits: ['update:selected'], setup(p) {
  return () => h('div', { class: 'tbl' }, (p.rows ?? []).map((r: any) => {
    const next = (p.cols ?? []).find((c: any) => c.k === 'next'); const to = next?.link ? next.link(r) : null
    return h('div', { class: 'row', 'data-ip': r.ip }, [h('span', { class: 'next', 'data-to': to ?? '' }, r.next)])
  }))
} })
const Spy = (cls: string) => defineComponent({ props: ['ips', 'ip'], setup() { return () => h('div', { class: cls }) } })
const Pass = defineComponent({ setup(_, { slots }) { return () => h('div', slots.default?.()) } })
const Page = defineComponent({ props: ['modelValue', 'tabs', 'width'], setup(_, { slots }) { return () => h('div', [slots.title?.(), slots.conclusion?.(), slots.tab?.()]) } })
const Link = defineComponent({ props: ['to'], setup(p, { slots, attrs }) { return () => h('a', { ...attrs, href: typeof p.to === 'string' ? p.to : JSON.stringify(p.to) }, slots.default?.()) } })

beforeEach(() => {
  route.query = {}; route.hash = ''; machine = { mode: 'none' }; seg = { items: [] }; calls = []
  for (const [k, v] of Object.entries({ ...ipf, ref, reactive, computed, onMounted, onBeforeUnmount, watch, defineAsyncComponent })) vi.stubGlobal(k, v)
  vi.stubGlobal('definePageMeta', () => {})
  vi.stubGlobal('useToast', () => ({ showToast: () => {} }))
  vi.stubGlobal('useAuth', () => ({ isAdmin: ref(true), isViewer: ref(false) }))
  vi.stubGlobal('useRoute', () => route)
  vi.stubGlobal('useRouter', () => ({ replace: (x: any) => { route.query = x.query ?? route.query } }))
  vi.stubGlobal('useRuntimeConfig', () => ({ public: { apiBase: '' } }))
  vi.stubGlobal('useTableExport', () => ({ exportTable: () => {}, busy: ref(false) }))
  vi.stubGlobal('useGuardedFetch', () => ({ guardedFetch: async () => ({}) }))
  vi.stubGlobal('useApi', () => ({ apiFetch }))
})
afterEach(() => vi.unstubAllGlobals())
const stubs = { InfoNote: { template: '<i />' }, V2Table: Table, V2OcpTag: Spy('ocp'), NuxtLink: Link, ClientOnly: Pass, V2Page: Page,
  BatchProbeModal: Spy('p'), PrecheckModal: Spy('p'), PreinfoPanel: Spy('p'), OnboardModal: Spy('p'), BatchOnboardModal: Spy('p'), WinOnboardModal: Spy('p'),
  RevokeModal: Spy('p'), WinRevokeModal: Spy('p'), V2BatchAuto: Spy('p'), V2BizLinks: Spy('p') }
async function mountOnboard(query: Record<string, string> = {}) {
  route.query = { tab: 'pending', ...query }
  const O = (await import('../pages/v2/onboard.vue')).default
  const w = mount(defineComponent({ setup: () => () => h(Suspense, null, { default: () => h(O) }) }), { global: { stubs } })
  await flushPromises(); await flushPromises()
  return w
}
const rowIps = (w: any) => w.findAll('.row').map((x: any) => x.attributes('data-ip'))
const wait = async (ms = 520) => { await new Promise(r => setTimeout(r, ms)); await flushPromises() }

describe('W-AGY-FE F1：搜到別份清單的位址', () => {
  it('在「全部」搜儲存設備：不出現「被篩選擋掉」；講在儲存設備清單、按鈕切過去（搜尋字保留）且那列出現', async () => {
    const w = await mountOnboard({ ip: '10.99.70.21' }); await wait()
    expect(w.find('[data-test="pend-blocked"]').exists()).toBe(false)
    expect(w.find('[data-test="pend-other-hit"]').text()).toContain('「儲存設備」清單')
    expect(w.find('[data-test="pend-other-go"]').text()).toContain('儲存設備')
    expect(JSON.parse(w.find('[data-test="pend-other-go"]').attributes('href')!).query).toEqual({ tab: 'pending', route: 'storage', ip: '10.99.70.21' })
    expect(calls.filter(u => u === '/api/v2/machine').length).toBe(0)
    route.query = { tab: 'pending', route: 'storage', ip: '10.99.70.21' }; await flushPromises()
    expect(rowIps(w)).toEqual(['10.99.70.21'])
  })
  it('在 SSH 搜儲存設備也一樣；OCP 仍走 OCP 句型', async () => {
    const w = await mountOnboard({ route: 'ssh', ip: '10.99.70.22' }); await wait()
    expect(w.find('[data-test="pend-other-hit"]').exists()).toBe(true); expect(w.find('[data-test="pend-blocked"]').exists()).toBe(false)
    const o = await mountOnboard({ ip: '10.99.70.3' }); await wait()
    expect(o.find('[data-test="pend-ocp-hit"]').text()).toContain('OpenShift')
  })
  it('在儲存頁籤被環境篩掉：清除篩選後仍在儲存頁籤、那列出現', async () => {
    const w = await mountOnboard({ route: 'storage' })
    await w.findAll('button.chip.env').find((b: any) => b.text().startsWith('測試'))!.trigger('click'); await flushPromises()
    route.query = { tab: 'pending', route: 'storage', ip: '10.99.70.21' }; await flushPromises(); await wait()
    expect(rowIps(w)).toEqual([])
    expect(w.find('[data-test="pend-blocked"]').text()).toContain('符合的有 1 筆')
    await w.find('[data-test="pend-unblock"]').trigger('click'); await flushPromises()
    expect(route.query.route).toBe('storage')
    expect(rowIps(w)).toEqual(['10.99.70.21'])
  })
  it('在 SSH 頁籤被環境篩掉：清除篩選照舊回「全部」', async () => {
    const w = await mountOnboard({ route: 'ssh' })
    await w.findAll('button.chip.env').find((b: any) => b.text().startsWith('測試'))!.trigger('click'); await flushPromises()
    route.query = { tab: 'pending', route: 'ssh', ip: '10.99.70.1' }; await flushPromises(); await wait()
    await w.find('[data-test="pend-unblock"]').trigger('click'); await flushPromises()
    expect(route.query.route).toBeUndefined(); expect(rowIps(w)).toEqual(['10.99.70.1'])
  })
})

describe('W-AGY-FE F2：AIX 下一步', () => {
  it('可佈帳號的 AIX：純文字、沒有連結', async () => {
    const w = await mountOnboard({ route: 'mainframe' })
    expect(w.find('[data-ip="10.99.70.11"] .next').text()).toBe('可納管（AIX）：勾選入口尚未開放')
    expect(w.find('[data-ip="10.99.70.11"] .next').attributes('data-to')).toBe('')
  })
})

describe('W-AGY-FE F3：「可到主機頁直接納管」只在確定可以時才寫', () => {
  const reg = { mode: 'machine', key: 'K-9', name: 'esx-demo', alive: { onboarded: false }, who_is: { ips: ['10.99.9.9'] } }
  it('上次結果是「另有納管方式」（VMware、儲存這類）→ 不寫那句', async () => {
    machine = reg; seg = { items: [{ ip: '10.99.9.9', never: false, status: 'not_onboardable', alive: true, collected_at: '2026-12-16 14:30:05' }] }
    const w = await mountOnboard({ ip: '10.99.9.9' }); await wait()
    const t = w.find('[data-test="pend-miss"]').text()
    expect(t).toContain('另有納管方式'); expect(t).not.toContain('直接納管')
  })
  it('只能匯入（沒回應）、查詢失敗、從未收集 → 都不寫', async () => {
    machine = reg; seg = { items: [{ ip: '10.99.9.9', never: false, status: 'import_only', alive: 0, collected_at: '2026-12-16 14:30:05' }] }
    expect((await (async () => { const w = await mountOnboard({ ip: '10.99.9.9' }); await wait(); return w.find('[data-test="pend-miss"]').text() })())).not.toContain('直接納管')
  })
  it('明確走得了主機頁納管的狀態（待佈身分）→ 才寫', async () => {
    machine = reg; seg = { items: [{ ip: '10.99.9.9', never: false, status: 'needs_credential', alive: true, collected_at: '2026-12-16 14:30:05' }] }
    const w = await mountOnboard({ ip: '10.99.9.9' }); await wait()
    expect(w.find('[data-test="pend-miss"]').text()).toContain('可到主機頁直接納管')
  })
})

describe('W-AGY-FE F4：import_only 中文、OS 篩選自動清', () => {
  it('不通的大型主機「下一步」是中文，不印英文狀態', async () => {
    const w = await mountOnboard({ route: 'mainframe' })
    expect(w.find('[data-ip="10.99.70.12"] .next').text()).toBe('不通，另有收集方式')
  })
  it('選了 OS 後切環境使該 OS 消失 → OS 篩選清空、網址 os 清掉', async () => {
    const w = await mountOnboard({ route: 'ssh', os: 'Windows' })
    expect(rowIps(w)).toEqual(['10.99.70.2'])
    await w.findAll('button.chip.env').find((b: any) => b.text().startsWith('正式'))!.trigger('click'); await flushPromises(); await flushPromises()
    expect(route.query.os).toBeUndefined()
    expect(rowIps(w)).toEqual(['10.99.70.1'])
  })
  it('網址帶 os= 且資料有該群組時載入完不被誤清', async () => {
    const w = await mountOnboard({ route: 'ssh', os: 'Linux' })
    expect(route.query.os).toBe('Linux'); expect(rowIps(w)).toEqual(['10.99.70.1'])
  })
})
