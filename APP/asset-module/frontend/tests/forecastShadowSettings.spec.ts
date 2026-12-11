// 趨勢預警（影子）設定卡：兩個開關預設關、上次算時間、開關／門檻／試算呼叫的 API 與 body、門檻沒改不能存、載入失敗訊息。
// Nuxt 自動匯入以 stubGlobal 提供；InfoNote／NuxtLink 為簡化替身；API 全假、無網路。
import { enableAutoUnmount, flushPromises, mount } from '@vue/test-utils'
import { computed, onMounted, ref } from 'vue'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import Comp from '../components/ForecastShadowSettings.vue'

enableAutoUnmount(afterEach)
const calls: { url: string; opts: any }[] = []
const toasts: string[] = []
let fail = false
let data: any
const FULL = () => ({
  disk: { enabled: false, last_run: null, rows: [], summary: {} },
  perf: { enabled: true, threshold: 80, last_run: { at: '2026-11-24 15:31:00', day: '2026-11-24' }, rows: [], summary: {} },
})
function fakeApi(u: string, o: any = {}) {
  calls.push({ url: u, opts: o })
  if (fail) return Promise.reject({ data: { detail: '只有管理員能看趨勢預警（影子模式）' } })
  if (u === '/api/daily-check/forecast/run') return Promise.resolve({ disk: { status: 'disabled' }, perf: { status: 'ok' } })
  if (u === '/api/daily-check/forecast/settings') {
    const b = o.body
    if (b.disk_enabled !== undefined) data.disk.enabled = b.disk_enabled
    if (b.perf_threshold !== undefined) data.perf.threshold = b.perf_threshold
    return Promise.resolve({})
  }
  return Promise.resolve(JSON.parse(JSON.stringify(data)))
}
beforeEach(() => {
  calls.length = 0; toasts.length = 0; fail = false; data = FULL()
  for (const [k, v] of Object.entries({ ref, computed, onMounted })) vi.stubGlobal(k, v)
  vi.stubGlobal('useApi', () => ({ apiFetch: (u: string, o: any) => fakeApi(u, o) }))
  vi.stubGlobal('useToast', () => ({ showToast: (m: string) => toasts.push(m) }))
})
const mnt = () => mount(Comp, { global: { stubs: { InfoNote: { template: '<i><slot /></i>' }, NuxtLink: { template: '<a><slot /></a>' } } } })

describe('趨勢預警（影子）設定卡', () => {
  it('顯示開關狀態與上次算時間', async () => {
    const w = mnt(); await flushPromises()
    expect((w.get('[data-testid=fc-disk-switch]').element as HTMLInputElement).checked).toBe(false)
    expect((w.get('[data-testid=fc-perf-switch]').element as HTMLInputElement).checked).toBe(true)
    expect(w.text()).toContain('還沒算過')
    expect(w.text()).toContain('上次算：2026-11-24 15:31:00')
  })
  it('開磁碟開關送 disk_enabled、改門檻送 perf_threshold、試算呼叫 run', async () => {
    const w = mnt(); await flushPromises()
    await w.get('[data-testid=fc-disk-switch]').setValue(true); await flushPromises()
    expect(calls.find(c => c.url.endsWith('/settings'))?.opts.body).toEqual({ disk_enabled: true })
    await w.get('[data-testid=fc-th]').setValue(85)
    await w.get('form').trigger('submit'); await flushPromises()
    expect(calls.filter(c => c.url.endsWith('/settings')).pop()?.opts.body).toEqual({ perf_threshold: 85 })
    await w.get('[data-testid=fc-run]').trigger('click'); await flushPromises()
    expect(calls.some(c => c.url === '/api/daily-check/forecast/run' && c.opts.method === 'POST')).toBe(true)
    expect(toasts.join()).toContain('不會寄信')
  })
  it('門檻沒改時儲存鈕不能按；載入失敗顯示原因', async () => {
    const w = mnt(); await flushPromises()
    expect(w.get('form button[type=submit]').attributes('disabled')).toBeDefined()
    fail = true
    const w2 = mnt(); await flushPromises()
    expect(w2.get('[data-testid=fc-err]').text()).toContain('只有管理員能看')
  })
})
