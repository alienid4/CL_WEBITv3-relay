// U109：6.1 納管作業進頁要快——第一屏只等目前頁籤那支；頁首另外兩個數字等它回來後一支接一支抓（不同時發三支）；
// 切頁籤不重複發；頁首數字跟頁籤上的數字同一個來源。實掛整頁，全假資料（10.99.x）、無網路，回應由測試手動放行。
import { enableAutoUnmount, flushPromises, mount } from '@vue/test-utils'
import { computed, defineAsyncComponent, defineComponent, h, onBeforeUnmount, onMounted, reactive, ref, Suspense, watch } from 'vue'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import * as ipf from '../utils/ipFilter'

enableAutoUnmount(afterEach)
const route = reactive({ query: {} as Record<string, any>, hash: '' })
const HEAD = ['/api/v2/onboard/pending', '/api/onboard/failures', '/api/v2/hosts']
const PENDING = {
  actionable_tabs: ['ssh', 'winrm', 'agent'], pending_tabs: ['ssh', 'winrm', 'agent', 'ocp'],
  tab_label: { ssh: 'SSH 收集', winrm: 'WinRM 收集', agent: 'Push Agent', ocp: 'OCP 收集' },
  results: [
    { ip: '10.99.71.1', hostname: 'a01', tab: 'ssh', route: 'ssh', status: 'needs_credential' },
    { ip: '10.99.71.2', hostname: 'a02', tab: 'ssh', route: 'ssh', status: 'needs_credential' },
    { ip: '10.99.71.3', hostname: 'w03', tab: 'winrm', route: 'winrm', status: 'win_pending' },
    { ip: '10.99.71.4', hostname: 'n04', tab: 'ocp', route: 'ssh', status: 'needs_credential', ocp: { cluster: null, why: '依據：x' } },
  ],
}
const FAILS = { items: [{ ip: '10.99.72.1', resolved: false, reason: '密碼' }, { ip: '10.99.72.2', resolved: true, reason: '' }],
  summary: { by_reason: { 密碼: 1 } } }
const ONB_ROWS = [{ ip: '10.99.73.1', type: 'Linux' }, { ip: '10.99.73.2', type: 'Windows' }, { ip: '10.99.73.3', type: 'Linux' }]

// 每支請求先掛著，測試按 release(url) 才回；記下發出順序與「同一時間有幾支頁首請求在路上」
let calls: { url: string; query?: any }[] = []
let waiting: { url: string; query?: any; resolve: (v: any) => void }[] = []
let maxHeadInFlight = 0
const headInFlight = () => waiting.filter(w => HEAD.includes(w.url)).length
function answer(url: string, query?: any) {
  if (url === '/api/v2/onboard/pending') return JSON.parse(JSON.stringify(PENDING))
  if (url === '/api/onboard/failures') return JSON.parse(JSON.stringify(FAILS))
  if (url === '/api/v2/hosts') return query?.size === 1 ? { total: ONB_ROWS.length, rows: ONB_ROWS.slice(0, 1) } : { total: ONB_ROWS.length, rows: ONB_ROWS }
  return {}
}
async function release(url: string) {
  const i = waiting.findIndex(w => w.url === url)
  if (i < 0) throw new Error(`沒有在等的請求：${url}（在等：${waiting.map(w => w.url).join('、')}）`)
  const [w] = waiting.splice(i, 1)
  w.resolve(answer(w.url, w.query))
  await flushPromises(); await flushPromises()
}

const Table = defineComponent({ props: ['rows', 'cols', 'selected', 'selectable', 'prefix', 'rowKey', 'empty', 'max', 'canSelect'], setup(p) {
  return () => h('div', { class: 'tbl' }, (p.rows ?? []).map((r: any) => h('div', { class: 'row', 'data-ip': r.ip }, r.ip)))
} })
const Spy = (cls: string) => defineComponent({ props: ['ips', 'ip', 'rows'], setup() { return () => h('div', { class: cls }) } })
const Pass = defineComponent({ setup(_, { slots }) { return () => h('div', slots.default?.()) } })
// 頁籤列替身：把 V2Page 收到的頁籤字（含數字）畫出來，才比得到「頁首數字＝頁籤數字」
const Page = defineComponent({ props: ['modelValue', 'tabs', 'width'], setup(p, { slots }) {
  return () => h('div', [h('nav', (p.tabs ?? []).map((t: any) => h('span', { class: 'gtab', 'data-k': t.k }, t.label))), slots.title?.(), slots.conclusion?.(), slots.tab?.()])
} })
const Link = defineComponent({ props: ['to'], setup(p, { slots, attrs }) { return () => h('a', { ...attrs, href: typeof p.to === 'string' ? p.to : JSON.stringify(p.to) }, slots.default?.()) } })
const Managed = defineComponent({ props: ['rows'], setup(p) { return () => h('div', { class: 'managed', 'data-n': (p.rows ?? []).length }) } })

beforeEach(() => {
  calls = []; waiting = []; maxHeadInFlight = 0
  route.query = {}; route.hash = ''
  for (const [k, v] of Object.entries({ ...ipf, ref, reactive, computed, onMounted, onBeforeUnmount, watch, defineAsyncComponent })) vi.stubGlobal(k, v)
  vi.stubGlobal('definePageMeta', () => {})
  vi.stubGlobal('useToast', () => ({ showToast: () => {} }))
  vi.stubGlobal('useAuth', () => ({ isAdmin: ref(true), isViewer: ref(false) }))
  vi.stubGlobal('useNavVisibility', () => ({ canSee: () => true }))
  vi.stubGlobal('useRoute', () => route)
  vi.stubGlobal('useRouter', () => ({ replace: (x: any) => { route.query = x.query ?? route.query } }))
  vi.stubGlobal('useRuntimeConfig', () => ({ public: { apiBase: '' } }))
  vi.stubGlobal('useTableExport', () => ({ exportTable: () => {}, busy: ref(false) }))
  vi.stubGlobal('useGuardedFetch', () => ({ guardedFetch: async () => ({}) }))
  vi.stubGlobal('useApi', () => ({ apiFetch: (url: string, opts?: any) => {
    calls.push({ url, query: opts?.query })
    if (!HEAD.includes(url)) return Promise.resolve(answer(url, opts?.query))   // 頁首三支以外（上次納管紀錄等）直接回
    return new Promise((resolve) => {
      waiting.push({ url, query: opts?.query, resolve })
      maxHeadInFlight = Math.max(maxHeadInFlight, headInFlight())
    })
  } }))
})
afterEach(() => vi.unstubAllGlobals())

const stubs = { InfoNote: { template: '<i />' }, V2Table: Table, NuxtLink: Link, ClientOnly: Pass, V2Page: Page,
  BatchProbeModal: Spy('probe-modal'), PrecheckModal: Spy('precheck-modal'), PreinfoPanel: Spy('preinfo'),
  OnboardModal: Spy('om'), BatchOnboardModal: Spy('bom'), WinOnboardModal: Spy('wom'), RevokeModal: Spy('rm'), WinRevokeModal: Spy('wrm'),
  V2BatchAuto: Spy('ba'), V2BizLinks: Spy('biz'), V2AdoptManaged: Managed, V2OcpTag: Spy('ocp') }

async function mountOnboard(tab: string) {
  route.query = { tab }
  const O = (await import('../pages/v2/onboard.vue')).default
  const w = mount(defineComponent({ setup: () => () => h(Suspense, null, { default: () => h(O) }) }), { global: { stubs } })
  await flushPromises(); await flushPromises()
  return w
}
const headCalls = () => calls.filter(c => HEAD.includes(c.url)).map(c => (c.url === '/api/v2/hosts' ? `hosts:${c.query?.size}` : c.url))
const headText = (w: any) => w.find('[data-test="ob-head"]').text()
const tabLabel = (w: any, k: string) => w.find(`.gtab[data-k="${k}"]`).text()

describe('6.1 進頁載入順序（U109）', () => {
  it('預設（待納管）：先只發待納管那支；回來後才抓納管失敗，再抓已納管數字——三支從不同時在路上', async () => {
    const w = await mountOnboard('pending')
    expect(headCalls()).toEqual(['/api/v2/onboard/pending'])
    await release('/api/v2/onboard/pending')
    expect(headCalls()).toEqual(['/api/v2/onboard/pending', '/api/onboard/failures'])
    expect(w.find('[data-test="ob-head-pending"]').text()).toBe('3')   // SSH 2＋WinRM 1（OCP 不算進待納管）
    await release('/api/onboard/failures')
    expect(headCalls()).toEqual(['/api/v2/onboard/pending', '/api/onboard/failures', 'hosts:1'])
    await release('/api/v2/hosts')
    expect(maxHeadInFlight).toBe(1)
    expect(waiting.length).toBe(0)
  })

  it('從納管失敗頁籤進來：先只等納管失敗；之後才依序抓待納管、已納管數字', async () => {
    const pending = mountOnboard('failed')
    await flushPromises()
    expect(headCalls()).toEqual(['/api/onboard/failures'])
    await release('/api/onboard/failures')
    await pending
    expect(headCalls()).toEqual(['/api/onboard/failures', '/api/v2/onboard/pending'])
    await release('/api/v2/onboard/pending')
    expect(headCalls()).toEqual(['/api/onboard/failures', '/api/v2/onboard/pending', 'hosts:1'])
    await release('/api/v2/hosts')
    expect(maxHeadInFlight).toBe(1)
  })

  it('從已納管頁籤進來：已納管整份就是頁首數字的來源，不另抓 size=1 那支', async () => {
    const p = mountOnboard('onboarded')
    await flushPromises()
    expect(headCalls()).toEqual(['hosts:0'])
    await release('/api/v2/hosts')
    await p
    await release('/api/v2/onboard/pending')
    await release('/api/onboard/failures')
    expect(headCalls()).toEqual(['hosts:0', '/api/v2/onboard/pending', '/api/onboard/failures'])
    expect(maxHeadInFlight).toBe(1)
  })

  it('背景正在抓納管失敗時切到那個頁籤：等同一支，不重複發', async () => {
    await mountOnboard('pending')
    await release('/api/v2/onboard/pending')
    expect(headCalls().filter(u => u === '/api/onboard/failures').length).toBe(1)
    route.query = { tab: 'failed' }
    await flushPromises()
    expect(headCalls().filter(u => u === '/api/onboard/failures').length).toBe(1)
    await release('/api/onboard/failures')
    await release('/api/v2/hosts')
    // 切回待納管、再切去納管失敗：資料都在了，一支都不再發
    const n = calls.length
    route.query = { tab: 'pending' }; await flushPromises()
    route.query = { tab: 'failed' }; await flushPromises()
    expect(calls.length).toBe(n)
  })

  it('W-U118：待納管還在抓時，表格區是載入中骨架、頁首三個數字都是「…」，不是空白或 0', async () => {
    const w = await mountOnboard('pending')
    expect(w.find('[data-test="pend-loading"]').exists()).toBe(true)
    expect(w.find('[data-test="pend-loading"]').attributes('aria-busy')).toBe('true')
    expect(w.find('[data-test="pend-loading"] .chip').exists()).toBe(false)     // 骨架裡不放看起來能點的頁籤（W-U118-R1）
    expect(w.find('[data-test="pend-loading"] button, [data-test="pend-loading"] a').exists()).toBe(false)
    expect(headText(w)).toMatch(/待納管\s*…/)
    expect(headText(w)).toMatch(/納管失敗\s*…/)
    expect(headText(w)).toMatch(/已納管\s*…/)
    expect(headText(w)).not.toMatch(/\b0\b/)
    await release('/api/v2/onboard/pending')
    expect(w.find('[data-test="pend-loading"]').exists()).toBe(false)
    await release('/api/onboard/failures')
    await release('/api/v2/hosts')
  })

  it('W-U118：已納管數字抓失敗才顯示「—」', async () => {
    const w = await mountOnboard('pending')
    await release('/api/v2/onboard/pending')
    await release('/api/onboard/failures')
    const i = waiting.findIndex(x => x.url === '/api/v2/hosts')
    const [x] = waiting.splice(i, 1)
    ;(x as any).resolve(Promise.reject(new Error('boom')))
    await flushPromises(); await flushPromises()
    expect(headText(w)).toMatch(/已納管\s*—/)
  })

  it('頁首數字＝頁籤上的數字（同一份資料）；還沒抓到前顯示「…」／「—」，不是 0', async () => {
    const w = await mountOnboard('pending')
    await release('/api/v2/onboard/pending')
    expect(headText(w)).toMatch(/納管失敗\s*…/)
    expect(headText(w)).toMatch(/已納管\s*…/)   // W-U118：還在抓是「…」（以前是「—」，看起來像沒資料）
    await release('/api/onboard/failures')
    await release('/api/v2/hosts')
    expect(headText(w)).toMatch(/待納管\s*3/)
    expect(tabLabel(w, 'pending')).toBe('待納管 3')
    expect(headText(w)).toMatch(/納管失敗\s*1/)
    expect(tabLabel(w, 'failed')).toBe('納管失敗 1')
    expect(headText(w)).toMatch(/已納管\s*3/)
    // 點進已納管：整份抓回來後，頁首跟頁籤都改用整份的列數（同一支 /api/v2/hosts?tab=onboarded）
    route.query = { tab: 'onboarded' }; await flushPromises()
    await release('/api/v2/hosts')
    expect(headText(w)).toMatch(/已納管\s*3/)
    expect(tabLabel(w, 'onboarded')).toBe('已納管 3')
    expect(Number(w.find('.managed').attributes('data-n'))).toBe(3)
  })
})
