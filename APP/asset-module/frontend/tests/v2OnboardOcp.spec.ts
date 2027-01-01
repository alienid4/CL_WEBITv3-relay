// U95（2.117.0）：6.1 待納管把 OpenShift 節點獨立成「OCP 收集」——收集方式那排多一顆「OCP 收集 N」、
// OCP 列用全站 OCP 節點標籤、下一步「看叢集」連到該座叢集、不給勾選納管；加總＝下鑽（每顆的 N＝點進去的列數，加起來＝全部）。
// 實掛整頁，全假資料（10.99.x、demo-sit）、無網路。
import { enableAutoUnmount, flushPromises, mount } from '@vue/test-utils'
import { computed, defineAsyncComponent, defineComponent, h, onBeforeUnmount, onMounted, reactive, ref, Suspense, watch } from 'vue'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import * as ipf from '../utils/ipFilter'

enableAutoUnmount(afterEach)
const route = reactive({ query: {} as Record<string, any>, hash: '' })
const PENDING = {
  actionable_tabs: ['ssh', 'winrm', 'agent'], pending_tabs: ['ssh', 'winrm', 'agent', 'ocp'],
  tab_label: { ssh: 'SSH 收集', winrm: 'WinRM 收集', agent: 'Push Agent', ocp: 'OCP 收集' },
  results: [
    { ip: '10.99.70.1', hostname: 'web01', tab: 'ssh', route: 'ssh', status: 'needs_credential' },
    { ip: '10.99.70.2', hostname: 'node-w2', tab: 'ocp', route: 'ssh', route_tab: 'ssh', status: 'needs_credential',
      ocp: { cluster: 'demo-sit', why: '依據：資產用途寫明是 OCP 叢集節點' } },
    { ip: '10.99.70.3', hostname: 'node-w3', tab: 'ocp', route: 'ssh', status: 'not_onboardable', ocp: { cluster: null, why: '依據：x' } },
    { ip: '10.99.70.4', hostname: 'win04', tab: 'winrm', route: 'winrm', status: 'win_pending' },
  ],
}

// 表格替身：照 V2Table 的介面畫名稱插槽、下一步連結、只有 canSelect 過的列才有勾選
const Table = defineComponent({ props: ['rows', 'cols', 'selected', 'selectable', 'prefix', 'rowKey', 'empty', 'max', 'canSelect'], emits: ['update:selected'], setup(p, { emit, slots }) {
  return () => h('div', { class: 'tbl' }, (p.rows ?? []).map((r: any) => {
    const next = (p.cols ?? []).find((c: any) => c.k === 'next')
    const to = next?.link ? next.link(r) : null
    // 說明欄：照 V2Table——畫面全文／展開＝text(r) ?? r[k]，匯出＝xtext ?? text ?? r[k]，摘要＝brief(r)
    const msg = (p.cols ?? []).find((c: any) => c.k === 'message')
    const full = msg ? (msg.text ? msg.text(r) : r[msg.k]) : ''
    const exp = msg ? (msg.xtext ? msg.xtext(r) : msg.text ? msg.text(r) : r[msg.k]) : ''
    return h('div', { class: 'row', 'data-ip': r.ip, 'data-msg': full ?? '', 'data-export': exp ?? '', 'data-brief': msg?.brief ? msg.brief(r) : '' }, [
      h('span', { class: 'ip' }, r.ip),
      h('span', { class: 'name' }, slots['cell-name'] ? slots['cell-name']!({ row: r }) : r.name),
      h('span', { class: 'next', 'data-to': to ?? '' }, r.next),
      (!p.canSelect || p.canSelect(r)) ? h('button', { class: 'pick', onClick: () => emit('update:selected', { ...(p.selected || {}), [r.ip]: true }) }, 'pick') : null])
  }))
} })
const OcpTag = defineComponent({ props: ['cluster', 'to'], setup(p) { return () => h('b', { class: 'ocp-tag', 'data-to': p.to ?? '' }, p.cluster ? `OCP 節點｜${p.cluster}` : 'OCP 節點') } })
const Spy = (cls: string) => defineComponent({ props: ['ips', 'ip'], setup(p) { return () => h('div', { class: cls, 'data-ips': (p.ips ?? []).join(',') }) } })
const Pass = defineComponent({ setup(_, { slots }) { return () => h('div', slots.default?.()) } })
const Page = defineComponent({ props: ['modelValue', 'tabs', 'width'], setup(_, { slots }) { return () => h('div', [slots.title?.(), slots.conclusion?.(), slots.tab?.()]) } })
const Link = defineComponent({ props: ['to'], setup(p, { slots, attrs }) { return () => h('a', { ...attrs, href: typeof p.to === 'string' ? p.to : JSON.stringify(p.to) }, slots.default?.()) } })

beforeEach(() => {
  route.query = {}; route.hash = ''
  for (const [k, v] of Object.entries({ ...ipf, ref, reactive, computed, onMounted, onBeforeUnmount, watch, defineAsyncComponent })) vi.stubGlobal(k, v)
  vi.stubGlobal('definePageMeta', () => {})
  vi.stubGlobal('useToast', () => ({ showToast: () => {} }))
  vi.stubGlobal('useAuth', () => ({ isAdmin: ref(true), isViewer: ref(false) }))
  vi.stubGlobal('useRoute', () => route)
  vi.stubGlobal('useRouter', () => ({ replace: (x: any) => { route.query = x.query ?? route.query } }))
  vi.stubGlobal('useRuntimeConfig', () => ({ public: { apiBase: '' } }))
  vi.stubGlobal('useTableExport', () => ({ exportTable: () => {}, busy: ref(false) }))
  vi.stubGlobal('useGuardedFetch', () => ({ guardedFetch: async () => ({}) }))
  vi.stubGlobal('useApi', () => ({ apiFetch: async (url: string) => {
    if (url === '/api/v2/onboard/pending') return JSON.parse(JSON.stringify(PENDING))
    if (url === '/api/onboard/audit/latest-by-ip') return {}
    return {}
  } }))
})
afterEach(() => vi.unstubAllGlobals())

const stubs = { InfoNote: { template: '<i />' }, V2Table: Table, V2OcpTag: OcpTag, NuxtLink: Link, ClientOnly: Pass, V2Page: Page,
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
const chipN = (w: any, t: string) => Number((w.find(`[data-test="pend-tab-${t}"]`).text().match(/(\d+)\s*$/) || [])[1])

describe('6.1 待納管：OCP 收集（U95）', () => {
  it('收集方式那排多一顆「OCP 收集 N」；待納管（頁首、全部）只算可處理三類，OCP 不加進去', async () => {
    const w = await mountOnboard()
    expect(w.find('[data-test="pend-tab-ocp"]').text()).toBe('OCP 收集 2')
    expect(chipN(w, 'ssh')).toBe(1)
    const act = ['ssh', 'winrm', 'agent'].reduce((s, t) => s + chipN(w, t), 0)
    expect(act).toBe(2)
    expect(Number(w.find('[data-test="pend-tab-all"]').text().replace(/\D/g, ''))).toBe(act)
    expect(Number(w.find('[data-test="ob-head-pending"]').text())).toBe(act)
    // 「全部」列出來的＝可處理三類那幾列（加總＝下鑽），OCP 不在裡面
    expect(w.findAll('.row').map((x: any) => x.attributes('data-ip'))).toEqual(['10.99.70.1', '10.99.70.4'])
    expect(act + chipN(w, 'ocp')).toBe(PENDING.results.length)
  })
  it('「全部」搜 OCP 節點的 IP：講出它在 OCP 收集並給連結，不說成沒有待納管', async () => {
    const w = await mountOnboard({ ip: '10.99.70.2' })
    expect(w.findAll('.row').length).toBe(0)
    expect(w.find('[data-test="pend-ocp-hit"]').text()).toContain('OCP 收集')
    expect(w.find('[data-test="pend-miss"]').exists()).toBe(false)
  })
  it('OCP 列的說明：畫面、展開、匯出同一個值（OCP 依據，不是舊的收集訊息）', async () => {
    ;(PENDING.results[1] as any).message = '22 通，但收集帳號進不去'
    try {
      const w = await mountOnboard({ route: 'ocp' })
      const r2 = w.find('[data-ip="10.99.70.2"]')
      expect(r2.attributes('data-msg')).toBe('依據：資產用途寫明是 OCP 叢集節點')
      expect(r2.attributes('data-export')).toBe('依據：資產用途寫明是 OCP 叢集節點')
      expect(r2.attributes('data-brief')).toBe('依據')
    } finally { delete (PENDING.results[1] as any).message }
  })
  it('點 OCP 收集：只列 OCP 那幾台，列數＝按鈕上的 N（加總＝下鑽）', async () => {
    const w = await mountOnboard({ route: 'ocp' })
    expect(w.findAll('.row').map((x: any) => x.attributes('data-ip'))).toEqual(['10.99.70.2', '10.99.70.3'])
    expect(w.findAll('.row').length).toBe(chipN(w, 'ocp'))
  })
  it('OCP 列：全站 OCP 節點標籤、下一步「看叢集」連到該座叢集；判不出叢集就連叢集總表', async () => {
    const w1 = await mountOnboard()
    const r1 = w1.find('[data-ip="10.99.70.1"]')
    expect(r1.find('.ocp-tag').exists()).toBe(false)
    expect(r1.find('.next').text()).toBe('執行納管')
    const w = await mountOnboard({ route: 'ocp' })
    const r2 = w.find('[data-ip="10.99.70.2"]')
    expect(r2.find('.ocp-tag').text()).toBe('OCP 節點｜demo-sit')
    expect(r2.find('.next').text()).toBe('看叢集')
    expect(r2.find('.next').attributes('data-to')).toBe('/v2/arch?tab=ocpdetail&cluster=demo-sit')
    const r3 = w.find('[data-ip="10.99.70.3"]')
    expect(r3.find('.next').text()).toBe('看叢集')
    expect(r3.find('.next').attributes('data-to')).toBe('/v2/arch?tab=ocpdetail')
  })
  it('OCP 列不給勾選、不會被送去納管', async () => {
    const wo = await mountOnboard({ route: 'ocp' })
    expect(wo.findAll('.row').length).toBe(2)
    expect(wo.findAll('.pick').length).toBe(0)
    wo.unmount()
    const w = await mountOnboard()
    await w.find('[data-ip="10.99.70.1"] .pick').trigger('click')
    const btn = w.find('[data-test="pend-ssh"]')
    expect(btn.text()).toContain('（1）')
    await btn.trigger('click')
    expect(w.find('.om').exists() || w.find('.bom').exists()).toBe(true)
    expect(w.find('.bom').exists() ? w.find('.bom').attributes('data-ips') : '10.99.70.1').not.toContain('10.99.70.2')
  })
})
