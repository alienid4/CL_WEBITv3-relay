// W-PICK-R2（2.128.3）：批次納管／Windows 納管視窗按下去之前的名單（位址、主機名、系統、等級），
// 以及搜尋只影響顯示、送出的位址不變。假資料。
import { enableAutoUnmount, flushPromises, mount } from '@vue/test-utils'
import { computed, onBeforeUnmount, onMounted, reactive, ref, watch } from 'vue'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import Batch from '../components/BatchOnboardModal.vue'
import Win from '../components/WinOnboardModal.vue'
import { sortRows, useSort } from '../composables/useSort'

enableAutoUnmount(afterEach)
let calls: { url: string; opts: any }[] = []
let infoFails = false
const ips = ['10.99.1.1', '10.99.1.2', '10.99.1.3']
const INFO: Record<string, any> = {
  '10.99.1.1': { hostname: 'alpha1', os_class: 'Linux', biz_level: 'L1' },
  '10.99.1.2': { hostname: 'beta2', os_class: 'AIX', biz_level: 'L3' },
  '10.99.1.3': { hostname: null, os_class: null, biz_level: null },        // 查不到
}

beforeEach(() => {
  calls = []; infoFails = false
  for (const [k, v] of Object.entries({ ref, reactive, computed, watch, onMounted, onBeforeUnmount, useSort, sortRows })) vi.stubGlobal(k, v)
  vi.stubGlobal('useToast', () => ({ showToast: () => {} }))
  vi.stubGlobal('useApi', () => ({ apiFetch: async (url: string, opts: any = {}) => {
    calls.push({ url, opts })
    if (url === '/api/v2/onboard/host-info') { if (infoFails) throw new Error('x'); return INFO }
    if (url === '/api/credentials') return []
    if (url === '/api/onboard/audit/latest-by-ip') return {}
    if (url === '/api/onboard/hint') return null
    return { ok: true }
  } }))
})
afterEach(() => vi.unstubAllGlobals())

const stubs = { InfoNote: { template: '<i />' }, SortTh: { template: '<th><slot /></th>' }, TagBatchModal: { template: '<i />' } }
async function mnt(C: any, props: any) {
  const w = mount(C, { props, global: { stubs } })
  await flushPromises()
  return w
}
const table = (w: any) => w.findAll('tbody tr').map((tr: any) => ['t-name', 't-os', 't-level'].map(t => tr.find(`[data-test="${t}"]`).text()))
const sentTo = (url: string) => calls.filter(c => c.url === url).map(c => c.opts.body.ip).sort()

describe('批次納管視窗', () => {
  it('名單有主機名、系統、等級；查不到顯示「—」、一台不少；自己查 host-info', async () => {
    const w = await mnt(Batch, { ips })
    expect(table(w)).toEqual([['alpha1', 'Linux', 'L1'], ['beta2', 'AIX', 'L3'], ['—', '—', '—']])
    expect(calls.find(c => c.url === '/api/v2/onboard/host-info')!.opts.body).toEqual({ ips })
    expect(w.find('.macts').text()).toContain('開始納管 3 台')
    expect(w.find('[data-test="batch-shown"]').exists()).toBe(false)
  })
  it('整支查詢失敗：全部「—」，照樣三台、可以開始', async () => {
    infoFails = true
    const w = await mnt(Batch, { ips })
    expect(table(w)).toEqual([['—', '—', '—'], ['—', '—', '—'], ['—', '—', '—']])
    expect(w.find('.macts .btn.primary').attributes('disabled')).toBeUndefined()
  })
  it('搜尋只改顯示：寫「已勾 3 台（其中 2 台被隱藏）」，按鈕台數不變，送出的仍是全部', async () => {
    const w = await mnt(Batch, { ips })
    await w.find('input.fkw').setValue('beta')
    expect(table(w).length).toBe(1)
    expect(w.find('[data-test="batch-shown"]').text()).toBe('已勾 3 台（其中 2 台被目前篩選隱藏，一樣會納管）')
    expect(w.find('.macts .btn.primary').text()).toBe('開始納管 3 台')
    await w.find('input[type=password]').setValue('pw')
    await w.find('.macts .btn.primary').trigger('click')
    await flushPromises(); await flushPromises()
    expect(sentTo('/api/onboard')).toEqual(ips)
  })
  it('開窗後父層的位址變少：台數仍是名單上（實際會送出）的台數', async () => {
    const w = await mnt(Batch, { ips })
    await w.setProps({ ips: ips.slice(0, 1) })
    expect(w.find('.macts .btn.primary').text()).toBe('開始納管 3 台')
    expect(table(w).length).toBe(3)
  })
})

describe('Windows 納管視窗', () => {
  it('名單補系統與等級；沒帶主機名的用查到的；查不到「—」且台數不變', async () => {
    const w = await mnt(Win, { rows: [{ ip: ips[0], hostname: null }, { ip: ips[1], hostname: 'given2' }, { ip: ips[2] }] })
    const cells = w.findAll('tbody tr').map((tr: any) => [tr.findAll('td')[2].text(), tr.find('[data-test="t-os"]').text(), tr.find('[data-test="t-level"]').text()])
    expect(cells).toEqual([['alpha1', 'Linux', 'L1'], ['given2', 'AIX', 'L3'], ['—', '—', '—']])
    expect(w.find('.macts').text()).toContain('開始納管（3 台）')
  })
})
