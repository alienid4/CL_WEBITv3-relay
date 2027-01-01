// U98：收集紀錄表要看得到「誰按的」（操作者欄）。全假資料、例子位址 10.99.x。
import { enableAutoUnmount, flushPromises, mount } from '@vue/test-utils'
import { computed, onMounted, ref } from 'vue'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import CollectLog from '../components/CollectLog.vue'
import SortTh from '../components/SortTh.vue'
import { useSort } from '../composables/useSort'

enableAutoUnmount(afterEach)
const row = (id: number, actor: string | null) => ({ id, at: `2026-12-31 0${id}:00:00`, kind: 'dispatch', kind_label: '開始收集',
  target: `10.99.0.${id}`, ok: 1, message: '完成', actor, detail: {} })
beforeEach(() => {
  for (const [k, v] of Object.entries({ ref, computed, onMounted, useSort })) vi.stubGlobal(k, v)
  vi.stubGlobal('useToast', () => ({ showToast: () => {} }))
  vi.stubGlobal('useRuntimeConfig', () => ({ public: { apiBase: '' } }))
  vi.stubGlobal('useApi', () => ({ apiFetch: async () => ({ items: [row(1, 'userb'), row(2, null), row(3, '排程'), row(4, 'usera')] }) }))
})
afterEach(() => vi.unstubAllGlobals())

async function open() {
  const w = mount(CollectLog, { props: { startOpen: true }, global: { components: { SortTh, InfoNote: { template: '<i />' } } } })
  await flushPromises()
  return w
}
const column = (w: Awaited<ReturnType<typeof open>>) => {
  const i = w.findAll('thead th').findIndex(th => th.text().startsWith('操作者'))
  expect(i).toBeGreaterThanOrEqual(0)
  return w.findAll('tbody tr.lg-row').map(tr => tr.findAll('td')[i]!.text())
}

describe('收集紀錄：操作者欄', () => {
  it('顯示 actor；空值顯示「—」；排程的固定字樣照顯示', async () => {
    expect(column(await open())).toEqual(['userb', '—', '排程', 'usera'])
  })
  it('可排序：點表頭升冪、再點降冪，空值都排最後', async () => {
    const w = await open()
    const th = () => w.findAll('thead th').find(t => t.text().startsWith('操作者'))!
    await th().trigger('click')
    const asc = column(w)
    await th().trigger('click')
    const desc = column(w)
    expect(asc.at(-1)).toBe('—')
    expect(desc.at(-1)).toBe('—')
    expect(desc.slice(0, 3)).toEqual(asc.slice(0, 3).reverse())
  })
  it('點開某列的細節橫跨全部欄', async () => {
    const w = await open()
    await w.find('tbody tr.lg-row').trigger('click')
    expect(w.find('.lg-detail').element.closest('td')!.getAttribute('colspan')).toBe(String(w.findAll('thead th').length))
  })
})
