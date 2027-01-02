// U140 X14 守門：7.5 憑證「要你處理」的三顆「查看」——點下去網址要同時帶「條件」和「清單頁籤」，且先清掉其他篩選，
// 落地頁才會是按鈕上的那個數字。
// 為什麼要用「慢一拍」的假 router：真的 vue-router 的 replace 是非同步的，route.query 要等導航結束才更新。
// 舊寫法在同一個 click 裡連做兩次 replace（先條件、再 tab），第二次拿舊網址蓋掉第一次，三顆全落在未篩選清單。
// 既有 certsWorkbenchPage.spec.ts 的假 router 同步改 route，所以抓不到這個錯。
import { enableAutoUnmount, flushPromises, mount } from '@vue/test-utils'
import { computed, defineComponent, h, onBeforeUnmount, onMounted, reactive, ref, Suspense, watch } from 'vue'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import * as filters from '../composables/certFilters'
import * as fmt from '../composables/certFormat'
import Page from '../pages/v2/certs/index.vue'
import TODO_QUERY from '../utils/certTodoQuery.json'

const route = reactive<{ params: Record<string, string>; query: Record<string, string> }>({ params: {}, query: {} })
const itemQueries: any[] = []
const SUMMARY = { cards: [{ key: 'expired', label: '已過期', count: 4 }, { key: 'd7', label: '7 天內', count: 0 }, { key: 'd30', label: '8–30 天', count: 1 }, { key: 'none', label: '無到期資料', count: 1 }],
  total_active: 8, inactive: 0, thresholds: [45, 30, 14], now_utc: '', ready: true, can_see_contacts: true, import_info: { import_items: 0, manual_items: 8, last_import_at: null, last_import_local: null, last_import_file: null } }
const OPTS = { mount_types: [], replace_statuses: [], environments: ['正式'], deactivate_reasons: [], units: [], batch_max: 500, search_fields: ['憑證名稱'] }
function fakeApi(u: string, o: any = {}) {
  if (u === '/api/certs/summary') return Promise.resolve(SUMMARY)
  if (u === '/api/certs/options') return Promise.resolve(OPTS)
  if (u === '/api/certs/items') { itemQueries.push(o?.query); return Promise.resolve({ items: [], matched: 0, total: 8 }) }
  return Promise.resolve({ batches: [] })
}
beforeEach(() => {
  route.query = {}; itemQueries.length = 0
  for (const [k, v] of Object.entries({ ...filters, ...fmt, ref, reactive, computed, watch, onMounted, onBeforeUnmount })) vi.stubGlobal(k, v)
  vi.stubGlobal('definePageMeta', () => {})
  vi.stubGlobal('useTableExport', () => ({ exportTable: () => {}, busy: ref(false) }))
  vi.stubGlobal('useV2ExportName', () => () => '憑證盤點')
  vi.stubGlobal('useRoute', () => route)
  // 慢一拍：下一個 microtask 才更新 route.query（跟真的 router 一樣，replace 回來時網址還沒變）
  vi.stubGlobal('useRouter', () => ({ replace: (o: any) => Promise.resolve().then(() => { route.query = Object.fromEntries(Object.entries(o.query || {}).filter(([, v]) => v !== undefined && v !== '')) as any }) }))
  vi.stubGlobal('useRuntimeConfig', () => ({ public: { apiBase: '' } }))
  vi.stubGlobal('useAuth', () => ({ isViewer: ref(false) }))
  vi.stubGlobal('useToast', () => ({ showToast: () => {} }))
  vi.stubGlobal('useApi', () => ({ apiFetch: (u: string, o: any) => fakeApi(u, o) }))
  vi.stubGlobal('useGuardedFetch', () => ({ guardedFetch: async () => ({}) }))
  vi.stubGlobal('navigateTo', () => {})
  vi.stubGlobal('csrfHeaders', () => ({}))
  vi.stubGlobal('httpReason', async () => '')
})
afterEach(() => vi.unstubAllGlobals())
enableAutoUnmount(afterEach)

const V2Page = defineComponent({ props: ['modelValue', 'tabs', 'back'], setup(_p, { slots }) { return () => h('div', [slots.title?.(), slots.conclusion?.(), slots.actions?.(), slots.default?.(), slots.tab?.()]) } })
const V2Table = defineComponent({ props: ['rows', 'empty', 'cols', 'exportCols', 'prefix', 'selected', 'selectable', 'server', 'exportAll', 'rowKey', 'unit'], setup() { return () => h('div', { class: 'tbl' }) } })
const passthrough = defineComponent({ setup(_p, { slots }) { return () => h('span', slots.default?.()) } })
async function mountPage() {
  const Wrap = defineComponent({ render: () => h(Suspense, null, { default: () => h(Page) }) })
  const w = mount(Wrap, { global: { components: { V2Page, V2Table, InfoNote: passthrough, NuxtLink: passthrough }, config: { globalProperties: { ...fmt, ...filters } as any } } })
  await flushPromises()
  return w
}

describe('7.5 要你處理的「查看」：條件與頁籤一次進網址', () => {
  it.each([['expired', 'status', 'expired'], ['d30', 'within', '30'], ['none', 'status', 'none']])('「查看」%s → 網址帶 %s=%s、tab=list，清單查詢也帶同一個條件', async (k, key, val) => {
    const w = await mountPage()
    await w.find(`[data-testid="cert-todo-${k}"]`).trigger('click')
    await flushPromises()
    expect(route.query[key]).toBe(val)
    expect(route.query.tab).toBe('list')
    expect(itemQueries.at(-1)).toMatchObject({ [key]: val })
    expect(w.text()).toContain('要你處理')
  })
  it('原本有別的篩選（環境、搜尋字）時先清掉：按鈕的數字是全部啟用中項目的統計', async () => {
    route.query = { env: '正式', q: 'abc', unit: '營運部', tab: 'list' }
    const w = await mountPage()
    await w.find('[data-testid="cert-todo-expired"]').trigger('click')
    await flushPromises()
    expect(route.query).toEqual({ status: 'expired', tab: 'list' })
  })
  it('條件檔三顆都有、各自只有一個條件（頁面與後端守門測試讀同一份）', () => {
    expect(Object.keys(TODO_QUERY).sort()).toEqual(['d30', 'expired', 'none'])
  })
})
