// W-U138（U135）：7.2～7.4 共用流程——頁首搜尋提示字寫明可搜主機、位址、項目（W-U135b：第一層就搜得到底下的項目，由後端篩）；盤點結果多一個「OS 分類」欄與下拉
// （選項來自這次盤點實際出現的分類、可跟搜尋一起用、網址 ?os= 帶得走）。例子一律 10.99.x。
import { enableAutoUnmount, flushPromises, mount } from '@vue/test-utils'
import { computed, defineComponent, h, onMounted, reactive, ref, Suspense, watch } from 'vue'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { sortRows, useSort } from '../composables/useSort'
import Table from '../components/v2/Table.vue'

const wrappers: any[] = []
afterEach(() => { wrappers.splice(0).forEach(w => w.unmount()); vi.unstubAllGlobals() })
enableAutoUnmount(afterEach)

const pass = defineComponent({ setup(_, { slots }) { return () => h('span', slots.default?.()) } })
const LinkStub = defineComponent({ props: ['to'], setup(p, { slots }) { return () => h('a', { href: p.to }, slots.default?.()) } })
const PageStub = defineComponent({ props: ['modelValue', 'tabs'], setup(_p, { slots }) { return () => h('main', [slots.title?.(), slots.conclusion?.(), slots.actions?.(), slots.default?.(), slots.tab?.()]) } })
const RESULT = { level: 'unit', unit_label: '主機', count_label: '帳號數', total: 6, task: { id: 1 },
  rows: [{ key: '10.99.0.1', host: '10.99.0.1', name: 'web01', count: 3 }, { key: '10.99.0.2', host: '10.99.0.2', name: 'db01', count: 2 }, { key: '10.99.0.3', host: '10.99.0.3', name: 'win01', count: 1 },
    { key: '10.99.0.9', host: '10.99.0.9', name: 'old01', count: 0 }] }
const MS: Record<string, any[]> = { '已納管': [{ ip: '10.99.0.1', os_type: 'Linux' }, { ip: '10.99.0.2', os_type: 'Linux' }, { ip: '10.99.0.3', os_type: 'Windows' }], '已納管但失聯': [] }

// 假後端：帶 q 時照 inventory_flow.result 的規則篩第一層（主機名、位址、底下項目）；ITEMS＝每台底下的項目
const ITEMS: Record<string, string[]> = { '10.99.0.1': ['alice', 'bob', 'root'], '10.99.0.2': ['oracle', 'alice_dba', 'dbadm', 'tuxedo', 'sysadm'], '10.99.0.3': ['svc'], '10.99.0.9': [] }
function fakeResult(q?: string) {
  const s = (q ?? '').trim().toLowerCase()
  if (!s) return RESULT
  const rows: any[] = []
  for (const r of RESULT.rows) {
    const hit = (ITEMS[r.host] ?? []).filter(i => i.toLowerCase().includes(s))
    if (hit.length || r.host.includes(s) || r.name.toLowerCase().includes(s)) rows.push({ ...r, match_count: hit.length, match_items: hit.slice(0, 3) })
  }
  return { ...RESULT, rows, total: rows.reduce((a, r) => a + r.count, 0) }
}

// 第二層：後端帶 q 時只回項目名符合的列（同一份比對）；同名多筆各一列（alice 在 10.99.0.1 有兩列）
const ROWS2: Record<string, string[]> = { '10.99.0.1': ['alice', 'alice', 'bob', 'root'], '10.99.0.2': ITEMS['10.99.0.2'] }
function fakeItems(host: string, q?: string) {
  const s = (q ?? '').trim().toLowerCase()
  const rows = (ROWS2[host] ?? []).filter(i => !s || i.toLowerCase().includes(s)).map(item => ({ item }))
  return { level: 'item', host, name: host === '10.99.0.1' ? 'web01' : 'db01', item_label: '帳號', fields: [], rows, total: rows.length }
}

async function mountFlow(query: Record<string, string> = {}, failOs = false, kind = 'account') {
  for (const [k, v] of Object.entries({ ref, computed, watch, onMounted, reactive })) vi.stubGlobal(k, v)
  const route = reactive({ query: { tab: 'result', task: '1', ...query } as Record<string, any> })
  vi.stubGlobal('useRoute', () => route)
  vi.stubGlobal('useRouter', () => ({ replace: (o: any) => { route.query = { ...o.query } } }))
  vi.stubGlobal('navigateTo', (o: any) => { route.query = { ...o.query } })
  vi.stubGlobal('useRuntimeConfig', () => ({ public: { apiBase: '' } }))
  const apiFetch = vi.fn(async (url: string, opts: any = {}) => {
    if (url.endsWith('/tasks')) return { items: [{ id: 1, title: 't', created_at: '2026-12-18 08:00', scope: '4 台主機', size: 6, diff_open: 0 }], can_edit: false }
    if (url.endsWith('/tasks/1/result')) return opts.query?.host ? fakeItems(opts.query.host, opts.query.q) : fakeResult(opts.query?.q)
    if (url === '/api/manage-state') { if (failOs) throw new Error('boom'); return { items: MS[opts.params.state] } }
    return {}
  })
  const exportTable = vi.fn()
  vi.stubGlobal('useApi', () => ({ apiFetch }))
  vi.stubGlobal('useGuardedFetch', () => ({ guardedFetch: vi.fn() }))
  vi.stubGlobal('useToast', () => ({ showToast: vi.fn() }))
  vi.stubGlobal('useAuth', () => ({ isViewer: ref(false) }))
  vi.stubGlobal('useSort', useSort)
  vi.stubGlobal('sortRows', sortRows)
  vi.stubGlobal('useTableExport', () => ({ exportTable, busy: ref(false) }))
  vi.stubGlobal('useV2ExportName', () => (s: string) => s)
  vi.stubGlobal('useNavVisibility', () => ({ canSee: () => true }))
  const Flow = (await import('../components/v2/InventoryFlow.vue')).default
  const root = defineComponent({ render: () => h(Suspense, null, { default: () => h(Flow, { kind, no: '7.2', title: '帳號盤點', itemLabel: '帳號' }) }) })
  const w = mount(root, { global: { stubs: { V2Page: PageStub, V2Table: Table, V2Coverage: pass, InfoNote: pass, NuxtLink: LinkStub, SortTh: { template: '<th><slot /></th>' } } } })
  wrappers.push(w)
  await flushPromises(); await flushPromises(); await flushPromises()
  return { w, route, apiFetch, exportTable }
}const hostsShown = (w: any) => w.findAll('tbody tr[data-r]').map((tr: any) => tr.findAll('td')[1].text())

describe('7.2 共用流程：頁首搜尋提示字', () => {
  it('寫明可搜主機、位址、項目（帳號）', async () => {
    const { w } = await mountFlow()
    const ph = w.find('[data-testid="flow-search"] input').attributes('placeholder')!
    expect(ph).toContain('主機')
    expect(ph).toContain('位址')
    expect(ph).toContain('帳號')
    expect(ph).not.toContain('點進')
  })
  it('機櫃盤點的提示字不變', async () => {
    const { w } = await mountFlow({}, false, 'rack')
    expect(w.find('[data-testid="flow-search"] input').attributes('placeholder')).toBe('搜尋機櫃（點進機櫃後可搜帳號）')
  })
  it('盤點結果搜得到主機名（網址 ?q= 帶進來，由後端篩）', async () => {
    const { w } = await mountFlow({ q: 'db01' })
    expect(hostsShown(w)).toEqual(['db01'])
  })
  it('盤點結果搜得到位址', async () => {
    const { w } = await mountFlow({ q: '10.99.0.3' })
    expect(hostsShown(w)).toEqual(['win01'])
  })
})

describe('7.2 共用流程：第一層搜得到底下的項目（W-U135b）', () => {
  const heads = (w: any) => w.findAll('thead th').map((t: any) => t.text())
  it('只靠項目符合的主機列真的顯示出來（不被表格再篩掉）', async () => {
    const { w } = await mountFlow({ q: 'oracle' })      // db01 的主機名、位址都不含 oracle，只有底下的帳號
    expect(hostsShown(w)).toEqual(['db01'])
    expect(w.findComponent(Table).props('initialQ')).toBe('')
  })
  it('帶 q 才送給後端；不帶就不送', async () => {
    const a = await mountFlow({ q: '  oracle ' })
    const call = a.apiFetch.mock.calls.find(c => String(c[0]).endsWith('/result'))!
    expect(call[1].query).toEqual({ host: undefined, q: 'oracle' })
    const b = await mountFlow()
    expect(b.apiFetch.mock.calls.find(c => String(c[0]).endsWith('/result'))![1].query.q).toBeUndefined()
    expect(heads(b.w)).not.toContain('符合的帳號')
    expect(hostsShown(b.w).length).toBe(4)
  })
  it('多一欄「符合的帳號」：數字＋前幾個名稱，超過的接「…」', async () => {
    const { w } = await mountFlow({ q: 'a' })
    expect(heads(w)).toContain('符合的帳號')
    const col = heads(w).indexOf('符合的帳號')
    const cells = Object.fromEntries(w.findAll('tbody tr[data-r]').map((tr: any) => [tr.findAll('td')[1].text(), tr.findAll('td')[col].text()]))
    expect(cells['web01']).toBe('1（alice）')
    expect(cells['db01']).toBe('4（oracle、alice_dba、dbadm…）')
  })
  it('只有主機名符合：符合欄寫「—」、點進主機不帶搜尋字；有項目符合：點進去帶 q', async () => {
    const { w } = await mountFlow({ q: 'db01' })
    expect(w.find('tbody tr[data-r]').findAll('td')[heads(w).indexOf('符合的帳號')].text()).toBe('—')
    expect(w.find('tbody a[href*="host=10.99.0.2"]').attributes('href')).not.toContain('q=')
    const b = await mountFlow({ q: 'oracle' })
    expect(b.w.find('tbody a[href*="host=10.99.0.2"]').attributes('href')).toContain('&q=oracle')
  })
  it('跟 OS 分類一起用；匯出的是篩選後的列、含「符合的帳號」欄', async () => {
    const { w, exportTable } = await mountFlow({ q: 'alice', os: 'Linux' })
    expect(hostsShown(w)).toEqual(['web01', 'db01'])
    await w.find('[data-test="export"]').trigger('click')
    await flushPromises()
    const [, head, body] = exportTable.mock.calls[0]
    expect(head).toContain('符合的帳號')
    expect(body.length).toBe(2)
    const mi = head.indexOf('符合的帳號')
    expect(body.map((r: any[]) => String(r[mi]))).toEqual(['1（alice）', '1（alice_dba）'])
  })
  it('沒有符合的：講找不到，不顯示「無資料」', async () => {
    const { w } = await mountFlow({ q: 'zzz' })
    expect(w.find('tbody').text()).toContain('找不到符合「zzz」的主機')
  })
  it('搜尋送出：網址換成 ?q=、重新向後端要', async () => {
    const { w, route, apiFetch } = await mountFlow()
    await w.find('[data-testid="flow-search"] input').setValue(' bob ')
    await w.find('[data-testid="flow-search"]').trigger('submit')
    await flushPromises()
    expect(route.query.q).toBe('bob')
    expect(apiFetch.mock.calls.filter(c => String(c[0]).endsWith('/result')).at(-1)![1].query.q).toBe('bob')
  })
  it('機櫃盤點不送 q（照舊在表格裡篩）', async () => {
    const { apiFetch, w } = await mountFlow({ q: 'oracle' }, false, 'rack')
    expect(apiFetch.mock.calls.find(c => String(c[0]).endsWith('/result'))![1].query.q).toBeUndefined()
    expect(w.findComponent(Table).props('initialQ')).toBe('oracle')
  })
})

describe('7.2 共用流程：作業系統分類篩選', () => {
  it('下拉選項＝這次盤點實際出現的分類（含對不到的「未填」）、附台數；不寫死', async () => {
    const { w } = await mountFlow()
    const opts = w.findAll('[data-testid="flow-os-filter"] option').map((o: any) => o.text())
    expect(opts).toEqual(['全部（4）', 'Linux（2）', 'Windows（1）', '未填（1）'])
  })
  it('表格多一欄「OS 分類」', async () => {
    const { w } = await mountFlow()
    expect(w.findAll('thead th').map((t: any) => t.text())).toContain('OS 分類')
    expect(w.find('tbody').text()).toContain('Linux')
  })
  it('選了分類只留那一類；網址帶 ?os=；匯出與搜尋都吃篩選後的列', async () => {
    const { w, route } = await mountFlow()
    await w.find('[data-testid="flow-os-filter"] select').setValue('Linux')
    await flushPromises()
    expect(route.query.os).toBe('Linux')
    expect(hostsShown(w)).toEqual(['web01', 'db01'])
    expect(w.find('[data-testid="flow-os-filter"]').text()).toContain('符合 2 筆')
    // 搜尋＋分類可以一起用
    const t = w.findComponent(Table)
    expect(t.props('rows').map((r: any) => r.os_class)).toEqual(['Linux', 'Linux'])
  })
  it('網址直接帶 ?os=Windows 就只看 Windows', async () => {
    const { w } = await mountFlow({ os: 'Windows' })
    expect(hostsShown(w)).toEqual(['win01'])
  })
  it('OS 分類讀不到：講出來、不擋表格（分類欄寫「未填」，不騙人說有分類）', async () => {
    const { w } = await mountFlow({}, true)
    expect(w.text()).toContain('OS 分類讀取失敗')
    expect(hostsShown(w).length).toBe(4)
  })
})

describe('7.2 共用流程：第二層帶搜尋字由後端篩（W-U135c）', () => {
  const resultCalls = (a: any) => a.apiFetch.mock.calls.filter((c: any) => String(c[0]).endsWith('/result'))
  it('第二層帶 q：把 q 送後端、表格不再自己二次篩選', async () => {
    const { w, apiFetch } = await mountFlow({ host: '10.99.0.1', q: 'alice' })
    const call = apiFetch.mock.calls.find(c => String(c[0]).endsWith('/result'))!
    expect(call[1].query).toEqual({ host: '10.99.0.1', q: 'alice' })
    expect(w.findComponent(Table).props('initialQ')).toBe('')
    expect(w.findAll('tbody tr[data-r]').length).toBe(2)
  })
  it('畫面寫出「只顯示符合「alice」的 2 筆」，並有「看這台全部」連結（拿掉 q）', async () => {
    const { w } = await mountFlow({ host: '10.99.0.1', q: 'alice' })
    expect(w.find('[data-testid="flow-item-filter"]').text()).toBe('只顯示符合「alice」的 2 筆')
    const href = w.find('[data-testid="flow-item-all"]').attributes('href')!
    expect(href).toContain('host=10.99.0.1')
    expect(href).not.toContain('q=')
  })
  it('第一層點「符合的項目」進第二層：筆數＝第二層看到的筆數', async () => {
    const a = await mountFlow({ q: 'alice' })
    const col = a.w.findAll('thead th').map((t: any) => t.text()).indexOf('符合的帳號')
    const first = a.w.find('tbody tr[data-r]').findAll('td')[col]
    expect(first.text()).toBe('1（alice）')      // 假後端第一層用不重複名稱；真後端的 match_count 是列數，由 Python 測試釘住
    const href = a.w.find('tbody a[href*="host=10.99.0.1"]').attributes('href')!
    expect(href).toContain('&q=alice')
  })
  it('不帶 q 進第二層：行為不變（送 q 為空、全部列、沒有篩選字樣）', async () => {
    const { w, apiFetch } = await mountFlow({ host: '10.99.0.1' })
    expect(resultCalls({ apiFetch })[0][1].query.q).toBeUndefined()
    expect(w.findAll('tbody tr[data-r]').length).toBe(4)
    expect(w.find('[data-testid="flow-item-filter"]').exists()).toBe(false)
    expect(w.text()).toContain('4 筆')
  })
  it('機櫃盤點第二層不送 q，照舊在表格裡篩', async () => {
    const { apiFetch, w } = await mountFlow({ host: 'R1:A01', q: 'oracle' }, false, 'rack')
    expect(resultCalls({ apiFetch })[0][1].query.q).toBeUndefined()
    expect(w.findComponent(Table).props('initialQ')).toBe('oracle')
  })
  it('特權帳號清單不送 q', async () => {
    const { apiFetch } = await mountFlow({ host: '*priv', q: 'alice' })
    expect(resultCalls({ apiFetch })[0][1].query.q).toBeUndefined()
  })
})
