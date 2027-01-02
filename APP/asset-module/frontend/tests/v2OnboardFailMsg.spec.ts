// X17（12-30）：6.1 納管失敗清單要看得到原始訊息——畫面長的截短可展開、匯出帶全文。用真的 V2Table 掛整頁，假資料（10.99.x）、無網路。
import { enableAutoUnmount, flushPromises, mount } from '@vue/test-utils'
import { computed, defineAsyncComponent, defineComponent, h, onBeforeUnmount, onMounted, reactive, ref, Suspense, watch } from "vue"
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import * as ipf from '../utils/ipFilter'
import SortTh from '../components/SortTh.vue'
import { useSort, sortRows } from '../composables/useSort'
import Table from '../components/v2/Table.vue'

enableAutoUnmount(afterEach)
const LONG = 'SSH 連線失敗：SSHException: 這是一段很長的原始錯誤訊息，超過四十個字之後的內容在格子裡看不到，要點開或匯出才看得到。結尾標記END'
const FAILS = { summary: { total: 1, by_reason: { 其他: 1 }, credential: 0 }, items: [
  { ip: '10.99.71.1', hostname: 'f1', reason: '其他', next_step: '看「原始訊息」欄判斷', message: LONG, fail_count: 1, last_tried_at: '2026-12-30 09:00:00', platform: 'linux' },
] }
const route = reactive({ query: {} as Record<string, any>, hash: '' })
const exported: any[] = []
let admin = true

beforeEach(() => {
  route.query = { tab: 'failed' }; route.hash = ''; exported.length = 0; admin = true
  for (const [k, v] of Object.entries({ ...ipf, ref, reactive, computed, onMounted, onBeforeUnmount, watch, defineAsyncComponent, useSort, sortRows })) vi.stubGlobal(k, v)
  vi.stubGlobal('definePageMeta', () => {})
  vi.stubGlobal('useToast', () => ({ showToast: () => {} }))
  vi.stubGlobal('useAuth', () => ({ isAdmin: ref(admin), isViewer: ref(false) }))
  vi.stubGlobal('useRoute', () => route)
  vi.stubGlobal('useRouter', () => ({ replace: (x: any) => { route.query = x.query ?? route.query } }))
  vi.stubGlobal('useRuntimeConfig', () => ({ public: { apiBase: '' } }))
  vi.stubGlobal('useV2ExportName', () => () => '納管失敗')
  vi.stubGlobal('useTableExport', () => ({ exportTable: (_n: string, head: string[], body: any[][]) => { exported.push({ head, body }) }, busy: ref(false) }))
  vi.stubGlobal('useGuardedFetch', () => ({ guardedFetch: async () => ({}) }))
  vi.stubGlobal('useApi', () => ({ apiFetch: async (url: string) => {
    if (String(url).startsWith('/api/onboard/failures')) return JSON.parse(JSON.stringify(FAILS))
    if (url === '/api/v2/onboard/pending') return { actionable_tabs: [], pending_tabs: [], tab_label: {}, results: [] }
    return {}
  } }))
})

const Pass = defineComponent({ setup(_, { slots }) { return () => h('div', slots.default?.()) } })
const Page = defineComponent({ props: ['modelValue', 'tabs', 'width'], setup(_, { slots }) { return () => h('div', [slots.title?.(), slots.conclusion?.(), slots.tab?.()]) } })
const Link = defineComponent({ props: ['to'], setup(p, { slots, attrs }) { return () => h('a', { ...attrs, href: typeof p.to === 'string' ? p.to : JSON.stringify(p.to) }, slots.default?.()) } })

async function open() {
  const Onboard = (await import('../pages/v2/onboard.vue')).default
  const w = mount(defineComponent({ setup: () => () => h(Suspense, null, { default: () => h(Onboard) }) }), { global: { components: { V2Table: Table, SortTh, V2Page: Page, NuxtLink: Link }, stubs: { ClientOnly: Pass, InfoNote: true } } })
  await flushPromises(); await flushPromises()
  return w
}

describe('X17 納管失敗的原始訊息', () => {
  it('格子先顯示短的，點「⋯」看得到全文；匯出帶全文', async () => {
    const w = await open()
    const head = w.findAll("thead th").map(x => x.text())
    expect(head.join('|')).toContain('原始訊息')
    const row = () => w.find('tbody tr[data-r]')
    expect(row().text()).not.toContain('結尾標記END')
    await row().find('button.more').trigger('click')
    expect(row().text()).toContain('結尾標記END')
    await w.find('[data-test="export"]').trigger('click'); await flushPromises()
    const i = exported[0].head.indexOf('原始訊息')
    expect(exported[0].body[0][i]).toBe(LONG)
  })
  it('不是管理員：畫面與匯出都沒有原始訊息', async () => {
    admin = false
    const w = await open()
    expect(w.findAll('thead th').map(x => x.text()).join('|')).not.toContain('原始訊息')
    expect(w.find('table').text()).not.toContain('很長的原始錯誤訊息')
    expect(w.html()).not.toContain('很長的原始錯誤訊息')
    await w.find('[data-test="export"]').trigger('click'); await flushPromises()
    expect(exported[0].head).toContain('失敗原因')
    expect(exported[0].head).not.toContain('原始訊息')
    expect(JSON.stringify(exported[0].body)).not.toContain('結尾標記END')
  })
})
