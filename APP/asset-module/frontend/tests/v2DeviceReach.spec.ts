/**
 * U121（2026-12-17）6.2 設備收集四個頁籤：
 *   (1) 測連線按鈕（勾選或整頁）＋「連線狀況」欄＋網址 rc= 篩選
 *   (5) 收集中顯示已等幾秒與連上上限（上限由清單 API 帶來）
 *   (6) 失敗字樣照既有分類、跟後端同一份樣本；只有逾時才在註裡寫可能原因
 *   (7) 清單的「上次嘗試」失敗重新整理後還在
 *   (8) 一批有失敗不跳綠色「收集完成」
 *   (9) 同一台收集中，那一列的收集鈕停用
 *   (10a) 偵測存活失敗時原因直接寫在畫面上
 */
import { enableAutoUnmount, flushPromises, mount } from '@vue/test-utils'
import { computed, defineComponent, h, onMounted, reactive, ref, watch } from 'vue'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { useLatest } from '../composables/useLatest'
import { batchSummary, failKind, reachText, waitText } from '../utils/deviceReach'
import San from '../components/v2/San.vue'
import Hmc from '../components/v2/Hmc.vue'
import Vios from '../components/v2/Vios.vue'
import Flash from '../components/v2/Flash.vue'
import AliveCheck from '../components/AliveCheck.vue'
import HmcSchedule from '../components/v2/HmcSchedule.vue'

let pending: { url: string; opts: any; resolve: (v: any) => void; reject: (e: any) => void }[] = []
const route = reactive<{ path: string; query: Record<string, string> }>({ path: '/v2/collect', query: {} })
const auth = { isAdmin: true, canWrite: true }
const toasts: { msg: string; tone: string }[] = []
beforeEach(() => {
  pending = []; route.query = {}; auth.isAdmin = true; auth.canWrite = true; toasts.length = 0
  for (const [k, v] of Object.entries({ ref, reactive, computed, watch, onMounted, useLatest })) vi.stubGlobal(k, v)
  vi.stubGlobal('useRoute', () => route)
  vi.stubGlobal('useToast', () => ({ showToast: (msg: string, tone: string) => { toasts.push({ msg, tone }) } }))
  vi.stubGlobal('useAuth', () => ({ isAdmin: ref(auth.isAdmin), canWrite: ref(auth.canWrite), isViewer: ref(!auth.canWrite) }))
  vi.stubGlobal('useApi', () => ({ apiFetch: (url: string, opts: any) => new Promise((resolve, reject) => pending.push({ url, opts, resolve, reject })) }))
})
afterEach(() => { vi.unstubAllGlobals(); vi.useRealTimers() })
enableAutoUnmount(afterEach)

const V2Table = defineComponent({ props: ['rows', 'cols', 'prefix', 'selectable', 'selected', 'rowKey'], emits: ['update:selected'], setup(p, { slots, emit }) {
  return () => h('div', { 'data-prefix': p.prefix }, [
    h('span', { class: 'heads' }, (p.cols ?? []).map((c: any) => c.label).join('|')),
    ...(p.rows ?? []).map((r: any) => h('div', { class: 'row' }, [
      p.selectable ? h('input', { type: 'checkbox', class: 'pick', onChange: () => emit('update:selected', { ...p.selected, [r[p.rowKey]]: true }) }) : null,
      ...(p.cols ?? []).map((c: any) => h('span', { class: `c-${c.k}`, 'data-x': c.xtext ? String(c.xtext(r)) : undefined },
        slots[`cell-${c.k}`] ? slots[`cell-${c.k}`]!({ row: r }) : String(c.text ? c.text(r) : r[c.k] ?? '')))]))])
} })
const pass = defineComponent({ setup(_p, { slots }) { return () => h('span', { class: 'note' }, slots.default?.()) } })
const CollectLog = defineComponent({ setup(_p, { expose }) { expose({ reload: () => {} }); return () => h('span') } })
const Link = defineComponent({ props: ['to'], setup(p, { slots }) { return () => h('a', { 'data-to': JSON.stringify(p.to) }, slots.default?.()) } })
const Stub = defineComponent({ setup() { return () => h('span') } })
const opts = { global: { components: { V2Table, InfoNote: pass, NuxtLink: Link, CollectLog, OfflineMarkModal: Stub, AliveCheck: Stub } } }
const list = (items: any[]) => ({ items, total: items.length, collected: items.filter(i => i.collected).length, connect_timeout_s: 10, port: 22 })
const LIST_URL: Record<string, string> = { san: '/api/san/switches', hmc: '/api/hmc/consoles', vios: '/api/vios/hosts', flash: '/api/flash/systems' }
const reply = (kind: string, items: any[]) => (p: any) => (p.url === LIST_URL[kind] ? list(items) : p.url === '/api/credentials' ? [] : { ok: true })
const flush = async (fn: (p: any) => any) => { await flushPromises(); for (const p of pending.splice(0)) p.resolve(fn(p)); await flushPromises() }
const btn = (w: any, t: string) => w.findAll('button').find((b: any) => b.text().startsWith(t))
const dev = (ip: string, extra: any = {}) => ({ ip, hostname: `d-${ip}`, name: `d-${ip}`, asset_serial: `S-${ip}`, environment: '測試區', collected: false, ...extra })

describe('共用規則（utils/deviceReach）', () => {
  it('失敗分類跟後端同一份樣本（tests/fixtures/ssh_fail_kinds.json）', () => {
    const fx = JSON.parse(readFileSync(resolve(__dirname, 'fixtures/ssh_fail_kinds.json'), 'utf-8'))
    const bad = (fx.cases as [string, string][]).filter(([m, k]) => failKind(m) !== k)
    expect(bad).toEqual([])
  })
  it('一批結果句：有失敗不是綠色', () => {
    expect(batchSummary(2, 0)).toEqual({ text: '收集完成：2 台', tone: 'success' })
    expect(batchSummary(1, 1)).toEqual({ text: '完成 1 台、失敗 1 台', tone: 'error' })
  })
  it('連線狀況字樣：沒測過寫尚未測；測過寫字樣＋秒數＋時間；不出現防火牆', () => {
    expect(reachText({})).toBe('尚未測')
    expect(reachText({ reach_status: 'timeout', reach_elapsed_s: 10, reach_at: '2026-12-17 10:20:30' })).toBe('目的埠沒回應（10.0 秒・12-17 10:20）')
    expect(waitText(3, 10)).toBe('已等 3 秒・連上上限 10 秒')
    for (const s of ['ok', 'timeout', 'refused', 'unreach', 'dns', 'other']) expect(reachText({ reach_status: s })).not.toContain('防火牆')
  })
})

describe('四個頁籤都有測連線與連線狀況欄', () => {
  for (const [kind, Comp] of [['san', San], ['hmc', Hmc], ['vios', Vios], ['flash', Flash]] as const) {
    it(`${kind}：欄位有連線狀況；不勾＝測整頁；勾了＝只測勾的；測完重抓清單`, async () => {
      route.query = { tab: kind }
      const w = mount(Comp as any, opts)
      await flush(reply(kind, [dev('10.99.1.1', { reach_status: 'ok', reach_elapsed_s: 0.1, reach_at: '2026-12-17 09:00:00' }), dev('10.99.1.2')]))
      expect(w.find('.heads').text()).toContain('連線狀況')
      const cells = w.findAll('.c-reach').map(c => c.text())
      expect(cells[0]).toContain('可連')
      expect(cells[1]).toBe('尚未測')
      await btn(w, '測連線（2）').trigger('click')
      await flushPromises()
      let post = pending.splice(0).find(p => p.url === '/api/device-reach/test')!
      expect(post.opts.method).toBe('POST')
      expect(post.opts.body).toEqual({ kind, ips: ['10.99.1.1', '10.99.1.2'] })
      post.resolve({ items: [{ ip: '10.99.1.1', label: '可連' }], skipped: [] })
      await flushPromises()
      expect(pending.some(p => p.url === LIST_URL[kind])).toBe(true)            // 測完重抓，結果留在清單上
      await flush(reply(kind, [dev('10.99.1.1'), dev('10.99.1.2')]))
      await w.findAll('.pick')[1].trigger('change')
      await btn(w, '測連線（勾選 1）').trigger('click')
      await flushPromises()
      post = pending.splice(0).find(p => p.url === '/api/device-reach/test')!
      expect(post.opts.body).toEqual({ kind, ips: ['10.99.1.2'] })
    })
    it(`${kind}：網址 rc=timeout 只留目的埠沒回應的列；篩選鈕帶 rc`, async () => {
      route.query = { tab: kind, rc: 'timeout' }
      const w = mount(Comp as any, opts)
      await flush(reply(kind, [dev('10.99.1.1', { reach_status: 'timeout' }), dev('10.99.1.2', { reach_status: 'ok' }), dev('10.99.1.3')]))
      expect(w.findAll('.row').length).toBe(1)
      const tos = w.findAll('[data-to]').map(a => JSON.parse(a.attributes('data-to')!))
      expect(tos).toContainEqual({ path: '/v2/collect', query: { tab: kind, rc: 'none' } })
      expect(w.find('[data-test="rc-timeout"]').text()).toBe('目的埠沒回應 1')
    })
    it(`${kind}：非管理員沒有測連線鈕`, async () => {
      auth.isAdmin = false
      route.query = { tab: kind }
      const w = mount(Comp as any, opts)
      await flush(reply(kind, [dev('10.99.1.1')]))
      expect(w.find('[data-test="reach-test"]').exists()).toBe(false)
    })
  }
})

async function startCollect(w: any, rowIdx = 0) {
  await w.findAll('.c-act button').filter((b: any) => b.text() === '收集')[rowIdx].trigger('click')
  const inputs = w.findAll('.modal input')
  await inputs[0].setValue('ro'); await inputs[1].setValue('pw')
  await w.findAll('.modal button').find((b: any) => b.text() === '開始收集')!.trigger('click')
  await flushPromises()
}

describe('收集中、失敗字樣、一批結果', () => {
  for (const [kind, Comp, url] of [['san', San, '/api/san/collect'], ['hmc', Hmc, '/api/hmc/collect'], ['vios', Vios, '/api/vios/collect'], ['flash', Flash, '/api/flash/collect']] as const) {
    it(`${kind}：收集中顯示已等幾秒與上限、那一列收集鈕停用；失敗不跳綠色、字樣照分類`, async () => {
      vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval', 'Date'] })
      route.query = { tab: kind }
      const w = mount(Comp as any, opts)
      await flush(reply(kind, [dev('10.99.1.1')]))
      await startCollect(w)
      vi.advanceTimersByTime(3000)
      await flushPromises()
      expect(w.find('[data-test="running"]').text()).toContain('已等 3 秒・連上上限 10 秒')
      expect(w.findAll('.c-act button').find((b: any) => b.text() === '收集')!.attributes('disabled')).toBeDefined()
      const post = pending.splice(0).find(p => p.url === url)!
      post.reject({ data: { detail: 'Permission denied（帳號或密碼不對）｜原始錯誤：AuthenticationException: x' } })
      await flushPromises()
      await flush(reply(kind, [dev('10.99.1.1', { last_failed: true, status: '失敗', last_message: 'Permission denied（帳號或密碼不對）', kind_label: '認證失敗' })]))
      expect(toasts.some(t => t.tone === 'success')).toBe(false)
      expect(toasts.some(t => t.msg.includes('失敗 1 台'))).toBe(true)
      expect(w.find('[data-test="dfail"]').text()).toContain('帳號或密碼不對')
      expect(w.find('[data-test="dfail"]').text()).not.toContain('防火牆')     // 認證失敗不猜防火牆
    })
  }
  it('SAN：兩台一成一敗 → 「完成 1 台、失敗 1 台」不是綠色', async () => {
    route.query = { tab: 'san' }
    const w = mount(San, opts)
    await flush(reply('san', [dev('10.99.1.1'), dev('10.99.1.2')]))
    const picks = w.findAll('.pick')
    await picks[0].trigger('change'); await picks[1].trigger('change')
    await btn(w, '收集選取（2）').trigger('click')
    const inputs = w.findAll('.modal input')
    await inputs[0].setValue('ro'); await inputs[1].setValue('pw')
    await w.findAll('.modal button').find(b => b.text() === '開始收集')!.trigger('click')
    await flushPromises()
    pending.splice(0).find(p => p.url === '/api/san/collect')!.resolve({ wwpn_count: 3 })
    await flushPromises()
    pending.splice(0).find(p => p.url === '/api/san/collect')!.reject({ data: { detail: 'ssh: connect to host 10.99.1.2 port 22: Connection refused' } })
    await flushPromises()
    await flush(reply('san', [dev('10.99.1.1', { collected: true }), dev('10.99.1.2')]))
    expect(toasts.at(-1)).toEqual({ msg: '完成 1 台、失敗 1 台', tone: 'error' })
    expect(w.find('[data-test="dfail"]').text()).toContain('回拒絕')
    expect(w.find('[data-test="dfail"]').text()).not.toContain('防火牆')     // 只有逾時才寫可能原因
  })
  it('SAN／HMC：重新整理後「上次嘗試」失敗還在（未收集的列也看得到）', async () => {
    for (const [kind, Comp] of [['san', San], ['hmc', Hmc]] as const) {
      route.query = { tab: kind }
      const w = mount(Comp as any, opts)
      await flush(reply(kind, [dev('10.99.1.1', { last_failed: true, last_kind: 'timeout', last_attempt_at: '2026-12-17 09:30:00',
        last_message: 'ssh: connect to host 10.99.1.1 port 22: Connection timed out' })]))
      expect(w.find('[data-test="dfail"]').text()).toContain('連不到（逾時）')
      expect(w.find('[data-test="dfail"]').text()).toContain('12-17 09:30')
      expect(w.find('[data-test="dfail"] .note').text()).toContain('防火牆')      // 逾時才有可能原因
      expect(w.find('[data-test="dfail"] details').text()).toContain('Connection timed out')
      w.unmount()
    }
  })
})

describe('R1（複審後補）HMC 未登記列、排程挑選、進盤中停止', () => {
  const unl = { ip: '10.99.1.77', hostname: '', collected: false, unlisted: true, last_failed: true, last_message: 'Permission denied', last_attempt_at: '2026-12-17 10:00:00' }
  it('補出來的列標「未登記」、管理員可移除（確認後才送、送完重抓）；有登記的列沒有移除鈕', async () => {
    route.query = { tab: 'hmc' }
    const w = mount(Hmc, opts)
    await flush(reply('hmc', [dev('10.99.1.1'), unl]))
    const rows = w.findAll('.row')
    expect(rows[1].find('.c-hostname').text()).toBe('未登記')
    expect(rows[0].find('[data-test="unlisted-remove"]').exists()).toBe(false)
    const conf = vi.fn(() => false)
    vi.stubGlobal('confirm', conf)
    await rows[1].find('[data-test="unlisted-remove"]').trigger('click')
    await flushPromises()
    expect(pending.length).toBe(0)
    conf.mockReturnValue(true)
    await rows[1].find('[data-test="unlisted-remove"]').trigger('click')
    await flushPromises()
    const rm = pending.splice(0).find(p => p.url === '/api/hmc/consoles/10.99.1.77/attempt')!
    expect(rm.opts.method).toBe('DELETE')
    rm.resolve({ ok: true })
    await flushPromises()
    expect(pending.some(p => p.url === '/api/hmc/consoles')).toBe(true)
  })
  it('一般帳號看不到移除鈕', async () => {
    auth.isAdmin = false
    route.query = { tab: 'hmc' }
    const w = mount(Hmc, opts)
    await flush(reply('hmc', [unl]))
    expect(w.find('[data-test="unlisted-remove"]').exists()).toBe(false)
  })
  it('HMC 排程挑選清單不含未登記列', async () => {
    const w = mount(HmcSchedule, opts)
    await flush(p => (p.url === '/api/hmc/schedule' ? { config: { enabled: false, time: '18:00', credential: '', ips: [] } }
      : p.url === '/api/hmc/consoles' ? list([dev('10.99.1.1'), unl]) : []))
    expect(w.findAll('[data-prefix="Q"] .c-ip').map(c => c.text())).toEqual(['10.99.1.1'])
  })
  it('測連線進盤中停止：提示寫已測幾台、不是綠色', async () => {
    route.query = { tab: 'san' }
    const w = mount(San, opts)
    await flush(reply('san', [dev('10.99.1.1'), dev('10.99.1.2')]))
    await btn(w, '測連線').trigger('click')
    await flushPromises()
    pending.splice(0).find(p => p.url === '/api/device-reach/test')!.resolve({ items: [{ ip: '10.99.1.1', label: '可連' }], skipped: [], stopped: { tested: 1, total: 2 } })
    await flushPromises()
    expect(toasts.at(-1)!.msg).toContain('進盤中停止：已測 1／2 台')
    expect(toasts.at(-1)!.tone).not.toBe('success')
  })
})

describe('R2 HMC 頁頭數字與表格列數對得起來', () => {
  const unl = (ip: string) => ({ ip, hostname: '', collected: false, unlisted: true, last_failed: true, last_message: 'Permission denied' })
  // 照後端 /api/hmc/consoles 的口徑：total／collected 不含未登記列，另回 unlisted 筆數
  const hmcReply = (items: any[]) => (p: any) => {
    if (p.url !== '/api/hmc/consoles') return p.url === '/api/credentials' ? [] : { ok: true }
    const listed = items.filter(i => !i.unlisted)
    return { items, total: listed.length, collected: listed.filter(i => i.collected).length, unlisted: items.length - listed.length, connect_timeout_s: 10, port: 22 }
  }
  const nums = (w: any) => w.find('.bar').findAll('b.mono').map((b: any) => Number(b.text()))
  it('有未登記列：顯示「另有未登記 N」，total＋N＝表格列數', async () => {
    route.query = { tab: 'hmc' }
    const w = mount(Hmc, opts)
    await flush(hmcReply([dev('10.99.1.1', { collected: true }), dev('10.99.1.2'), unl('10.99.1.77'), unl('10.99.1.78')]))
    expect(w.find('[data-test="unlisted-n"]').text()).toBe('另有未登記 2')
    const [done, total, n] = nums(w)
    expect([done, total, n]).toEqual([1, 2, 2])
    expect(total + n).toBe(w.findAll('[data-prefix] .row').length)
  })
  it('沒有未登記列：不顯示，total＝表格列數', async () => {
    route.query = { tab: 'hmc' }
    const w = mount(Hmc, opts)
    await flush(hmcReply([dev('10.99.1.1'), dev('10.99.1.2')]))
    expect(w.find('[data-test="unlisted-n"]').exists()).toBe(false)
    expect(nums(w)[1]).toBe(w.findAll('[data-prefix] .row').length)
  })
  it('6.2 頁頭的 HMC 數字直接用同一支 API 的 total／collected（不自己數列數，不含未登記）', () => {
    const src = readFileSync(resolve(__dirname, '../pages/v2/collect.vue'), 'utf-8')
    expect(src).toContain("apiFetch('/api/hmc/consoles')")
    expect(src).toContain('HMC 已收集 ${n.hmc.collected}／${n.hmc.total} 台')
    expect(src).toMatch(/const left = \(x: any\) => \(x \? Math\.max\(0, \(x\.total \?\? 0\) - \(x\.collected \?\? 0\)\) : 0\)/)
    expect(src).not.toMatch(/n\.hmc\??\.items/)
  })
})

describe('（10a）偵測存活失敗原因直接顯示', () => {
  it('detail 是字串、是物件、沒權限：畫面寫出原因；盤中按取消不顯示失敗', async () => {
    const cases: [any, string][] = [
      [{ data: { detail: '只接受 IP 位址（例：192.0.2.10），不接受主機名或其他字串' } }, '只接受 IP 位址'],
      [{ data: { detail: { code: 'x', message: '沒有輸入 Y' } } }, '沒有輸入 Y'],
      [{ statusCode: 403, data: { detail: '這個動作限可寫入帳號' } }, '沒有權限'],
    ]
    for (const [e, want] of cases) {
      const w = mount(AliveCheck, { props: { ip: '10.99.1.1' } })
      await w.find('button').trigger('click')
      await flushPromises()
      pending.splice(0)[0].reject(e)
      await flushPromises()
      expect(w.find('[data-test="alive-err"]').text()).toContain(want)
      w.unmount()
    }
    const w = mount(AliveCheck, { props: { ip: '10.99.1.1' } })
    await w.find('button').trigger('click')
    await flushPromises()
    pending.splice(0)[0].reject({ cancelled: true, message: '已取消' })
    await flushPromises()
    expect(w.find('[data-test="alive-err"]').exists()).toBe(false)
  })
})
