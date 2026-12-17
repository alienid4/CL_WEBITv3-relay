// W-U110：6.1 待納管搜不到時，提示要講實情（不可再寫「確實沒有待納管的位址」）。
// 實掛整頁，全假資料（10.99.x、虛構主機名）、無網路。
import { enableAutoUnmount, flushPromises, mount } from '@vue/test-utils'
import { computed, defineAsyncComponent, defineComponent, h, onBeforeUnmount, onMounted, reactive, ref, Suspense, watch } from 'vue'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import * as ipf from '../utils/ipFilter'
import { lookupPendingMiss } from '../utils/hostOnboard'

enableAutoUnmount(afterEach)
const route = reactive({ query: {} as Record<string, any>, hash: '' })
const PENDING = {
  actionable_tabs: ['ssh', 'winrm', 'agent'], pending_tabs: ['ssh', 'winrm', 'agent', 'ocp'],
  tab_label: { ssh: 'SSH 收集', winrm: 'WinRM 收集', agent: 'Push Agent', ocp: 'OCP 收集' },
  results: [
    { ip: '10.99.70.1', hostname: 'web01', tab: 'ssh', route: 'ssh', status: 'needs_credential', environment: '正式' },
    { ip: '10.99.70.4', hostname: 'win04', tab: 'winrm', route: 'winrm', status: 'win_pending', environment: '測試' },
  ],
}
let calls: string[] = []
let machine: any = { mode: 'none' }
let failures: any = { items: [] }
let hosts: any = { total: 0 }
let boom: string[] = []
let seg: any = { items: [] }
let segQueries: string[] = []
let mark = 0   // 頁面自己載入時打的請求不算：只看掛好之後多出來的
const apiFetch = async (url: string, opts?: any) => {
  calls.push(url)
  if (boom.includes(url)) throw new Error('逾時')
  if (url === '/api/v2/onboard/pending') return JSON.parse(JSON.stringify(PENDING))
  if (url === '/api/v2/machine') return machine
  if (url === '/api/onboard/failures') return failures
  if (url === '/api/collect/dispatch/coverage/segment') { segQueries.push(opts?.query?.cidr); return seg }
  if (url === '/api/v2/hosts') { if (opts?.query?.q) expect(opts.query).toMatchObject({ page: 1, size: 1 }); return hosts }
  return {}
}

const Table = defineComponent({ props: ['rows', 'cols', 'selected', 'selectable', 'prefix', 'rowKey', 'empty', 'max', 'canSelect'], emits: ['update:selected'], setup(p) {
  return () => h('div', { class: 'tbl' }, (p.rows ?? []).map((r: any) => h('div', { class: 'row', 'data-ip': r.ip }, r.ip)))
} })
const Spy = (cls: string) => defineComponent({ props: ['ips', 'ip'], setup() { return () => h('div', { class: cls }) } })
const Pass = defineComponent({ setup(_, { slots }) { return () => h('div', slots.default?.()) } })
const Page = defineComponent({ props: ['modelValue', 'tabs', 'width'], setup(_, { slots }) { return () => h('div', [slots.title?.(), slots.conclusion?.(), slots.tab?.()]) } })
const Link = defineComponent({ props: ['to'], setup(p, { slots, attrs }) { return () => h('a', { ...attrs, href: typeof p.to === 'string' ? p.to : JSON.stringify(p.to) }, slots.default?.()) } })

beforeEach(() => {
  route.query = {}; route.hash = ''; calls = []; mark = 0; seg = { items: [] }; segQueries = []; machine = { mode: 'none' }; failures = { items: [] }; hosts = { total: 0 }; boom = []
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

const stubs = { InfoNote: { template: '<i />' }, V2Table: Table, NuxtLink: Link, ClientOnly: Pass, V2Page: Page, V2OcpTag: Spy('ocp'),
  BatchProbeModal: Spy('probe-modal'), PrecheckModal: Spy('precheck-modal'), PreinfoPanel: Spy('preinfo'),
  OnboardModal: Spy('om'), BatchOnboardModal: Spy('bom'), WinOnboardModal: Spy('wom'), RevokeModal: Spy('rm'), WinRevokeModal: Spy('wrm'),
  V2BatchAuto: Spy('ba'), V2BizLinks: Spy('biz') }

async function mountOnboard(query: Record<string, string> = {}) {
  route.query = { tab: 'pending', ...query }
  const O = (await import('../pages/v2/onboard.vue')).default
  const w = mount(defineComponent({ setup: () => () => h(Suspense, null, { default: () => h(O) }) }), { global: { stubs } })
  await flushPromises(); await flushPromises(); mark = calls.length
  return w
}
const wait = async (ms = 520) => { await new Promise(r => setTimeout(r, ms)); await flushPromises() }
const missText = (w: any) => w.find('[data-test="pend-miss"]').text()
const lookups = () => calls.slice(mark)

describe('W-U110 被篩選擋掉（A）', () => {
  it('在別的收集方式頁籤搜到：講它在哪一份清單＋切過去的連結、不打任何查詢（W-AGY-FE 起不再算「被篩選擋掉」）', async () => {
    const w = await mountOnboard({ route: 'ssh', ip: '10.99.70.4' })
    await wait()
    expect(w.findAll('.row').length).toBe(0)
    expect(w.find('[data-test="pend-blocked"]').exists()).toBe(false)
    expect(w.find('[data-test="pend-other-hit"]').text()).toContain('「WinRM 收集」清單')
    expect(w.find('[data-test="pend-miss"]').exists()).toBe(false)
    expect(lookups()).toEqual([])
    route.query = { tab: 'pending', route: 'winrm', ip: '10.99.70.4' }; await flushPromises()
    expect(w.findAll('.row').map((x: any) => x.attributes('data-ip'))).toEqual(['10.99.70.4'])
  })
  it('環境篩選擋掉：清除後環境回到全部、搜尋字保留', async () => {
    const w = await mountOnboard()
    await w.findAll('button.chip.env').find((b: any) => b.text().startsWith('正式'))!.trigger('click'); await flushPromises()
    route.query = { tab: 'pending', ip: '10.99.70.4' }; await flushPromises(); await wait()
    expect(w.findAll('.row').length).toBe(0)
    expect(w.find('[data-test="pend-blocked"]').exists()).toBe(true)
    expect(lookups()).toEqual([])
    await w.find('[data-test="pend-unblock"]').trigger('click'); await flushPromises()
    expect(w.findAll('.row').map((x: any) => x.attributes('data-ip'))).toEqual(['10.99.70.4'])
  })
})

describe('W-U110 清單裡真的沒有（B）', () => {
  const reg = (ips: string[] = ['10.99.77.7']) => ({ mode: 'machine', key: 'K-77', name: 'app77', alive: { onboarded: false }, who_is: { ips } })
  const NEVER_SAY = ['沒有掃到', '結果裡沒有它', '確實沒有', '收集的結果裡沒有']
  it.each([
    ['not_onboardable', true, '另有納管方式'],
    ['import_only', true, '只能匯入'],
    ['import_only', 1, '只能匯入'],
    ['import_only', 0, '沒回應（只能匯入）'],
    ['import_only', false, '沒回應（只能匯入）'],
    ['import_only', null, '沒回應（只能匯入）'],
    [null, false, '沒回應'],
  ])('registered：上次收集結果 %s → 講「%s」＋時間，查 /32，只多 1 個請求', async (status, alive, label) => {
    machine = reg(); seg = { items: [{ ip: '10.99.77.7', never: false, status, alive, collected_at: '2026-12-16 14:30:05' }] }
    const w = await mountOnboard({ ip: '10.99.77.7' }); await wait()
    const t = missText(w)
    expect(t).toContain('資產庫有這台'); expect(t).toContain('app77'); expect(t).toContain('未納管')
    expect(t).toContain('上次收集（12-16 14:30）'); expect(t).toContain(`結果是「${label}」`); expect(t).toContain('不屬於待納管')
    for (const s of NEVER_SAY) expect(t).not.toContain(s)
    expect(w.find('[data-test="pend-miss"] a').attributes('href')).toBe('/v2/machine/K-77')
    expect(segQueries).toEqual(['10.99.77.7/32'])
    expect(lookups()).toEqual(['/api/v2/machine', '/api/onboard/failures', '/api/collect/dispatch/coverage/segment'])
  })
  it('registered：從未收集 → 還沒有任何一輪收集探過它', async () => {
    machine = reg(); seg = { items: [{ ip: '10.99.77.7', never: true }] }
    const w = await mountOnboard({ ip: '10.99.77.7' }); await wait()
    expect(missText(w)).toContain('還沒有任何一輪收集探過它'); expect(missText(w)).not.toContain('上次收集')
  })
  it('registered：結果查詢失敗 → 不吞、不下結論', async () => {
    machine = reg(); boom = ['/api/collect/dispatch/coverage/segment']
    const w = await mountOnboard({ ip: '10.99.77.7' }); await wait()
    expect(missText(w)).toContain('不在待納管清單（上次收集結果查詢失敗：逾時）')
    for (const s of NEVER_SAY) expect(missText(w)).not.toContain(s)
  })
  it('registered：多個登記位址 → 用搜尋字對到的那個；對不出來列第一個並寫明位址', async () => {
    machine = reg(['10.99.77.1', '10.99.77.2'])
    seg = { items: [{ ip: '10.99.77.2', never: false, status: 'import_only', alive: true, collected_at: '2026-12-16 09:05:00' }] }
    const w = await mountOnboard({ ip: '10.99.77.2' }); await wait()
    expect(segQueries).toEqual(['10.99.77.2/32']); expect(missText(w)).toContain('結果是「只能匯入」')
    w.unmount(); segQueries = []; seg = { items: [{ ip: '10.99.77.1', never: false, status: 'failed', alive: true, collected_at: '2026-12-16 09:05:00' }] }
    const w2 = await mountOnboard({ ip: 'app77' }); await wait()
    expect(segQueries).toEqual(['10.99.77.1/32']); expect(missText(w2)).toContain('（12-16 09:05，位址 10.99.77.1）結果是「收集失敗」')
  })
  it('片段搜尋、主機清單有 N 筆 → 連到 2.1 帶搜尋字', async () => {
    hosts = { total: 3 }
    const w = await mountOnboard({ ip: '70.9' }); await wait()
    expect(missText(w)).toContain('主機查詢有 3 筆符合'); expect(missText(w)).toContain('這份清單只列收集後判定可納管（SSH／WinRM／Push Agent）、還沒納管的位址。')
    for (const s of ['沒有掃到', '確實沒有']) expect(missText(w)).not.toContain(s)
    expect(w.find('[data-test="pend-miss"] a').attributes('href')).toBe('/v2/hosts?q=70.9')
    expect(lookups()).toEqual(['/api/v2/machine', '/api/onboard/failures', '/api/v2/hosts'])
  })
  it('片段搜尋、主機清單 0 筆 → 只講查證過的：資產庫沒登記、待納管清單也沒有', async () => {
    const w = await mountOnboard({ ip: '70.9' }); await wait()
    expect(missText(w)).toBe('資產庫沒有登記符合「70.9」的主機；待納管清單也沒有。')
  })
  it('多台候選 → 維持候選句型，不下結論，仍有「到主機查詢看」', async () => {
    machine = { mode: 'candidates', total: 2, candidates: [{ hostname: 'dupa' }, { hostname: 'dupb' }] }
    const w = await mountOnboard({ ip: 'dup' }); await wait()
    expect(missText(w)).toContain('對到 2 筆登記'); expect(missText(w)).toContain('到主機查詢看'); expect(missText(w)).not.toContain('確實沒有')
    expect(lookups()).toEqual(['/api/v2/machine', '/api/onboard/failures'])
  })
  it('已納管／過期／失敗照舊', async () => {
    machine = { mode: 'machine', key: 'K1', name: 'h1', alive: { onboarded: true } }
    expect(missText(await mountOnboard({ ip: '10.99.1.1' }).then(async w => { await wait(); return w }))).toContain('已納管，不在待納管')
  })
  it('過期照舊', async () => {
    machine = { mode: 'machine', key: 'K2', name: 'h2', alive: { onboarded: false, collect: { status: 'stale' } } }
    const w = await mountOnboard({ ip: '10.99.1.2' }); await wait()
    expect(missText(w)).toContain('已納管但收集過期')
  })
  it('納管失敗照舊', async () => {
    failures = { items: [{ ip: '10.99.1.3', hostname: 'h3', reason: '密碼被拒', resolved: false }] }
    const w = await mountOnboard({ ip: '10.99.1.3' }); await wait()
    expect(missText(w)).toContain('在納管失敗分頁（密碼被拒）')
  })
  it('查詢失敗照舊：狀態查詢失敗＋重新查詢', async () => {
    boom = ['/api/onboard/failures']
    const w = await mountOnboard({ ip: '10.99.1.4' }); await wait()
    expect(w.find('[data-test="pend-miss-err"]').text()).toContain('狀態查詢失敗')
    expect(w.find('[data-test="pend-miss-retry"]').exists()).toBe(true)
  })
  it('輸入停頓後才查：快速改搜尋字只查最後一次（舊結果不蓋新的）', async () => {
    const w = await mountOnboard({ ip: '10.99.5.1' })
    route.query = { tab: 'pending', ip: '10.99.5.2' }; await flushPromises(); await wait()
    expect(lookups().filter(u => u === '/api/v2/machine').length).toBe(1)
    expect(missText(w)).toContain('10.99.5.2')
  })
})

describe('W-U110 lookupPendingMiss 單元', () => {
  const mk = (m: any, f: any, hs: any = { total: 0 }) => vi.fn(async (u: string) => (u === '/api/v2/machine' ? m : u === '/api/onboard/failures' ? f : hs))
  it('各狀態都不帶「確實沒有」；registered／hostCount／absent 的狀態值', async () => {
    expect(await lookupPendingMiss(mk({ mode: 'machine', key: 'K', name: 'n', alive: { onboarded: false } }, { items: [] }), 'x')).toMatchObject({ state: 'registered', key: 'K', name: 'n' })
    expect(await lookupPendingMiss(mk({ mode: 'none' }, { items: [] }, { total: 4 }), 'x')).toMatchObject({ state: 'hostCount', n: 4 })
    expect(await lookupPendingMiss(mk({ mode: 'none' }, { items: [] }, { total: 0 }), 'x')).toMatchObject({ state: 'absent' })
  })
  it('主機清單查詢失敗 → error（不是 absent）', async () => {
    const api = vi.fn(async (u: string) => { if (u === '/api/v2/hosts') throw new Error('逾時'); return u === '/api/onboard/failures' ? { items: [] } : { mode: 'none' } })
    const r = await lookupPendingMiss(api, 'x'); expect(r.state).toBe('error'); expect(r.err).toContain('主機清單')
  })
})
