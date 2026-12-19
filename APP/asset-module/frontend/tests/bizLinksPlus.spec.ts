// W-U138：業務系統格一行化——一個系統照舊；多個只顯示第一個＋「+N」，title 與點開都看得到全部，每個系統仍可點。
import { enableAutoUnmount, mount } from '@vue/test-utils'
import { afterEach, describe, expect, it, vi } from 'vitest'
import BizLinks from '../components/v2/BizLinks.vue'

enableAutoUnmount(afterEach)
const NuxtLink = { props: ['to'], template: '<a :href="to"><slot /></a>' }
const mk = (systems: any[], text = '') => mount(BizLinks, { props: { systems, text }, global: { stubs: { NuxtLink } } })
const S = [{ api_id: 'a1', name: '核心帳務', found: true }, { api_id: 'a2', name: '網路下單', found: true }, { api_id: 'a3', name: '舊系統', found: false }]

describe('BizLinks（業務系統格）', () => {
  it('一個系統：就是那個連結，沒有「+N」', () => {
    const w = mk([S[0]])
    expect(w.find('[data-test="biz-plus"]').exists()).toBe(false)
    expect(w.find('a').attributes('href')).toBe('/v2/system/a1')
  })
  it('多個：格子裡只有第一個＋「+2」；title 是全部名稱', () => {
    const w = mk(S)
    expect(w.findAll('a').length).toBe(1)
    expect(w.find('[data-test="biz-plus"]').text()).toBe('+2')
    expect(w.attributes('title')).toBe('核心帳務、網路下單、舊系統')
    expect(w.find('[data-test="biz-pop"]').exists()).toBe(false)
  })
  it('點「+N」展開：每個系統各自可點（對照表沒有的不給連結）；再點收起', async () => {
    const w = mk(S)
    await w.find('[data-test="biz-plus"]').trigger('click')
    const pop = w.find('[data-test="biz-pop"]')
    expect(pop.exists()).toBe(true)
    expect(pop.findAll('a').map(a => a.attributes('href'))).toEqual(['/v2/system/a1', '/v2/system/a2'])
    expect(pop.text()).toContain('舊系統（對照表沒有）')
    await w.find('[data-test="biz-plus"]').trigger('click')
    expect(w.find('[data-test="biz-pop"]').exists()).toBe(false)
  })
  it('開啟後立刻卸載：計時器被清掉，文件上不留監聽', async () => {
    vi.useFakeTimers()
    const added: any[] = []
    const removed: any[] = []
    const add = vi.spyOn(document, 'addEventListener').mockImplementation((t: any, f: any) => { if (t === 'click') added.push(f) })
    const rem = vi.spyOn(document, 'removeEventListener').mockImplementation((t: any, f: any) => { if (t === 'click') removed.push(f) })
    try {
      const w = mk(S)
      await w.find('[data-test="biz-plus"]').trigger('click')
      w.unmount()
      vi.runAllTimers()
      expect(added.length).toBe(0)
      expect(removed.length).toBeGreaterThan(0)
    } finally { add.mockRestore(); rem.mockRestore(); vi.useRealTimers() }
  })
  it('開啟→關閉→卸載：掛上的監聽都被拿掉，沒有殘留', async () => {
    vi.useFakeTimers()
    const live = new Set<any>()
    const add = vi.spyOn(document, 'addEventListener').mockImplementation((t: any, f: any) => { if (t === 'click') live.add(f) })
    const rem = vi.spyOn(document, 'removeEventListener').mockImplementation((t: any, f: any) => { if (t === 'click') live.delete(f) })
    try {
      const w = mk(S)
      await w.find('[data-test="biz-plus"]').trigger('click')
      vi.runAllTimers()
      expect(live.size).toBe(1)
      await w.find('[data-test="biz-plus"]').trigger('click')
      expect(live.size).toBe(0)
      expect(w.find('[data-test="biz-pop"]').exists()).toBe(false)
      w.unmount()
      vi.runAllTimers()
      expect(live.size).toBe(0)
    } finally { add.mockRestore(); rem.mockRestore(); vi.useRealTimers() }
  })
  it('沒有系統：顯示傳進來的文字或「—」', () => {
    expect(mk([], '未登記').text()).toBe('未登記')
    expect(mk([]).text()).toBe('—')
  })
})
