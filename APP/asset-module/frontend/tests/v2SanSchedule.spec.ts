// 2026-12-10 D3：⚙ 收集身分 › SAN 排程收集——設定都在畫面上（開關、時間、storage 憑證、哪幾台），存檔送對的 body；後端擋下的原因要看得到。全假資料。
import { enableAutoUnmount, flushPromises, mount } from '@vue/test-utils'
import { computed, defineComponent, h, onMounted, reactive, ref } from 'vue'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import Comp from '../components/v2/SanSchedule.vue'

enableAutoUnmount(afterEach)
let calls: { url: string; opts: any }[] = []
let putFail: any = null
const toasts: string[] = []
let breaker: any = null
const SCHED = () => ({ config: { enabled: false, time: '17:30', credential: '', ips: ['10.99.1.9'], legacy_ips: [] }, rows: [], breaker })
beforeEach(() => {
  calls = []; putFail = null; toasts.length = 0; breaker = null
  for (const [k, v] of Object.entries({ ref, reactive, computed, onMounted })) vi.stubGlobal(k, v)
  vi.stubGlobal('useToast', () => ({ showToast: (m: string) => { toasts.push(m) } }))
  vi.stubGlobal('useApi', () => ({ apiFetch: async (url: string, opts: any = {}) => {
    calls.push({ url, opts })
    if (opts.method === 'PUT') { if (putFail) throw putFail; return SCHED() }
    if (opts.method === 'POST') { breaker = null; return SCHED() }
    if (url === '/api/san/schedule') return SCHED()
    if (url === '/api/san/switches') return { items: [{ ip: '10.99.1.1', hostname: 'sw1' }, { ip: '10.99.1.2', hostname: 'sw2' }] }
    if (url === '/api/credentials') return [{ name: 'san-ro', kind: 'storage', username: 'webit3sc', scope: '10.99.1.' }, { name: 'w', kind: 'winrm', username: 'x', scope: null }]
    return {}
  } }))
})
afterEach(() => vi.unstubAllGlobals())
const Table = defineComponent({ props: ['rows', 'selected', 'rowKey', 'selectable'], emits: ['update:selected'], setup(p, { emit }) {
  return () => h('div', (p.rows ?? []).map((r: any) => h('input', { type: 'checkbox', class: 'pick', 'data-ip': r.ip, onChange: () => emit('update:selected', { ...p.selected, [r.ip]: true }) })))
} })
const Link = defineComponent({ props: ['to'], setup(p, { slots }) { return () => h('a', { 'data-to': JSON.stringify(p.to) }, slots.default?.()) } })
const mnt = async () => {
  const w = mount(Comp, { global: { components: { V2Table: Table, NuxtLink: Link, InfoNote: { template: '<i />' } } } })
  await flushPromises()
  return w
}

describe('SAN 排程收集設定', () => {
  it('只列 storage 憑證；勾設備、開啟、存檔送對的 body（不在清單的舊 IP 照留）', async () => {
    const w = await mnt()
    expect(w.findAll('[data-test="cred"] option').map(o => o.attributes('value'))).toEqual(['', 'san-ro'])
    expect(w.text()).toContain('10.99.1.9 已不在 SAN 清單')
    await w.find('[data-test="enabled"]').setValue(true)
    await w.find('[data-test="time"]').setValue('18:00')
    await w.find('[data-test="cred"]').setValue('san-ro')
    await w.find('.pick[data-ip="10.99.1.1"]').trigger('change')
    await w.find('form').trigger('submit')
    await flushPromises()
    const put = calls.find(c => c.opts.method === 'PUT')!
    expect(put.url).toBe('/api/san/schedule')
    expect(put.opts.body).toEqual({ enabled: true, time: '18:00', credential: 'san-ro', ips: ['10.99.1.9', '10.99.1.1'], legacy_ips: [] })
  })
  it('#2 允許舊版 SSH 逐台勾，跟著存檔送出（第二張表）', async () => {
    const w = await mnt()
    const legacyPicks = w.findAll('.pick[data-ip="10.99.1.2"]')
    expect(legacyPicks.length).toBe(2)
    await legacyPicks[1].trigger('change')
    await w.find('form').trigger('submit')
    await flushPromises()
    expect(calls.find(c => c.opts.method === 'PUT')!.opts.body.legacy_ips).toEqual(['10.99.1.2'])
  })
  it('#3 熔斷中：顯示原因，按重新啟動送 POST resume', async () => {
    breaker = { credential: 'san-ro', ip: '10.99.1.1', at: '2026-12-10 17:31:00', message: 'Permission denied' }
    const w = await mnt()
    expect(w.find('[data-test="breaker"]').text()).toContain('熔斷中')
    await w.find('[data-test="resume"]').trigger('click')
    await flushPromises()
    expect(calls.some(c => c.url === '/api/san/schedule/resume' && c.opts.method === 'POST')).toBe(true)
  })
  it('後端擋下（例：時間在盤中）原因顯示出來', async () => {
    putFail = { data: { detail: '10:00 在盤中靜默時段' } }
    const w = await mnt()
    await w.find('form').trigger('submit')
    await flushPromises()
    expect(toasts.some(t => t.includes('沒有儲存') && t.includes('盤中靜默'))).toBe(true)
  })
})
