// U113（2.121.0）：6.1 待納管加回「大型主機／儲存設備／網路設備」三份清單——收集方式那排七顆、各自數字＝下鑽、
// 「全部」與頁首只算三條路；儲存／網路／大型主機都不能勾選、下一步照收集分派指路（U113-F3：AIX 入口暫不開，指到舊版納入管理）。
// 實掛整頁，全假資料（10.99.x）、無網路。骨架同 v2OnboardOcp.spec.ts。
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
    { ip: '10.99.70.1', hostname: 'web01', tab: 'ssh', route: 'ssh', status: 'needs_credential' },
    { ip: '10.99.70.11', hostname: 'aix01', tab: 'mainframe', route: 'ssh', status: 'needs_credential', mainframe_onboardable: true },
    { ip: '10.99.70.12', hostname: 'as400a', tab: 'mainframe', route: 'ssh', status: 'not_onboardable', mainframe_onboardable: false,
      not_onboardable_kind: 'appliance', guide: { kind: 'ibmi', how: 'HMC 收集', page: '/v2/collect?tab=hmc', page_label: 'HMC 收集' } },
    { ip: '10.99.70.21', hostname: 'sto01', tab: 'storage', route: 'ssh', status: 'not_onboardable', not_onboardable_kind: 'storage',
      message: '儲存設備——另有納管方式', vendor: { vendor: 'NetApp', text: '儲存設備・NetApp' },
      guide: { kind: 'storage', how: 'SAN 收集', page: '/v2/collect?tab=san', page_label: 'SAN 收集' } },
    { ip: '10.99.70.31', hostname: 'sw01', tab: 'network', route: 'ssh', status: 'not_onboardable', not_onboardable_kind: 'network',
      guide: { kind: 'network', how: null, page: null, page_label: null, note: '目前不收（暫時無打算）' } },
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
const rowIps = (w: any) => w.findAll('.row').map((x: any) => x.attributes('data-ip'))

describe('6.1 待納管：大型主機／儲存設備／網路設備（U113）', () => {
  it('收集方式那排七顆、順序固定；「全部」與頁首只算三條路', async () => {
    const w = await mountOnboard()
    const order = w.findAll('[data-test^="pend-tab-"]').map((x: any) => x.attributes('data-test').replace('pend-tab-', ''))
    expect(order).toEqual(['all', 'ssh', 'winrm', 'agent', 'ocp', 'mainframe', 'storage', 'network'])
    expect(w.find('[data-test="pend-tab-mainframe"]').text()).toBe('大型主機 2')
    expect(chipN(w, 'storage')).toBe(1)
    expect(chipN(w, 'network')).toBe(1)
    expect(Number(w.find('[data-test="pend-tab-all"]').text().replace(/\D/g, ''))).toBe(1)
    expect(Number(w.find('[data-test="ob-head-pending"]').text())).toBe(1)
    expect(rowIps(w)).toEqual(['10.99.70.1'])
  })
  it('每顆的數字＝點下去的列數', async () => {
    for (const t of ['mainframe', 'storage', 'network']) {
      const w = await mountOnboard({ route: t })
      expect(w.findAll('.row').length).toBe(chipN(w, t))
      w.unmount()
    }
  })
  it('儲存／網路設備：不能勾選、批次鈕拿不到；下一步照收集分派指路', async () => {
    const w = await mountOnboard({ route: 'storage' })
    expect(w.findAll('.pick').length).toBe(0)
    expect(w.find('[data-test="pend-ssh"]').text()).toContain('（0）')
    expect(w.find('[data-test="pend-probe"]').text()).toContain('（0）')
    const r = w.find('[data-ip="10.99.70.21"]')
    expect(r.find('.next').text()).toBe('走 SAN 收集')
    expect(r.find('.next').attributes('data-to')).toBe('/v2/collect?tab=san')
    expect(r.attributes('data-msg')).toBe('儲存設備・NetApp。儲存設備——另有納管方式')
    expect(r.attributes('data-export')).toBe(r.attributes('data-msg'))
    w.unmount()
    const n = await mountOnboard({ route: 'network' })
    expect(n.findAll('.pick').length).toBe(0)
    const rn = n.find('[data-ip="10.99.70.31"]')
    expect(rn.find('.next').text()).toBe('目前不收（暫時無打算）')
    expect(rn.find('.next').attributes('data-to')).toBe('')
  })
  // U113-F3（主管 12-16：AIX 入口今晚不開）：大型主機（AIX、AS400 都一樣）一律不可勾；可佈帳號的 AIX 下一步純文字「勾選入口尚未開放」、不給連結
  it('大型主機：可佈帳號的 AIX（走 SSH、沒有指路）也不能勾；下一步純文字不給連結；AS400 走 HMC 收集', async () => {
    const w = await mountOnboard({ route: 'mainframe' })
    expect(w.findAll('.pick').length).toBe(0)
    const can = w.findComponent(Table).props('canSelect')
    for (const r of w.findComponent(Table).props('rows')) expect(can(r)).toBe(false)
    expect(w.find('[data-ip="10.99.70.12"] .next').text()).toBe('走 HMC 收集')
    // W-AGY-FE：/adopt 已翻新、點了會彈回 6.1——改純文字、不給連結
    expect(w.find('[data-ip="10.99.70.11"] .next').text()).toBe('可納管（AIX）：勾選入口尚未開放')
    expect(w.find('[data-ip="10.99.70.11"] .next').attributes('data-to')).toBe('')
  })
  it('大型主機：就算全選（勾選狀態被硬塞進來），「納管 SSH」與批次鈕也拿不到', async () => {
    const w = await mountOnboard({ route: 'mainframe' })
    w.findComponent(Table).vm.$emit('update:selected', { '10.99.70.11': true, '10.99.70.12': true })
    await flushPromises()
    const btn = w.find('[data-test="pend-ssh"]')
    expect(btn.text()).toContain('（0）')
    expect(btn.attributes('disabled')).toBeDefined()
    await btn.trigger('click'); await flushPromises()
    expect(w.find('.om').exists()).toBe(false)
    expect(w.find('.bom').exists()).toBe(false)
  })
})
