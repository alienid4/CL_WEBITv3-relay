// W13（2.128.13）：一次納管視窗可逐台取消勾選；沒勾的不送任何請求；篩選不影響送出。假資料。
import { enableAutoUnmount, flushPromises, mount } from '@vue/test-utils'
import { computed, onBeforeUnmount, onMounted, reactive, ref, watch } from 'vue'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import Batch from '../components/BatchOnboardModal.vue'
import { sortRows, useSort } from '../composables/useSort'

enableAutoUnmount(afterEach)
let calls: { url: string; opts: any }[] = []
let failIps: string[] = []
let rejectIps: string[] = []
const ips = ['10.99.1.1', '10.99.1.2', '10.99.1.3']

beforeEach(() => {
  calls = []; failIps = []; rejectIps = []
  for (const [k, v] of Object.entries({ ref, reactive, computed, watch, onMounted, onBeforeUnmount, useSort, sortRows })) vi.stubGlobal(k, v)
  vi.stubGlobal('useToast', () => ({ showToast: () => {} }))
  vi.stubGlobal('useApi', () => ({ apiFetch: async (url: string, opts: any = {}) => {
    calls.push({ url, opts })
    if (url === '/api/credentials') return []
    if (url === '/api/onboard/audit/latest-by-ip') return { '10.99.1.2': { fail: { at: '2027-01-02 11:45', short: '帳密被拒', message: 'x' } } }
    if (url === '/api/v2/onboard/host-info') return {}
    if (url === '/api/onboard/hint') return null
    if (url === '/api/onboard' && failIps.includes(opts.body.ip)) return { ok: false, message: '沒有 sudo 權限' }
    if (url === '/api/onboard' && rejectIps.includes(opts.body.ip)) return { ok: false, message: '登入被拒——帳號或密碼不對' }
    return { ok: true }
  } }))
})
afterEach(() => vi.unstubAllGlobals())

const stubs = { InfoNote: { template: '<i />' }, SortTh: { template: '<th><slot /></th>' }, TagBatchModal: { template: '<i />' } }
async function mnt() {
  const w = mount(Batch, { props: { ips }, global: { stubs } })
  await flushPromises()
  return w
}
const btn = (w: any) => w.find('.macts .btn.primary')
/** 打到目標機的請求（探測與納管）各打了哪些 IP */
const touched = () => [...new Set(calls.filter(c => c.url.startsWith('/api/onboard/hint') || c.url === '/api/onboard')
  .map(c => c.opts.body?.ip ?? c.opts.params?.ip))].sort()
async function go(w: any) {
  await w.find('input[type=password]').setValue('pw')
  await btn(w).trigger('click')
  await flushPromises(); await flushPromises()
}

describe('一次納管視窗：勾選', () => {
  it('預設全勾；取消勾選的列沒有發出任何請求', async () => {
    const w = await mnt()
    const boxes = w.findAll('[data-test="pick"]')
    expect(boxes.map((b: any) => b.element.checked)).toEqual([true, true, true])
    await boxes[1].setValue(false)
    await go(w)
    expect(touched()).toEqual(['10.99.1.1', '10.99.1.3'])
    expect(w.findAll('tbody tr')[1].text()).toContain('未勾選')
  })

  it('按鈕台數跟著勾選變；全不選時不可按；全選復原', async () => {
    const w = await mnt()
    expect(btn(w).text()).toBe('開始納管 3 台')
    await w.findAll('[data-test="pick"]')[0].setValue(false)
    expect(btn(w).text()).toBe('開始納管 2 台')
    expect(w.find('[data-test="batch-shown"]').text()).toBe('已勾 2 台')
    await w.find('[data-test="pick-all"]').trigger('change')      // 有缺 → 全選
    expect(btn(w).text()).toBe('開始納管 3 台')
    await w.find('[data-test="pick-all"]').trigger('change')      // 全勾 → 全不選
    expect(btn(w).text()).toBe('開始納管 0 台')
    expect(btn(w).attributes('disabled')).toBeDefined()
    await w.find('input[type=password]').setValue('pw')
    await w.find('input[type=password]').trigger('keyup.enter')
    await flushPromises()
    expect(touched()).toEqual([])
  })

  it('一鍵取消勾選上次失敗的', async () => {
    const w = await mnt()
    const b = w.find('[data-test="unpick-lastfail"]')
    expect(b.text()).toBe('取消勾選這 1 台')
    await b.trigger('click')
    expect(btn(w).text()).toBe('開始納管 2 台')
    await go(w)
    expect(touched()).toEqual(['10.99.1.1', '10.99.1.3'])
  })

  it('篩選不影響送出集合：被隱藏的勾選列照送，沒勾的照樣不送', async () => {
    const w = await mnt()
    await w.findAll('[data-test="pick"]')[2].setValue(false)
    await w.find('input.fkw').setValue('10.99.1.3')               // 畫面只剩沒勾的那台
    expect(w.find('[data-test="batch-shown"]').text()).toBe('已勾 2 台（其中 2 台被目前篩選隱藏，一樣會納管）')
    await go(w)
    expect(touched()).toEqual(['10.99.1.1', '10.99.1.2'])
  })

  it('換密碼重跑只跑有勾的失敗列', async () => {
    failIps = ['10.99.1.1', '10.99.1.2']
    const w = await mnt()
    await go(w)
    await w.findAll('[data-test="pick"]')[0].setValue(false)
    calls = []
    await w.find('.macts input[type=password]').setValue('pw2')
    expect(btn(w).text()).toBe('換密碼重跑失敗＋未執行的 1 台')
    await btn(w).trigger('click')
    await flushPromises(); await flushPromises()
    expect(touched()).toEqual(['10.99.1.2'])
  })

  it('用同一組密碼繼續只跑有勾的未執行列', async () => {
    vi.stubGlobal('confirm', () => true)
    rejectIps = ['10.99.1.1']                                     // 第 1 台被拒 → 另外兩台未執行
    const w = await mnt()
    await go(w)
    expect(touched()).toEqual(['10.99.1.1'])
    await w.findAll('[data-test="pick"]')[1].setValue(false)
    calls = []
    const rest = w.findAll('.macts .btn.ghost').find((x: any) => x.text().startsWith('用同一組密碼繼續'))!
    expect(rest.text()).toBe('用同一組密碼繼續剩下的 1 台')
    await rest.trigger('click')
    await flushPromises(); await flushPromises()
    expect(touched()).toEqual(['10.99.1.3'])
  })
})
