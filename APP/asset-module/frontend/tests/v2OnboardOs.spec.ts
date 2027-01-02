// U112（2.121.0）：6.1 待納管加 OS 欄（版本＋來源：實測／DYN 預估／CIA 預估／未登記）、OS 篩選（台數＝下鑽、跟其他篩選同一份、
// 網址參數 os=、切收集方式自動清掉、超過 8 個收起來）、說明摘要縮到 12 個字。實掛整頁，全假資料（10.99.x）、無網路。骨架同 v2OnboardOcp.spec.ts。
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
    { ip: '10.99.70.1', hostname: 'a1', tab: 'ssh', route: 'ssh', status: 'needs_credential', environment: '正式', os_text: 'RHEL 8.10', os_source: 'CIA', os_group: 'RHEL 8',
      message: '22 通、這台還沒納管——未用收集帳號試登入（避免在對方主機留下登入失敗紀錄）。請對這台執行納管' },
    { ip: '10.99.70.2', hostname: 'a2', tab: 'ssh', route: 'ssh', status: 'needs_credential', environment: '測試', os_text: 'RHEL 8.6', os_source: 'DYN', os_group: 'RHEL 8' },
    { ip: '10.99.70.3', hostname: 'a3', tab: 'ssh', route: 'ssh', status: 'needs_credential', environment: '正式', os_text: 'RHEL 9.4', os_source: '實測', os_group: 'RHEL 9' },
    { ip: '10.99.70.4', hostname: 'a4', tab: 'ssh', route: 'ssh', status: 'needs_credential', environment: '正式', os_text: null, os_source: '無', os_group: '未登記' },
    { ip: '10.99.70.5', hostname: 'w1', tab: 'winrm', route: 'winrm', status: 'win_pending', environment: '正式', os_text: 'Windows Server 2016', os_source: 'CIA', os_group: 'Windows Server 2016' },
  ],
}

// 表格替身：照 V2Table 的介面畫名稱插槽、下一步連結、只有 canSelect 過的列才有勾選
const Table = defineComponent({ props: ['rows', 'cols', 'exportCols', 'selected', 'selectable', 'prefix', 'rowKey', 'empty', 'max', 'canSelect'], emits: ['update:selected'], setup(p, { emit, slots }) {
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
const ips = (w: any) => w.findAll('.row').map((x: any) => x.attributes('data-ip'))
const osChipN = (w: any, g: string) => Number((w.find(`[data-test="pend-os-${g}"]`).text().match(/(\d+)\s*$/) || [])[1])
const tbl = (w: any) => w.findComponent(Table)
const col = (w: any, k: string) => tbl(w).props('cols').find((c: any) => c.k === k)

describe('6.1 待納管：OS 欄、OS 篩選、說明縮短（U112）', () => {
  it('OS 欄：顯示版本＋來源；沒有 OS 寫「未登記」；匯出 OS 是純文字、另一欄 OS 來源', async () => {
    const w = await mountOnboard()
    const c = col(w, 'os_text')
    expect(c.label).toBe('OS')
    const rows = tbl(w).props('rows')
    const by = (ip: string) => rows.find((r: any) => r.ip === ip)
    expect(c.text(by('10.99.70.1'))).toBe('RHEL 8.10（CIA 預估）')
    expect(c.text(by('10.99.70.2'))).toBe('RHEL 8.6（DYN 預估）')
    expect(c.text(by('10.99.70.3'))).toBe('RHEL 9.4（實測）')
    expect(c.text(by('10.99.70.4'))).toBe('未登記')
    expect(c.xtext(by('10.99.70.1'))).toBe('RHEL 8.10')
    expect(tbl(w).props('exportCols')).toEqual([{ k: 'os_source', label: 'OS 來源' }])
  })
  it('說明欄：摘要不超過 12 個字（＋…），展開與匯出是全文', async () => {
    const w = await mountOnboard()
    const r = w.find('[data-ip="10.99.70.1"]')
    expect(r.attributes('data-brief').replace('…', '').length).toBeLessThanOrEqual(12)
    expect(r.attributes('data-export')).toContain('請對這台執行納管')
  })
  it('OS 那排：每個群組的台數＝點下去的列數', async () => {
    const w = await mountOnboard({ route: 'ssh' })
    expect(osChipN(w, 'RHEL 8')).toBe(2)
    for (const g of ['RHEL 8', 'RHEL 9', '未登記']) {
      const n = osChipN(w, g)
      await w.find(`[data-test="pend-os-${g}"]`).trigger('click'); await flushPromises()
      expect(ips(w).length).toBe(n)
      await w.find(`[data-test="pend-os-${g}"]`).trigger('click'); await flushPromises()
    }
  })
  it('OS 台數跟著其他篩選（環境）走：同一份資料', async () => {
    const w = await mountOnboard({ route: 'ssh' })
    const env = w.findAll('button.chip.env').find((b: any) => b.text().startsWith('測試'))!
    await env.trigger('click'); await flushPromises()
    expect(osChipN(w, 'RHEL 8')).toBe(1)
    expect(w.find('[data-test="pend-os-RHEL 9"]').exists()).toBe(false)
    await w.find('[data-test="pend-os-RHEL 8"]').trigger('click'); await flushPromises()
    expect(ips(w)).toEqual(['10.99.70.2'])
  })
  it('網址參數 os＝：帶進來就篩；點了寫回網址', async () => {
    const w = await mountOnboard({ route: 'ssh', os: 'RHEL 9' })
    expect(ips(w)).toEqual(['10.99.70.3'])
    await w.find('[data-test="pend-os-RHEL 8"]').trigger('click'); await flushPromises()
    expect(route.query.os).toBe('RHEL 8')
    expect(ips(w)).toEqual(['10.99.70.1', '10.99.70.2'])
  })
  it('切收集方式：新的收集方式底下沒有這個群組就自動清掉', async () => {
    const w = await mountOnboard({ route: 'ssh', os: 'RHEL 8' })
    expect(ips(w).length).toBe(2)
    route.query = { ...route.query, route: 'winrm' }
    await flushPromises(); await flushPromises()
    expect(route.query.os ?? '').toBe('')
    expect(ips(w)).toEqual(['10.99.70.5'])
  })
  it('群組超過 8 個只顯示前 8 個＋「其他 N」，點了展開', async () => {
    const extra = Array.from({ length: 9 }, (_, i) => ({ ip: `10.99.71.${i + 1}`, hostname: `x${i}`, tab: 'ssh', route: 'ssh',
      status: 'needs_credential', os_text: `OS${i}`, os_source: 'CIA', os_group: `G${i}` }))
    PENDING.results.push(...(extra as any))
    try {
      const w = await mountOnboard({ route: 'ssh' })
      const chips = () => w.findAll('[data-test^="pend-os-"]').filter((x: any) => !['pend-os-all', 'pend-os-more', 'pend-os-bar'].includes(x.attributes('data-test')))
      expect(chips().length).toBe(8)
      expect(w.find('[data-test="pend-os-more"]').text()).toBe('更多 OS ▾')   // X23：不寫成像台數的「其他 N」
      await w.find('[data-test="pend-os-more"]').trigger('click'); await flushPromises()
      expect(chips().length).toBe(12)
    } finally { PENDING.results.splice(PENDING.results.length - 9, 9) }
  })
  // W-AGY-FE F4：目前條件下沒有這個 OS 群組時，OS 篩選自動清掉（不再留一個看不到的條件把清單篩成空的）——原本「被 OS 擋掉再按清除」的情境不會再發生
  it('搜到的位址不屬於選的 OS：OS 篩選自動清掉（網址 os 也清）、那一列直接出現，不出現「被篩選擋掉」', async () => {
    const w = await mountOnboard({ route: 'ssh', os: 'RHEL 9', ip: '10.99.70.1' })
    await flushPromises(); await flushPromises()
    expect(route.query.os ?? '').toBe('')
    expect(w.find('[data-test="pend-blocked"]').exists()).toBe(false)
    expect(ips(w)).toEqual(['10.99.70.1'])
    expect(w.find('[data-test="pend-os-all"]').classes()).toContain('on')
  })
  it('清除篩選（工具列那顆）：只選了 OS 篩選時也會出現，按了 OS 篩選與網址 os 都清空', async () => {
    const w = await mountOnboard({ route: 'ssh', os: 'RHEL 9' })
    expect(ips(w)).toEqual(['10.99.70.3'])
    const clear = w.findAll('button.btn2').find((b: any) => b.text() === '清除篩選')
    expect(clear).toBeTruthy()
    await clear!.trigger('click'); await flushPromises(); await flushPromises()
    expect(route.query.os ?? '').toBe('')
    expect(ips(w).length).toBe(4)
  })
})
