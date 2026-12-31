// W-FIX-U136 M1：6.1 待納管那一列看得出「為什麼沒被自動納管」（後端 v2_onboard.pending 的 auto_skip 放說明最前面），
// 而且照樣可以勾（人工單台納管不受影響）。骨架同 v2OnboardCategories.spec.ts，全假資料（10.99.x）、無網路。
import { enableAutoUnmount, flushPromises, mount } from '@vue/test-utils'
import { computed, defineAsyncComponent, defineComponent, h, onBeforeUnmount, onMounted, reactive, ref, Suspense, watch } from 'vue'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import * as ipf from '../utils/ipFilter'

enableAutoUnmount(afterEach)
const route = reactive({ query: {} as Record<string, any>, hash: '' })
const PENDING = {
  actionable_tabs: ['ssh', 'winrm', 'agent'], pending_tabs: ['ssh', 'winrm', 'agent'],
  tab_label: { ssh: 'SSH 收集', winrm: 'WinRM 收集', agent: 'Push Agent' },
  results: [
    { ip: '10.99.71.1', hostname: 'e2a', tab: 'ssh', route: 'ssh', status: 'needs_credential', message: '22 通、這台還沒納管',
      auto_skip: '作業系統版本不明／未登記，不自動納管（作業系統分組：Linux（版本不明））' },
    { ip: '10.99.71.2', hostname: 'web02', tab: 'ssh', route: 'ssh', status: 'needs_credential', message: '22 通、這台還沒納管' },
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

describe('6.1 待納管：自動納管跳過的原因（W-FIX-U136）', () => {
  it('有 auto_skip 的列：說明最前面寫原因，照樣可以勾', async () => {
    const w = await mountOnboard({ route: 'ssh' })
    const r = w.find('[data-ip="10.99.71.1"]')
    expect(r.attributes('data-msg')).toBe('作業系統版本不明／未登記，不自動納管（作業系統分組：Linux（版本不明））。22 通、這台還沒納管')
    expect(r.find('.pick').exists()).toBe(true)
    const o = w.find('[data-ip="10.99.71.2"]')
    expect(o.attributes('data-msg')).toBe('22 通、這台還沒納管')
  })
})