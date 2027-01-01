// W-U138：共用表格一格一行（單行截斷＋title）、欄寬可拖拉並記在這台瀏覽器、可還原、允許折行要明確宣告、匯出一律全文。
// 例子一律 10.99.x，不放真實主機名。
import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { enableAutoUnmount, flushPromises, mount } from '@vue/test-utils'
import { computed, nextTick, ref, watch } from 'vue'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { sortRows, useSort } from '../composables/useSort'
import V2Table from '../components/v2/Table.vue'

enableAutoUnmount(afterEach)
const exported: any[] = []
beforeEach(() => {
  localStorage.clear()
  exported.length = 0
  for (const [k, v] of Object.entries({ ref, computed, watch, useSort, sortRows })) vi.stubGlobal(k, v)
  vi.stubGlobal('useTableExport', () => ({ exportTable: async (...a: any[]) => { exported.push(a) }, busy: ref(false) }))
  vi.stubGlobal('useToast', () => ({ showToast: () => {} }))
  vi.stubGlobal('useV2ExportName', () => () => 'x')
  vi.stubGlobal('useAuth', () => ({ isViewer: ref(false) }))
})
afterEach(() => { vi.unstubAllGlobals() })

const LONG = '這是一段很長的說明文字'.repeat(12)
const rows = [{ key: 'a', ip: '10.99.0.1', name: 'host-a', note: LONG }, { key: 'b', ip: '10.99.0.2', name: 'host-b', note: '' }]
const cols = [{ k: 'ip', label: 'IP', mono: true }, { k: 'name', label: '主機名稱' }, { k: 'note', label: '說明' }]
const stubs = { SortTh: { template: '<th><slot /></th>' }, InfoNote: { template: '<i />' }, NuxtLink: { template: '<a><slot /></a>' } }
const make = (props: Record<string, any> = {}, slots: Record<string, any> = {}) => mount(V2Table, { props: { rows, cols, prefix: 'Z', ...props }, slots, global: { stubs } })
const src = readFileSync(resolve(__dirname, '../components/v2/Table.vue'), 'utf8')
const cssRule = (sel: string) => { const m = src.match(new RegExp(`${sel.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')}\\s*\\{([^}]*)\\}`)); return m ? m[1] : '' }

describe('單行截斷（樣式）', () => {
  it('一般格：不折行、超出用「…」、不撐開表格', () => {
    const r = cssRule('.t td')
    expect(r).toContain('white-space: nowrap')
    expect(r).toContain('text-overflow: ellipsis')
    expect(r).toContain('overflow: hidden')
    expect(cssRule('.t')).toContain('table-layout: fixed')
  })
  it('明確宣告 wrap 的格才折行（保留舊的折行行為）', () => {
    expect(cssRule('.t td.wrap')).toContain('white-space: pre-line')
  })
  it('表格比版面寬就在表格內橫向捲動，不撐破整頁', () => {
    expect(cssRule('.tw')).toContain('overflow-x: auto')
  })
})

describe('title（截斷的格看得到全文）', () => {
  it('每個有內容的格 title＝完整文字；空值（—）不放 title', () => {
    const w = make()
    const tds = w.findAll('tbody tr[data-r]')[0].findAll('td')
    expect(tds[3].attributes('title')).toBe(LONG)
    expect(tds[1].attributes('title')).toBe('10.99.0.1')
    const empty = w.findAll('tbody tr[data-r]')[1].findAll('td')[3]
    expect(empty.attributes('title')).toBeUndefined()
  })
  it('用 text() 轉過的畫面文字，title 也是畫面文字', () => {
    const w = make({ cols: [{ k: 'ip', label: 'IP', text: (r: any) => `位址 ${r.ip}` }] })
    expect(w.find('tbody td:nth-child(2)').attributes('title')).toBe('位址 10.99.0.1')
  })
  it('標題列也有 title（欄名被拉窄時看得到）', () => {
    const w = mount(V2Table, { props: { rows, cols }, global: { stubs: { ...stubs, SortTh: { template: '<th><slot /></th>' } } } })
    expect(w.find('thead th:nth-child(3) .rz').attributes('aria-label')).toContain('主機名稱')
  })
})

describe('允許折行要明確宣告', () => {
  it('預設每格都不折行', () => {
    const w = make()
    expect(w.findAll('td.wrap').length).toBe(0)
  })
  it('欄位宣告 wrap:true 才折行；brief 欄收起來是單行（短句＋⋯），點「⋯」展開才折行', async () => {
    const w = make({ cols: [{ k: 'ip', label: 'IP' }, { k: 'note', label: '說明', wrap: true }, { k: 'name', label: '名', brief: () => 'h' }] })
    const tds = w.findAll('tbody tr[data-r]')[0].findAll('td')
    expect(tds[1].classes()).not.toContain('wrap')
    expect(tds[2].classes()).toContain('wrap')
    expect(tds[3].classes()).not.toContain('wrap')
    expect(tds[3].find('.cut').text()).toBe('h')
    await tds[3].find('button.more').trigger('click')
    expect(w.findAll('tbody tr[data-r]')[0].findAll('td')[3].classes()).toContain('wrap')
  })
  it('有具名插槽又沒給 w 的欄維持折行（wrap）；給了 w 不加 wrap', () => {
    const slot = { 'cell-name': '<button>操作</button>' }
    const a = make({}, slot)
    expect(a.findAll('tbody tr[data-r]')[0].findAll('td')[2].classes()).toContain('wrap')
    const b = make({ cols: [{ k: 'ip', label: 'IP' }, { k: 'name', label: '主機名稱', w: 200 }] }, slot)
    expect(b.findAll('tbody tr[data-r]')[0].findAll('td')[2].classes()).not.toContain('wrap')
  })
})

describe('W-FIX-B：可操作的格子不可以被單行截斷裁到點不到', () => {
  it('具名插槽格（按鈕／下拉／輸入框）不論有沒有給 w 都帶 slot，一般格不帶', () => {
    const slot = { 'cell-name': '<button>重新納管</button><button>取消納管</button>' }
    for (const extra of [{}, { w: 60 }, { w: 400 }]) {
      const w = make({ cols: [{ k: 'ip', label: 'IP' }, { k: 'name', label: '操作', ...extra }] }, slot)
      const tds = w.findAll('tbody tr[data-r]')[0].findAll('td')
      expect(tds[2].classes()).toContain('slot')
      expect(tds[2].findAll('button').length).toBe(2)
      expect(tds[1].classes()).not.toContain('slot')
    }
  })
  it('slot 格的樣式：可換行、不隱藏超出、不加「…」（樣式表裡 .t td.slot 蓋過一般格的單行截斷）', () => {
    const r = cssRule('.t td.slot')
    expect(r).toContain('white-space: normal')
    expect(r).toContain('overflow: visible')
    expect(r).not.toContain('ellipsis')
    expect(r).not.toContain('hidden')
    // 要排在一般格規則之後（同時符合時後面的贏）
    expect(src.indexOf('.t td.slot')).toBeGreaterThan(src.indexOf('.t td {'))
  })
  it('具名插槽＋等寬字的格：長字串在格內換行（overflow-wrap），不畫到隔壁欄；沒有插槽的等寬字欄仍單行截斷', () => {
    const slotRule = cssRule('.t td.slot')
    expect(slotRule).toContain('white-space: normal')
    expect(slotRule).toContain('overflow-wrap: anywhere')
    expect(slotRule).not.toContain('hidden')
    // 守門：.t td.mono 的 nowrap 不能排在 .t td.slot 之後蓋掉換行（同權重，後面的贏）
    expect(src.indexOf('.t td.mono')).toBeGreaterThan(-1)
    for (const m of src.matchAll(/\.t td\.mono[^{]*\{/g)) expect(m.index!).toBeLessThan(src.indexOf('.t td.slot'))
    // 一般等寬字欄（位址、時間）：沒有 slot 類別，沿用 .t td 的單行截斷＋title
    const w = make({ cols: [{ k: 'ip', label: 'IP', mono: true }, { k: 'name', label: 'MAC', mono: true }] }, { 'cell-name': '<span>AA:BB:CC</span>' })
    const tds = w.findAll('tbody tr[data-r]')[0].findAll('td')
    expect(tds[1].classes()).toContain('mono'); expect(tds[1].classes()).not.toContain('slot')
    expect(tds[2].classes()).toEqual(expect.arrayContaining(['mono', 'slot']))
    expect(cssRule('.t td.mono')).toContain('nowrap')
    expect(cssRule('.t td')).toContain('text-overflow: ellipsis')
  })
  it('一般格的連結（link）仍是單行：畫面上看得到的那一段本身就是連結，點得到', () => {
    const w = make({ cols: [{ k: 'name', label: '主機名稱', link: (r: any) => `/x/${r.key}` }] })
    const td = w.findAll('tbody tr[data-r]')[0].findAll('td')[1]
    expect(td.find('a').exists()).toBe(true)
    expect(td.classes()).not.toContain('slot')
  })
})

describe('欄寬：預設、拖拉、記憶、還原', () => {
  const widthsOf = (w: any) => w.findAll('col[data-col]').map((c: any) => parseInt(c.attributes('style').match(/width:\s*(\d+)px/)![1], 10))
  it('每欄有寬度；欄位給 w 就用 w', () => {
    const w = make({ cols: [{ k: 'ip', label: 'IP', w: 123 }, { k: 'name', label: '主機名稱' }] })
    const ws = widthsOf(w)
    expect(ws[0]).toBe(123)
    expect(ws[1]).toBeGreaterThanOrEqual(48)
  })
  it('拖拉把手：寬度跟著滑鼠變、放開後記在 localStorage（鍵含頁面路徑＋表格代號）', async () => {
    const w = make()
    const before = widthsOf(w)[1]
    await w.findAll('.rz')[1].trigger('mousedown', { clientX: 100 })
    window.dispatchEvent(new MouseEvent('mousemove', { clientX: 160 }))
    window.dispatchEvent(new MouseEvent('mouseup', { clientX: 160 }))
    await nextTick()
    expect(widthsOf(w)[1]).toBe(before + 60)
    const keys = Object.keys(localStorage).filter(k => k.startsWith('webit3.tw:'))
    expect(keys.length).toBe(1)
    expect(keys[0]).toContain(location.pathname)
    expect(keys[0]).toContain('Z')
    expect(JSON.parse(localStorage.getItem(keys[0])!)).toEqual({ name: before + 60 })
  })
  it('重新開同一張表：拖過的寬度還在', async () => {
    localStorage.setItem(`webit3.tw:${location.pathname}|Z`, JSON.stringify({ name: 345 }))
    const w = make()
    await flushPromises()
    expect(widthsOf(w)[1]).toBe(345)
  })
  it('不同表格代號不互相影響', async () => {
    localStorage.setItem(`webit3.tw:${location.pathname}|Z`, JSON.stringify({ name: 345 }))
    const w = make({ prefix: 'Y' })
    await flushPromises()
    expect(widthsOf(w)[1]).not.toBe(345)
    const t = make({ tableId: 'Z' })
    await flushPromises()
    expect(widthsOf(t)[1]).toBe(345)
  })
  it('壞掉或超出範圍的記憶一律忽略（用預設寬度）', async () => {
    localStorage.setItem(`webit3.tw:${location.pathname}|Z`, '{壞掉')
    const w = make()
    await flushPromises()
    expect(widthsOf(w)[1]).toBeGreaterThanOrEqual(48)
    localStorage.setItem(`webit3.tw:${location.pathname}|Z`, JSON.stringify({ name: 99999 }))
    const x = make()
    await flushPromises()
    expect(widthsOf(x)[1]).toBeLessThanOrEqual(1200)
  })
  it('「還原欄寬」：有拉過才出現；按了清掉記憶、回預設', async () => {
    const w = make()
    expect(w.find('[data-test="reset-widths"]').exists()).toBe(false)
    localStorage.setItem(`webit3.tw:${location.pathname}|Z`, JSON.stringify({ name: 345 }))
    const v = make()
    await flushPromises()
    expect(widthsOf(v)[1]).toBe(345)
    await v.find('[data-test="reset-widths"]').trigger('click')
    expect(widthsOf(v)[1]).not.toBe(345)
    expect(localStorage.getItem(`webit3.tw:${location.pathname}|Z`)).toBeNull()
    expect(v.find('[data-test="reset-widths"]').exists()).toBe(false)
  })
  it('鍵盤也能調：把手按右鍵 +16、左鍵 −16，並記下來；按兩下還原那一欄', async () => {
    const w = make()
    const b = widthsOf(w)[1]
    await w.findAll('.rz')[1].trigger('keydown', { key: 'ArrowRight' })
    expect(widthsOf(w)[1]).toBe(b + 16)
    await w.findAll('.rz')[1].trigger('keydown', { key: 'ArrowLeft' })
    await w.findAll('.rz')[1].trigger('keydown', { key: 'ArrowLeft' })
    expect(widthsOf(w)[1]).toBe(b - 16)
    expect(localStorage.getItem(`webit3.tw:${location.pathname}|Z`)).toContain('name')
    await w.findAll('.rz')[1].trigger('dblclick')
    expect(widthsOf(w)[1]).toBe(b)
  })
  it('把手有無障礙名稱與角色', () => {
    const h = make().find('.rz')
    expect(h.attributes('role')).toBe('separator')
    expect(h.attributes('tabindex')).toBe('0')
    expect(h.attributes('aria-label')).toContain('欄寬')
  })
})

describe('一進來就帶搜尋字（?q=）', () => {
  it('第一次畫就帶 initialQ 不會掛掉，而且已經篩過（主機名、位址都比對得到）', () => {
    const a = make({ initialQ: 'host-b', search: true })
    expect(a.findAll('tbody tr[data-r]').length).toBe(1)
    const b = make({ initialQ: '10.99.0.1', search: true })
    expect(b.findAll('tbody tr[data-r]').length).toBe(1)
  })
})

describe('匯出不受截斷影響', () => {
  it('匯出的是全文（畫面截斷、檔案不截）', async () => {
    const w = make()
    await w.find('[data-test="export"]').trigger('click')
    await flushPromises()
    expect(exported.length).toBe(1)
    const [, head, body] = exported[0]
    expect(head).toEqual(['項次', 'IP', '主機名稱', '說明'])
    expect(body[0][3]).toBe(LONG)
    expect(body[0][3].length).toBeGreaterThan(100)
  })
})
