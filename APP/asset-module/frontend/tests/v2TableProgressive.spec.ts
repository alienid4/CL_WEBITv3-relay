// W-U118：共用表格 progressive（分批畫）——先畫第一批、其餘用計時器一批批補上，最後列數、內容、勾選跟一次畫完一模一樣；
// 沒給 progressive 的表格行為不變（一次畫完）。全假資料（10.99.x）。
import { enableAutoUnmount, flushPromises, mount } from '@vue/test-utils'
import { computed, nextTick, ref, watch } from 'vue'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { sortRows, useSort } from '../composables/useSort'
import V2Table from '../components/v2/Table.vue'

enableAutoUnmount(afterEach)
beforeEach(() => {
  vi.useFakeTimers()
  for (const [k, v] of Object.entries({ ref, computed, watch, useSort, sortRows })) vi.stubGlobal(k, v)
  vi.stubGlobal('useTableExport', () => ({ exportTable: () => {}, busy: ref(false) }))
  vi.stubGlobal('useToast', () => ({ showToast: () => {} }))
  vi.stubGlobal('useV2ExportName', () => ref('x'))
  vi.stubGlobal('useAuth', () => ({ isViewer: ref(false) }))
})
afterEach(() => { vi.useRealTimers(); vi.unstubAllGlobals() })

const rows = Array.from({ length: 23 }, (_, i) => ({ key: `k${i}`, ip: `10.99.9.${i + 1}`, name: `h${String(i).padStart(2, '0')}` }))
const cols = [{ k: 'ip', label: 'IP' }, { k: 'name', label: '名稱' }]
const stubs = { SortTh: { template: '<th><slot /></th>' }, InfoNote: { template: '<i />' }, NuxtLink: { template: '<a><slot /></a>' } }
const bodyRows = (w: any) => w.findAll('tbody tr[data-r]')
const texts = (w: any) => bodyRows(w).map((tr: any) => tr.text())

async function drainTimers() { for (let i = 0; i < 20; i++) { vi.runOnlyPendingTimers(); await nextTick() } await flushPromises() }

describe('V2Table progressive（W-U118）', () => {
  it('先只畫第一批，計時器跑完後全部畫出，內容與一次畫完相同', async () => {
    const all = mount(V2Table, { props: { rows, cols, max: 1000 }, global: { stubs } })
    const prog = mount(V2Table, { props: { rows, cols, max: 1000, progressive: 5 }, global: { stubs } })
    await nextTick()
    expect(bodyRows(prog).length).toBe(5)
    await drainTimers()
    expect(bodyRows(prog).length).toBe(rows.length)
    expect(texts(prog)).toEqual(texts(all))
  })

  it('沒給 progressive：一次畫完（原行為）', async () => {
    const w = mount(V2Table, { props: { rows, cols, max: 1000 }, global: { stubs } })
    await nextTick()
    expect(bodyRows(w).length).toBe(rows.length)
  })

  it('資料換掉後重新從第一批開始，最後是新資料的全部列（不殘留舊列）', async () => {
    const w = mount(V2Table, { props: { rows, cols, max: 1000, progressive: 5 }, global: { stubs } })
    await drainTimers()
    const next = rows.slice(0, 12).map(r => ({ ...r, name: r.name + 'x' }))
    await w.setProps({ rows: next })
    expect(bodyRows(w).length).toBe(5)
    await drainTimers()
    expect(bodyRows(w).length).toBe(12)
    expect(texts(w).every((t: string) => t.includes('x'))).toBe(true)
  })

  it('分批畫完後勾選照常：勾一列送出那一列、外部改勾選畫面跟著變（列備忘不擋更新）', async () => {
    const w = mount(V2Table, { props: { rows, cols, max: 1000, progressive: 5, selectable: true, selected: {} }, global: { stubs } })
    await drainTimers()
    const cb = bodyRows(w)[17].find('input[type="checkbox"]')
    await cb.setValue(true)
    expect(w.emitted('update:selected')!.at(-1)![0]).toEqual({ k17: true })
    await w.setProps({ selected: { k17: true, k3: true } })
    const checked = bodyRows(w).map((tr: any) => (tr.find('input[type="checkbox"]').element as HTMLInputElement).checked)
    expect(checked.filter(Boolean).length).toBe(2)
    expect(checked[3]).toBe(true)
    expect(checked[17]).toBe(true)
  })

  // ---------------- W-U118-R1：審查要求釘住的行為
  it('卸載時清掉分批計時器（不留在背景繼續跑）', async () => {
    const w = mount(V2Table, { props: { rows, cols, max: 1000, progressive: 5 }, global: { stubs } })
    await nextTick()
    expect(vi.getTimerCount()).toBeGreaterThan(0)
    w.unmount()
    expect(vi.getTimerCount()).toBe(0)
  })

  it('只畫出第一批時按「全選本頁」：勾的是整頁（不是只有已畫出的那幾列）', async () => {
    const w = mount(V2Table, { props: { rows, cols, max: 1000, progressive: 5, selectable: true, selected: {} }, global: { stubs } })
    await nextTick()
    expect(bodyRows(w).length).toBe(5)
    await w.find('th.cb input').setValue(true)
    const out = w.emitted('update:selected')!.at(-1)![0] as Record<string, boolean>
    expect(Object.keys(out).filter(k => out[k]).length).toBe(rows.length)
  })

  it('只畫出第一批時按匯出：匯出全部列（不是只有已畫出的那幾列）', async () => {
    const got: any[][] = []
    vi.stubGlobal('useTableExport', () => ({ exportTable: async (_n: string, _h: string[], body: any[][]) => { got.push(body) }, busy: ref(false) }))
    vi.stubGlobal('useV2ExportName', () => () => 'x')
    const w = mount(V2Table, { props: { rows, cols, max: 1000, progressive: 5 }, global: { stubs } })
    await nextTick()
    expect(bodyRows(w).length).toBe(5)
    await w.find('button.xbtn').trigger('click')
    await flushPromises()
    expect(got[0].length).toBe(rows.length)
  })

  it('沒開 progressive：不做列備忘（外部改勾選，每列照原本馬上重畫）', async () => {
    const w = mount(V2Table, { props: { rows, cols, max: 1000, selectable: true, selected: {} }, global: { stubs } })
    await nextTick()
    await w.setProps({ selected: { k4: true } })
    const checked = bodyRows(w).map((tr: any) => (tr.find('input[type="checkbox"]').element as HTMLInputElement).checked)
    expect(checked[4]).toBe(true)
    expect(checked.filter(Boolean).length).toBe(1)
  })

  it('progressive＋排序：排序後先畫的是排好序的第一批，畫完跟一次畫完的排序結果一模一樣', async () => {
    const sortStubs = { ...stubs, SortTh: { props: ['k'], emits: ['sort'], template: '<th class="sth" @click="$emit(\'sort\', k)"><slot /></th>' } }
    const rev = [...rows].reverse()       // 原始順序 h22…h00，照名稱排序後要變成 h00 在最前
    const all = mount(V2Table, { props: { rows: rev, cols, max: 1000 }, global: { stubs: sortStubs } })
    const prog = mount(V2Table, { props: { rows: rev, cols, max: 1000, progressive: 5 }, global: { stubs: sortStubs } })
    await drainTimers()
    expect(texts(prog)[0]).toContain('h22')
    for (const w of [all, prog]) await w.findAll('th.sth').find((x: any) => x.text().includes('名稱'))!.trigger('click')
    await nextTick()
    expect(bodyRows(prog).length).toBe(5)
    expect(texts(all)[0]).toContain('h00')
    expect(texts(prog)).toEqual(texts(all).slice(0, 5))
    await drainTimers()
    expect(texts(prog)).toEqual(texts(all))
  })

  it('資料換掉重畫時，還沒畫的列用等高空白撐住（整張表高度不變＝捲動位置不跳）', async () => {
    const ROW = 30
    const desc = Object.getOwnPropertyDescriptor(HTMLElement.prototype, 'offsetHeight')
    Object.defineProperty(HTMLElement.prototype, 'offsetHeight', { configurable: true, get(this: HTMLElement) {
      if (this.tagName === 'TR' && this.classList.contains('spacer')) return parseInt((this.querySelector('td') as HTMLElement).style.height) || 0
      if (this.tagName === 'TR') return ROW
      if (this.tagName === 'TBODY') return [...this.children].reduce((s, c) => s + (c as HTMLElement).offsetHeight, 0)
      return 0
    } })
    try {
      const w = mount(V2Table, { props: { rows, cols, max: 1000, progressive: 5 }, global: { stubs } })
      await drainTimers()
      const tb = w.find('tbody').element as HTMLElement
      const full = tb.offsetHeight
      expect(full).toBe(rows.length * ROW)
      await w.setProps({ rows: rows.map(r => ({ ...r, name: r.name + 'r' })) })     // 重新載入（內容一樣多）
      expect(bodyRows(w).length).toBe(5)
      expect(w.find('tr.spacer').exists()).toBe(true)
      expect(tb.offsetHeight).toBe(full)
      await drainTimers()
      expect(w.find('tr.spacer').exists()).toBe(false)
      expect(tb.offsetHeight).toBe(full)
    } finally {
      if (desc) Object.defineProperty(HTMLElement.prototype, 'offsetHeight', desc)
    }
  })

  // ---------------- W-B122-FE-R1（2.122.0 出版前檢核）：列備忘只放這一列自己的展開狀態
  // 說明欄：摘要（brief）跟全文不同時顯示摘要＋「⋯」，點了展開全文＋「收起」。另一欄的 text 記錄每列被重畫幾次。
  function mountLong() {
    const drawnCount: Record<string, number> = {}
    const longCols = [
      { k: 'ip', label: 'IP', text: (r: any) => { drawnCount[r.key] = (drawnCount[r.key] ?? 0) + 1; return r.ip } },
      { k: 'msg', label: '說明', brief: (r: any) => `摘要${r.key}` },
    ]
    const longRows = rows.map(r => ({ ...r, msg: `全文${r.key}：很長的說明` }))
    const w = mount(V2Table, { props: { rows: longRows, cols: longCols, max: 1000, progressive: 5 }, global: { stubs } })
    return { w, drawnCount }
  }
  const msgCell = (w: any, i: number) => bodyRows(w)[i].findAll('td').at(-1)

  it('分批畫模式下點「⋯」展開全文、點「收起」收回', async () => {
    const { w } = mountLong()
    await drainTimers()
    expect(msgCell(w, 7).text()).toContain('摘要k7')
    await msgCell(w, 7).find('button.more').trigger('click')
    expect(msgCell(w, 7).text()).toContain('全文k7')
    expect(msgCell(w, 7).find('button.more').text()).toBe('收起')
    expect(msgCell(w, 8).text()).toContain('摘要k8')            // 別列不受影響
    await msgCell(w, 7).find('button.more').trigger('click')
    expect(msgCell(w, 7).text()).toContain('摘要k7')
    expect(msgCell(w, 7).text()).not.toContain('全文k7')
  })

  it('點一列的「⋯」只重畫那一列，其他列不重畫', async () => {
    const { w, drawnCount } = mountLong()
    await drainTimers()
    const before = { ...drawnCount }
    await msgCell(w, 7).find('button.more').trigger('click')
    const redrawn = Object.keys(drawnCount).filter(k => drawnCount[k] !== before[k])
    expect(redrawn).toEqual(['k7'])
  })
})
