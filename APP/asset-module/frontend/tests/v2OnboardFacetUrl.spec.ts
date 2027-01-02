// X23／X25（12-30）：6.1 待納管的環境／埠／機房／等級寫進網址；清單一頁 100 筆，排序／搜尋／匯出作用在全部、勾選跨頁保留。
// 掛整頁＋真的 V2Table，假資料（10.99.x）、無網路。
import { enableAutoUnmount, flushPromises, mount } from '@vue/test-utils'
import { computed, defineAsyncComponent, defineComponent, h, onBeforeUnmount, onMounted, reactive, ref, Suspense, watch } from 'vue'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import * as ipf from '../utils/ipFilter'
import SortTh from '../components/SortTh.vue'
import { useSort, sortRows } from '../composables/useSort'
import Table from '../components/v2/Table.vue'

enableAutoUnmount(afterEach)
const N = 250
const RESULTS = Array.from({ length: N }, (_, i) => ({
  ip: `10.99.${Math.floor(i / 200)}.${(i % 200) + 1}`, hostname: `h${String(i + 1).padStart(3, '0')}`, tab: 'ssh', route: 'ssh', status: 'needs_credential',
  environment: i % 2 ? '測試' : '正式', room: i % 5 ? 'R1' : 'R2', biz_level: i % 10 ? 'L3' : 'L2', open_ports: i % 4 ? '22' : '22,3389', os_group: 'RHEL 8', os_text: 'RHEL 8.10', os_source: 'CIA',
}))
const PENDING = { actionable_tabs: ['ssh'], pending_tabs: ['ssh'], tab_label: { ssh: 'SSH 收集' }, results: RESULTS }
const route = reactive({ query: {} as Record<string, any>, hash: '' })
const exported: any[] = []
const clean = (o: any) => Object.fromEntries(Object.entries(o ?? {}).filter(([, v]) => v !== undefined))

beforeEach(() => {
  route.query = { tab: 'pending' }; route.hash = ''; exported.length = 0
  for (const [k, v] of Object.entries({ ...ipf, ref, reactive, computed, onMounted, onBeforeUnmount, watch, defineAsyncComponent, useSort, sortRows })) vi.stubGlobal(k, v)
  vi.stubGlobal('definePageMeta', () => {})
  vi.stubGlobal('useToast', () => ({ showToast: () => {} }))
  vi.stubGlobal('useAuth', () => ({ isAdmin: ref(true), isViewer: ref(false) }))
  vi.stubGlobal('useRoute', () => route)
  vi.stubGlobal('useRouter', () => ({ replace: (x: any) => { if (x.query) route.query = clean(x.query) } }))
  vi.stubGlobal('useRuntimeConfig', () => ({ public: { apiBase: '' } }))
  vi.stubGlobal('useV2ExportName', () => () => '待納管')
  vi.stubGlobal('useTableExport', () => ({ exportTable: (_n: string, head: string[], body: any[][]) => { exported.push({ head, body }) }, busy: ref(false) }))
  vi.stubGlobal('useGuardedFetch', () => ({ guardedFetch: async () => ({}) }))
  vi.stubGlobal('useApi', () => ({ apiFetch: async (url: string) => (url === '/api/v2/onboard/pending' ? JSON.parse(JSON.stringify(PENDING)) : {}) }))
})

const Pass = defineComponent({ setup(_, { slots }) { return () => h('div', slots.default?.()) } })
const Page = defineComponent({ props: ['modelValue', 'tabs', 'width'], setup(_, { slots }) { return () => h('div', [slots.title?.(), slots.conclusion?.(), slots.tab?.()]) } })
const Link = defineComponent({ props: ['to'], setup(p, { slots, attrs }) { return () => h('a', { ...attrs, href: typeof p.to === 'string' ? p.to : JSON.stringify(p.to) }, slots.default?.()) } })

async function open() {
  const Onboard = (await import('../pages/v2/onboard.vue')).default
  const w = mount(defineComponent({ setup: () => () => h(Suspense, null, { default: () => h(Onboard) }) }),
    { global: { components: { V2Table: Table, SortTh, V2Page: Page, NuxtLink: Link }, stubs: { ClientOnly: Pass, InfoNote: true, V2BizLinks: true, V2OcpTag: true } } })
  await flushPromises(); await flushPromises()
  return w
}
const rows = (w: any) => w.findAll('tbody tr[data-r]')
const sel = (w: any, label: string) => w.find(`select[aria-label="${label}"]`)
const chip = (w: any, t: string) => w.findAll('button.chip').find((b: any) => b.text().startsWith(t))!
const btn = (w: any, t: string) => w.findAll('button').find((b: any) => b.text().startsWith(t))!

describe('X23 篩選寫進網址', () => {
  it('選了環境／埠／機房／等級就進網址；照網址重開得到同樣筆數；清除一次全清', async () => {
    const w = await open()
    await chip(w, '正式').trigger('click')
    await sel(w, '開放埠').setValue('3389')
    await sel(w, '機房').setValue('R2')
    await sel(w, '等級').setValue('L2')
    expect(route.query).toMatchObject({ tab: 'pending', env: '正式', port: '3389', room: 'R2', level: 'L2' })
    const n = RESULTS.filter(r => r.environment === '正式' && r.room === 'R2' && r.biz_level === 'L2' && r.open_ports.includes('3389')).length
    expect(rows(w).length).toBe(n)
    // 站內連結沒帶參數（切頁籤等）：畫面的篩選留著、網址補回來
    route.query = { tab: 'pending' }; await flushPromises()
    expect(route.query).toMatchObject({ env: '正式', port: '3389', room: 'R2', level: 'L2' })
    expect(rows(w).length).toBe(n)
    w.unmount()
    const w2 = await open()      // route.query 沒動＝重新整理／分享連結
    expect(rows(w2).length).toBe(n)
    await btn(w2, '清除篩選').trigger('click')
    expect(route.query).toEqual({ tab: 'pending' })
    expect(rows(w2).length).toBeGreaterThan(n)
  })
})


describe('X25 待納管分頁', () => {
  it('一頁 100 筆；翻到第 3 頁、排序、匯出都是全部；勾選跨頁保留；表頭取消勾選＝全清', async () => {
    const w = await open()
    expect(rows(w).length).toBe(100)
    expect(w.find('.pager').text()).toContain(`第 1／3 頁・共 ${N} 筆`)
    await rows(w)[0].find('input[type="checkbox"]').setValue(true)
    await btn(w, '»').trigger('click')
    expect(rows(w).length).toBe(50)
    await rows(w)[0].find('input[type="checkbox"]').setValue(true)
    expect(w.find('[data-test="pend-ssh"]').text()).toContain('（2）')
    // 排序作用在全部：按主機名稱反向，第 1 頁第一列是最後一台
    const th = () => w.findAll('thead th').find((x: any) => x.text().startsWith('主機名稱'))!
    await th().trigger('click'); await th().trigger('click')
    expect(rows(w)[0].text()).toContain('h250')
    await w.find('[data-test="export"]').trigger('click'); await flushPromises()
    expect(exported[0].body.length).toBe(N)
    // 搜尋只用頁面自己的欄位（表格不可以自己篩掉列、送出集合卻沒跟著篩）；h007 原本在第 1 頁以外的排序位置
    expect(w.find('.qbox').exists()).toBe(false)
    await w.find('input[aria-label="IP／網段／名稱"]').setValue('h007')
    expect(rows(w).length).toBe(1)
    await w.find('input[aria-label="IP／網段／名稱"]').setValue('')
    expect(w.find('[data-test="pend-ssh"]').text()).toContain('（0）')     // 搜尋時看不到的勾選已拿掉，清掉條件不復活
    const head = () => w.find('thead input[type="checkbox"]')
    await head().setValue(true)
    expect(w.find('[data-test="pend-ssh"]').text()).toContain('（100）')
    await head().setValue(false)
    expect(w.find('[data-test="pend-ssh"]').text()).toContain('（0）')
    // 工具列的「已勾 N 台／全部取消」：別頁勾的也算得到、清得掉
    await rows(w)[0].find('input[type="checkbox"]').setValue(true)
    await btn(w, '»').trigger('click')
    expect(w.find('[data-test="pend-picked"]').text()).toContain('已勾 1 台')
    await w.find('[data-test="pend-picked-clear"]').trigger('click')
    expect(w.find('[data-test="pend-picked"]').exists()).toBe(false)
  })
})
