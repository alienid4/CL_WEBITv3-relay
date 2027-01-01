/**
 * U139（2026-12-20）6.2 設備收集三層範圍（前端）：
 *   - 純函式：依範圍挑列、範圍欄字樣（沒登記不可寫成只有 CIA）、依據文字、網段排序、檔名帶檢視名
 *   - 一行帳（現役共 N ＝ 在用 a ＋ 待確認 b ＋ 疑似沒在用 c）、範圍切換的數字＝主表列數、已收集 x／待處理
 *   - 疑似沒在用：來源標籤＋淡底（不是灰字）、依據視窗看得到檢查了什麼
 *   - 人工確認：管理員才有按鈕、確認沒在用要備註、送出內容正確、非管理員只有說明
 *   - 開關關（後端沒回 layers）：長條不出現、欄位與字樣跟改前一樣（四個頁籤都釘）
 *   - 6.2 頁首、設定頁、存在等級固定清單
 */
import { enableAutoUnmount, flushPromises, mount } from '@vue/test-utils'
import { computed, defineComponent, h, onBeforeUnmount, onMounted, reactive, ref, Suspense, watch } from 'vue'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { useLatest } from '../composables/useLatest'
import { basisText, checkCell, checkResult, checkSources, countOf, deviceReport, exportName, markConflictText, markOriginText, canMarkOut, cannotReason, rejectedOf, retiredAliveText, skippedReason, netSorted, pickRows, scFrom, scopeText, segCover } from '../utils/deviceScope'
import San from '../components/v2/San.vue'
import Hmc from '../components/v2/Hmc.vue'
import Flash from '../components/v2/Flash.vue'
import Vios from '../components/v2/Vios.vue'
import DeviceScopeBar from '../components/v2/DeviceScopeBar.vue'
import DeviceScopeHost from '../components/v2/DeviceScopeHost.vue'
import DeviceScopeCell from '../components/v2/DeviceScopeCell.vue'
import DeviceScopeBatch from '../components/v2/DeviceScopeBatch.vue'
import DeviceScopeSettings from '../components/v2/DeviceScopeSettings.vue'
import DeviceReachBar from '../components/v2/DeviceReachBar.vue'

// ---------- 假資料 ----------
const mkItem = (ip: string, layer: 'in_use' | 'pending' | 'suspect', reason: string, extra: any = {}, basis: any = {}) => ({
  ip, hostname: `dev-${ip}`, aliases: [ip], asset_serial: `S-${ip}`, collected: false, scope_key: `k-${ip}`, layer, retired: false,
  layer_label: layer === 'in_use' ? '在用' : layer === 'pending' ? '只有 CIA・待確認' : '疑似沒在用',
  basis: { reason, reason_text: `理由-${reason}`, evidence: [], segments: [], mark: null, registered: true, level_label: '只有 CIA 登記', ...basis }, ...extra,
})
const HDR = { n_active: 6, in_use: 2, pending: 2, suspect: 2, work: 4, retired: 1, merged: 1, new: 1, new_unregistered: 1, uncollected: 3, untested: 4, work_collected: 1, collected: 1, old_rows: 7, unmapped_legacy: 0, bridge_ok: true }
const ITEMS = () => [
  mkItem('10.99.2.9', 'in_use', 'level_scan', { collected: true }),
  mkItem('10.99.1.5', 'pending', 'cia_only_segment_unscanned'),
  mkItem('10.99.1.6', 'pending', 'unregistered_attempt_only', {}, { registered: false }),
  mkItem('10.99.3.3', 'suspect', 'cia_only_scanned_absent', {}, { segments: [{ ip: '10.99.3.3', covered: true, net: '10.99.3.0/24', scanned_at: '2026-12-19 02:00:00', alive_others: 12 }], evidence: [{ label: '6.2 收集成功', at: '2026-11-01 10:00:00' }] }),
  mkItem('10.99.3.4', 'suspect', 'none_seen_before'),
  mkItem('10.99.2.8', 'in_use', 'collected_unregistered'),
]
const layered = (items = ITEMS(), header: any = HDR) => ({ items, total: header.n_active, collected: header.collected, header, scope: 'all', layers: true, unlisted: 0, connect_timeout_s: 8, port: 22 })
const plain = (items: any[]) => ({ items, total: items.length, collected: items.filter((i: any) => i.collected).length, connect_timeout_s: 8, port: 22 })
const OLD = [{ ip: '10.99.9.1', hostname: 'old-1', collected: true }, { ip: '10.99.9.2', hostname: 'old-2', collected: false }]

// ---------- 掛載環境 ----------
const toasts: string[] = []
const exported: { title: string; headers: string[]; rows: any[][] }[] = []
let pending: { url: string; opts: any; resolve: (v: any) => void; reject: (e: any) => void }[] = []
const route = reactive<{ query: Record<string, string>; path?: string }>({ query: {} })
const auth = { isAdmin: true, canWrite: true }
beforeEach(() => {
  pending = []; exported.length = 0; toasts.length = 0; route.query = {}; auth.isAdmin = true; auth.canWrite = true
  for (const [k, v] of Object.entries({ ref, reactive, computed, watch, onMounted, onBeforeUnmount, useLatest })) vi.stubGlobal(k, v)
  vi.stubGlobal('useRoute', () => route)
  vi.stubGlobal('useTableExport', () => ({ exportTable: async (title: string, headers: string[], rows: any[][]) => { exported.push({ title, headers, rows }) }, busy: ref(false) }))
  vi.stubGlobal('useToast', () => ({ showToast: (m: string) => { toasts.push(m) } }))
  vi.stubGlobal('useAuth', () => ({ isAdmin: ref(auth.isAdmin), canWrite: ref(auth.canWrite), isViewer: ref(!auth.canWrite) }))
  vi.stubGlobal('useApi', () => ({ apiFetch: (url: string, opts: any) => new Promise((resolve, reject) => pending.push({ url, opts, resolve, reject })) }))
})
afterEach(() => vi.unstubAllGlobals())
enableAutoUnmount(afterEach)

// 表格替身：記下欄位、列、整列樣式，並把具名插槽畫出來
const tableCalls: { prefix: string; cols: any[]; rows: any[]; exportName?: string; exportCols?: any[] }[] = []
const V2Table = defineComponent({ props: ['rows', 'cols', 'prefix', 'selectable', 'selected', 'rowKey', 'rowClass', 'exportName', 'exportCols'], emits: ['update:selected'], setup(p, { slots, emit }) {
  return () => {
    tableCalls.push({ prefix: p.prefix, cols: p.cols, rows: p.rows, exportName: p.exportName, exportCols: p.exportCols })
    return h('div', { 'data-prefix': p.prefix }, (p.rows ?? []).map((r: any) => h('div', { class: ['row', p.rowClass ? p.rowClass(r) : ''], 'data-ip': r.ip }, [
      p.selectable ? h('input', { type: 'checkbox', class: 'pick', onChange: () => emit('update:selected', { ...p.selected, [r[p.rowKey]]: true }) }) : null,
      ...(p.cols ?? []).map((c: any) => h('span', { class: `c-${c.k}` }, slots[`cell-${c.k}`] ? slots[`cell-${c.k}`]!({ row: r }) : String(r[c.k] ?? '')))])))
  }
} })
const pass = defineComponent({ setup(_p, { slots }) { return () => h('span', slots.default?.()) } })
const Link = defineComponent({ props: ['to'], setup(p, { slots }) { return () => h('a', { 'data-to': JSON.stringify(p.to) }, slots.default?.()) } })
const CollectLog = defineComponent({ setup(_p, { expose }) { expose({ reload: () => {} }); return () => h('span') } })
const AliveCheck = defineComponent({ setup() { return () => h('span') } })
const comps = {
  V2Table, InfoNote: pass, NuxtLink: Link, CollectLog, OfflineMarkModal: pass, AliveCheck, DeviceFail: pass,
  V2DeviceScopeBar: DeviceScopeBar, V2DeviceScopeHost: DeviceScopeHost, V2DeviceScopeCell: DeviceScopeCell, V2DeviceScopeBatch: DeviceScopeBatch,
}
const opts = { global: { components: comps } }
const flush = async (fn: (p: any) => any) => { await flushPromises(); for (const p of pending.splice(0)) p.resolve(fn(p)); await flushPromises() }
const URLS: Record<string, any> = { san: '/api/san/switches', hmc: '/api/hmc/consoles', flash: '/api/flash/systems', vios: '/api/vios/hosts' }
const reply = (kind: string, body: any) => (p: any) => (p.url === URLS[kind] || p.url.startsWith(`${URLS[kind]}?`) ? body : p.url === '/api/credentials' ? [] : p.url === '/api/san/schedule' ? { rows: [], config: null } : { ok: true })
const mainRows = (w: any, prefix: string) => w.findAll(`[data-prefix="${prefix}"] .row`)
const ipsOf = (w: any, prefix: string) => mainRows(w, prefix).map((r: any) => r.attributes('data-ip'))
const btn = (w: any, t: string) => w.findAll('button').find((b: any) => b.text().startsWith(t))

// ---------- 純函式 ----------
describe('deviceScope 純函式', () => {
  const items = [...ITEMS(), { ip: '10.99.7.7', hostname: '未登記', unlisted: true }]
  it('範圍挑列：待處理＝在用＋待確認，疑似沒在用不混進去；未登記補列只在全部', () => {
    expect(pickRows(items, 'work').map(r => r.ip).sort()).toEqual(['10.99.1.5', '10.99.1.6', '10.99.2.8', '10.99.2.9'])
    expect(pickRows(items, 'suspect').length).toBe(2)
    expect(pickRows(items, 'in_use').length).toBe(2)
    expect(pickRows(items, 'pending').length).toBe(2)
    expect(pickRows(items, 'all').length).toBe(7)
    for (const sc of ['work', 'in_use', 'pending', 'suspect', 'all'] as const) expect(countOf(items, sc)).toBe(pickRows(items, sc).length)
  })
  it('範圍欄字樣：在用不放標籤；沒登記的不可寫成只有 CIA；人工確認寫「人工：…」', () => {
    expect(scopeText(mkItem('1', 'in_use', 'level_scan'))).toBe('')
    expect(scopeText(mkItem('1', 'pending', 'cia_only_segment_unscanned'))).toBe('只有 CIA・待確認')
    expect(scopeText(mkItem('1', 'pending', 'unregistered_attempt_only'))).toBe('資產庫沒登記・待確認')
    expect(scopeText(mkItem('1', 'pending', 'unregistered_attempt_only'))).not.toContain('CIA')
    expect(scopeText(mkItem('1', 'suspect', 'cia_only_scanned_absent'))).toBe('只有 CIA・疑似沒在用')
    expect(scopeText(mkItem('1', 'suspect', 'none_seen_before'))).toBe('以前有來源建檔・疑似沒在用')
    expect(scopeText(mkItem('1', 'in_use', 'mark_in_use'))).toBe('人工：確定在用')
    expect(scopeText(mkItem('1', 'suspect', 'mark_not_in_use'))).toBe('人工：確認沒在用')
  })
  it('依據文字（匯出用）含理由、證據時間來源、網段與掃描時間', () => {
    const t = basisText(ITEMS()[3])
    expect(t).toContain('理由-cia_only_scanned_absent')
    expect(t).toContain('6.2 收集成功（2026-11-01 10:00:00）')
    expect(t).toContain('10.99.3.0/24')
    expect(t).toContain('同網段別台活著 12 台')
  })
  it('「全部」依網段排，成對的 A／B 機排在一起', () => {
    const r = netSorted([{ ip: '10.99.3.4' }, { ip: '10.99.1.7' }, { ip: '10.99.3.3' }, { ip: '10.99.1.5' }, { ip: '10.99.2.1' }])
    expect(r.map((x: any) => x.ip)).toEqual(['10.99.1.5', '10.99.1.7', '10.99.2.1', '10.99.3.3', '10.99.3.4'])
  })
  it('網址 sc 不合法就退回待處理；檔名帶檢視名', () => {
    expect(scFrom(undefined)).toBe('work'); expect(scFrom('hack')).toBe('work'); expect(scFrom('suspect')).toBe('suspect')
    expect(exportName('SAN 收集', 'suspect')).toBe('SAN 收集_疑似沒在用')
    expect(exportName('SAN 收集', 'work')).toBe('SAN 收集_待處理')
  })
})

// ---------- SAN 頁籤：三層 ----------
describe('SAN 交換器頁籤：三層範圍', () => {
  it('頁首一行帳、三個數字可點、已收集 x／待處理；預設只列待處理 4 台', async () => {
    tableCalls.length = 0
    const w = mount(San, opts)
    await flush(reply('san', layered()))
    const eq = w.find('[data-test="dsb-eq"]').text()
    expect(eq).toContain('現役共 6'); expect(eq).toContain('在用 2'); expect(eq).toContain('待確認 2'); expect(eq).toContain('疑似沒在用 2')
    expect(w.find('[data-test="dsb-eq"] [data-test="dsb-suspect"]').attributes('data-to')).toContain('"sc":"suspect"')
    expect(w.find('[data-test="dsb-in_use"]').attributes('data-to')).toContain('"sc":"in_use"')
    expect(w.find('[data-test="dsb-work"]').text()).toBe('已收集 1／待處理 4 台')
    expect(w.find('[data-test="dsb-side"]').text()).toContain('退役 1'); expect(w.find('[data-test="dsb-side"]').text()).toContain('合併重複 1')
    expect(w.find('[data-test="dsb-side"]').text()).toContain('新納入 1（收過但資產庫沒登記 1）')
    expect(w.text()).not.toContain('已收集 1／共')
    expect(ipsOf(w, 'S').sort()).toEqual(['10.99.1.5', '10.99.1.6', '10.99.2.8', '10.99.2.9'])
    // 範圍切換上的數字＝切過去後主表的列數
    const sw = (k: string) => w.find(`[data-test="dsb-sw-${k}"]`).text()
    expect(sw('work')).toBe('待處理 4'); expect(sw('suspect')).toBe('疑似沒在用 2'); expect(sw('all')).toBe('全部 6')
  })
  it('切到疑似沒在用：列數＝2、列有淡底（faint）、範圍欄有來源標籤、不是灰字；依據欄只在匯出', async () => {
    route.query = { sc: 'suspect' }
    tableCalls.length = 0
    const w = mount(San, opts)
    await flush(reply('san', layered()))
    expect(ipsOf(w, 'S').sort()).toEqual(['10.99.3.3', '10.99.3.4'])
    expect(mainRows(w, 'S').every((r: any) => r.classes().includes('faint'))).toBe(true)
    expect(w.find('[data-ip="10.99.3.3"] .c-scope_text').text()).toBe('只有 CIA・疑似沒在用')
    const t = tableCalls.filter(c => c.prefix === 'S').at(-1)!
    expect(t.cols.map((c: any) => c.k)).toContain('scope_text')
    expect(t.cols.map((c: any) => c.k)).not.toContain('basis_text')
    expect(t.exportCols!.map((c: any) => c.k).slice(0, 2)).toEqual(['basis_text', 'reg_serial'])    // 沒有 checked（舊後端）就沒有來源欄
    expect(t.exportName).toBe('SAN 收集_疑似沒在用')
    expect(t.rows[0].basis_text).toContain('理由-')
  })
  it('待處理檢視沒有淡底列；在用列範圍欄是「—」之類的空（不放標籤）', async () => {
    const w = mount(San, opts)
    await flush(reply('san', layered()))
    expect(mainRows(w, 'S').some((r: any) => r.classes().includes('faint'))).toBe(false)
    expect(w.find('[data-ip="10.99.2.9"] .c-scope_text').text()).toBe('在用')
    expect(w.find('[data-ip="10.99.1.6"] .c-scope_text').text()).toBe('資產庫沒登記・待確認')
  })
  it('只看在用／只看待確認：待處理鈕仍亮著，並寫明目前只看哪一層', async () => {
    route.query = { sc: 'pending' }
    const w = mount(San, opts)
    await flush(reply('san', layered()))
    expect(ipsOf(w, 'S').sort()).toEqual(['10.99.1.5', '10.99.1.6'])
    expect(w.find('[data-test="dsb-sw-work"]').classes()).toContain('on')
    expect(w.find('[data-test="dsb-sub"]').text()).toContain('待確認')
  })
  it('全部：依網段排；測連線鈕寫明「測這 N 台連線」，N＝目前檢視的台數', async () => {
    route.query = { sc: 'all' }
    const w = mount(San, opts)
    await flush(reply('san', layered()))
    expect(ipsOf(w, 'S')).toEqual(['10.99.1.5', '10.99.1.6', '10.99.2.8', '10.99.2.9', '10.99.3.3', '10.99.3.4'])
    expect(w.find('[data-test="reach-test"]').text()).toBe('測這 6 台連線')
    route.query = { sc: 'suspect' }
    await flushPromises()
    expect(w.find('[data-test="reach-test"]').text()).toBe('測這 2 台連線')
  })
  it('連線快篩只統計這一批：疑似沒在用檢視裡相加＝2', async () => {
    route.query = { sc: 'suspect' }
    const w = mount(San, opts)
    await flush(reply('san', layered(ITEMS().map(i => (i.ip === '10.99.3.3' ? { ...i, reach_status: 'ok' } : i)))))
    const chips = w.findAll('[data-test^="rc-"]').map((c: any) => Number(c.text().match(/(\d+)$/)![1]))
    expect(chips.reduce((a: number, b: number) => a + b, 0)).toBe(2)
  })
  it('換範圍會清掉勾選（看不到的列不會被偷偷送出去）', async () => {
    const w = mount(San, opts)
    await flush(reply('san', layered()))
    await w.findAll('.pick')[0].trigger('change')
    expect(btn(w, '收集選取（1）')).toBeDefined()
    route.query = { sc: 'suspect' }
    await flushPromises()
    expect(btn(w, '收集選取（0）')).toBeDefined()
  })
  it('依據視窗：寫明理由、檢查了什麼（證據時間與來源）、所在網段與同網段活著幾台', async () => {
    route.query = { sc: 'suspect' }
    const w = mount(San, opts)
    await flush(reply('san', layered()))
    await w.find('[data-test="scope-10.99.3.3"]').trigger('click')
    await flushPromises()
    expect(pending.some(p => p.url.startsWith('/api/device-scope/marks/history?kind=san&key=k-10.99.3.3'))).toBe(true)
    const b = w.find('[data-test="basis"]')
    expect(b.text()).toContain('理由-cia_only_scanned_absent')
    expect(b.find('[data-prefix="E"]').exists()).toBe(true)
    expect(b.find('[data-prefix="E"] .c-label').text()).toContain('6.2 收集成功')
    expect(b.find('[data-prefix="N"] .c-net_text').text()).toBe('10.99.3.0/24')
    expect(b.find('[data-prefix="N"] .c-alive_text').text()).toBe('12')
    await b.find('[data-test="basis-close"]').trigger('click')
    expect(w.find('[data-test="basis"]').exists()).toBe(false)
  })
  it('退役與合併重複點得開（?scope=retired），回來的列可看', async () => {
    const w = mount(San, opts)
    await flush(reply('san', layered()))
    await w.find('[data-test="dsb-retired"]').trigger('click')
    await flushPromises()
    const req = pending.find(p => p.url === '/api/san/switches?scope=retired')!
    expect(req).toBeDefined()
    req.resolve({ items: [{ ip: '10.99.8.8', hostname: 'old-ret', basis: { reason_text: '資產狀態是停用' } }] }); pending.splice(pending.indexOf(req), 1)
    await flushPromises()
    expect(w.find('[data-test="dsb-drill"]').text()).toContain('10.99.8.8')
  })
})

describe('人工確認', () => {
  it('管理員：列上確定在用 → 確認框寫台數與名稱 → 送出內容正確 → 重新載入', async () => {
    const w = mount(San, opts)
    await flush(reply('san', layered()))
    await w.find('[data-test="scope-10.99.1.5"]').trigger('click')            // 單台：點範圍標籤開依據面板，看完當場確認
    await w.find('[data-test="basis-in"]').trigger('click')
    expect(w.find('[data-test="mk-dialog"]').text()).toContain('確定在用：1 台')
    expect(w.find('[data-test="mk-names"]').text()).toContain('dev-10.99.1.5')
    await w.find('[data-test="mk-submit"]').trigger('click')
    await flushPromises()
    const post = pending.find(p => p.url === '/api/device-scope/marks')!
    expect(post.opts.method).toBe('POST')
    expect(post.opts.body).toEqual({ kind: 'san', keys: ['k-10.99.1.5'], state: 'in_use', note: '' })
    pending.splice(pending.indexOf(post), 1); post.resolve({ ok: true, affected: 1, rejected: [] })
    await flushPromises()
    expect(pending.some(p => p.url === '/api/san/switches')).toBe(true)          // 重新載入
    expect(w.find('[data-test="mk-dialog"]').exists()).toBe(false)
  })
  it('確認沒在用：備註必填，沒寫就擋在畫面上、不送出；勾選多台一次送', async () => {
    route.query = { sc: 'suspect' }
    const w = mount(San, opts)
    await flush(reply('san', layered()))
    const picks = w.findAll('.pick')
    await picks[0].trigger('change'); await picks[1].trigger('change')
    // 替身一次只勾一個；直接用 batch 鈕的台數字樣確認至少 1 台
    await btn(w, '確認沒在用（')!.trigger('click')
    expect(w.find('[data-test="mk-dialog"]').exists()).toBe(true)
    await w.find('[data-test="mk-submit"]').trigger('click')
    await flushPromises()
    expect(w.find('[data-test="mk-err"]').text()).toContain('備註')
    expect(pending.some(p => p.url === '/api/device-scope/marks')).toBe(false)
    await w.find('[data-test="mk-note"]').setValue('已確認 2025 年底退租')
    await w.find('[data-test="mk-submit"]').trigger('click')
    await flushPromises()
    const post = pending.find(p => p.url === '/api/device-scope/marks')!
    expect(post.opts.body.state).toBe('not_in_use'); expect(post.opts.body.note).toBe('已確認 2025 年底退租')
  })
  it('失敗要顯示後端回的原因', async () => {
    const w = mount(San, opts)
    await flush(reply('san', layered()))
    await w.find('[data-test="scope-10.99.1.5"]').trigger('click')
    await w.find('[data-test="basis-in"]').trigger('click')
    await w.find('[data-test="mk-submit"]').trigger('click')
    await flushPromises()
    const post = pending.find(p => p.url === '/api/device-scope/marks')!
    pending.splice(pending.indexOf(post), 1); post.reject({ data: { detail: '機器鍵不在現役清單' } })
    await flushPromises()
    expect(w.find('[data-test="mk-err"]').text()).toContain('機器鍵不在現役清單')
    expect(w.find('[data-test="mk-dialog"]').exists()).toBe(true)
  })
  it('已確認的列有「取消確認」，沒確認的沒有；取消走 /marks/clear', async () => {
    const items = ITEMS(); items[1] = mkItem('10.99.1.5', 'in_use', 'mark_in_use', {}, { mark: { state: 'in_use', state_label: '確定在用', by: 'admin', at: '2026-12-20 09:00:00', note: '' } })
    const w = mount(San, opts)
    await flush(reply('san', layered(items)))
    expect(w.find('[data-ip="10.99.1.5"] .c-scope_text').text()).toBe('人工：確定在用')
    await w.find('[data-test="scope-10.99.1.5"]').trigger('click')
    expect(w.find('[data-test="basis-clear"]').exists()).toBe(true)
    expect(w.find('[data-test="basis-in"]').exists()).toBe(false)               // 已經是確定在用，不再給同一顆
    await w.find('[data-test="basis-clear"]').trigger('click')
    await w.find('[data-test="mk-submit"]').trigger('click')
    await flushPromises()
    const post = pending.find(p => p.url === '/api/device-scope/marks/clear')!
    expect(post.opts.body).toEqual({ kind: 'san', keys: ['k-10.99.1.5'] })
  })
  it('非管理員：看得到標籤與依據，沒有按鈕，有一句「人工確認限管理員」', async () => {
    auth.isAdmin = false
    const w = mount(San, opts)
    await flush(reply('san', layered()))
    expect(w.find('[data-test="mk-admin-only"]').text()).toBe('人工確認限管理員')
    expect(w.find('[data-test="mk-in"]').exists()).toBe(false)
    expect(w.find('[data-ip="10.99.1.5"] .c-scope_text').text()).toContain('待確認')
    await w.find('[data-test="scope-10.99.1.5"]').trigger('click')
    expect(w.find('[data-test="basis"]').exists()).toBe(true)                   // 看得到依據
    expect(w.find('[data-test="basis-in"]').exists()).toBe(false)
    expect(w.find('[data-test="basis"]').text()).toContain('人工確認限管理員')
  })
})

// ---------- 開關關：跟改前一樣 ----------
describe('版面：不撐高列、操作欄不多按鈕', () => {
  it('操作欄固定寬度、不含人工確認鈕；人工確認只在依據面板與批次列', async () => {
    tableCalls.length = 0
    const w = mount(San, opts)
    await flush(reply('san', layered()))
    const t = tableCalls.filter(c => c.prefix === 'S').at(-1)!
    expect(t.cols.map((c: any) => c.k)).not.toContain('mark_act')
    expect(t.cols.find((c: any) => c.k === 'act').w).toBeGreaterThanOrEqual(200)
    expect(t.cols.find((c: any) => c.k === 'scope_text').w).toBeGreaterThanOrEqual(200)
    expect(w.find('[data-ip="10.99.1.5"]').text()).not.toContain('確定在用')
    expect(w.find('[data-test="mk-batch"]').exists()).toBe(false)              // 沒勾選不出現
  })
  it('批次人工確認在「收集選取」同一排，勾選後才出現、寫明台數', async () => {
    const w = mount(San, opts)
    await flush(reply('san', layered()))
    await w.findAll('.pick')[0].trigger('change')
    const bar = btn(w, '收集選取')!.element.parentElement!
    expect(bar.querySelector('[data-test="mk-in"]')?.textContent).toBe('確定在用（1）')
    expect(bar.querySelector('[data-test="mk-out"]')?.textContent).toBe('確認沒在用（1）')
  })
  it('沒見過的理由碼：範圍欄寫層名、提示字直接用後端白話文字，不寫死清單', async () => {
    const it = mkItem('10.99.4.4', 'suspect', 'some_new_reason_code', {}, { reason_text: '後端新的白話理由' })
    const w = mount(San, opts)
    await flush(reply('san', layered([it], { ...HDR, n_active: 1, in_use: 0, pending: 0, suspect: 1, work: 0 })))
    route.query = { sc: 'suspect' }
    await flushPromises()
    const b = w.find('[data-test="scope-10.99.4.4"]')
    expect(b.text()).toBe('疑似沒在用')
    expect(b.attributes('title')).toBe('後端新的白話理由')
  })
})

describe('開關關（後端沒回 layers）：四個頁籤跟改前一樣', () => {
  const kinds: [string, any, string][] = [['san', San, 'S'], ['hmc', Hmc, 'H'], ['flash', Flash, 'F'], ['vios', Vios, 'V']]
  for (const [kind, comp, prefix] of kinds) {
    it(`${kind}：長條不出現、舊的「已收集 x／共 N 台」、沒有範圍與人工確認欄、列數＝後端給的`, async () => {
      tableCalls.length = 0
      const w = mount(comp, opts)
      await flush(reply(kind, plain(OLD)))
      expect(w.find('[data-test="dsb"]').exists()).toBe(false)
      expect(w.text()).toContain('已收集 1／共 2 台')
      expect(w.text()).not.toContain('待處理')
      expect(w.find('[data-test="basis"]').exists()).toBe(false)
      const t = tableCalls.filter(c => c.prefix === prefix).at(-1)!
      expect(t.cols.map((c: any) => c.k)).not.toContain('scope_text')
      expect(t.cols.map((c: any) => c.k)).not.toContain('mark_act')
      expect(t.exportCols ?? []).toEqual([])
      expect(t.rows.length).toBe(2)
      expect(t.rows[0].scope_text).toBeUndefined()
      expect(t.exportName).not.toMatch(/待處理|疑似|全部/)
      expect(w.find('[data-test="reach-test"]').text()).toBe('測連線（2）')
    })
  }
  it('開關關時，即使網址帶 sc=suspect 也不改變列（不會把清單濾空）', async () => {
    route.query = { sc: 'suspect' }
    tableCalls.length = 0
    const w = mount(San, opts)
    await flush(reply('san', plain(OLD)))
    expect(ipsOf(w, 'S')).toEqual(['10.99.9.1', '10.99.9.2'])
  })
})

describe('其餘三個頁籤：開三層後各自有長條與範圍欄', () => {
  const kinds: [string, any, string][] = [['hmc', Hmc, 'H'], ['flash', Flash, 'F'], ['vios', Vios, 'V']]
  for (const [kind, comp, prefix] of kinds) {
    it(`${kind}：頁首一行帳、待處理預設、範圍欄、疑似沒在用淡底`, async () => {
      const w = mount(comp, opts)
      await flush(reply(kind, layered()))
      expect(w.find('[data-test="dsb-eq"]').text()).toContain('現役共 6')
      expect(w.find('[data-test="dsb-work"]').text()).toBe('已收集 1／待處理 4 台')
      expect(ipsOf(w, prefix).length).toBe(4)
      expect(w.find('[data-test="reach-test"]').text()).toBe('測這 4 台連線')
      route.query = { sc: 'suspect' }
      await flushPromises()
      expect(ipsOf(w, prefix).length).toBe(2)
      expect(mainRows(w, prefix).every((r: any) => r.classes().includes('faint'))).toBe(true)
    })
  }
})

// ---------- 測連線按鈕舊字樣 ----------
describe('DeviceReachBar', () => {
  it('沒開三層（scoped 不給）維持「測連線（N）」「測連線（勾選 N）」', () => {
    const w = mount(DeviceReachBar, { props: { kind: 'san', targets: ['a', 'b'], rows: [], picked: true }, global: { components: comps } })
    expect(w.find('[data-test="reach-test"]').text()).toBe('測連線（勾選 2）')
  })
})

// ---------- 設定頁 ----------
describe('設備範圍設定頁', () => {
  it('載入兩個開關、只有改了才能儲存、PUT 內容正確、返回連結回原頁籤', async () => {
    route.query = { from: 'hmc' }
    const w = mount(DeviceScopeSettings, opts)
    await flush((p: any) => (p.url === '/api/device-scope/settings' ? { device_scope_layers: false, existence_device_evidence: false } : {}))
    expect((w.find('[data-test="ds-save"]').element as HTMLButtonElement).disabled).toBe(true)
    expect(w.find('[data-test="ds-back"]').attributes('data-to')).toBe(JSON.stringify('/v2/collect?tab=hmc'))
    await w.find('[data-test="ds-layers"]').setValue(true)
    expect((w.find('[data-test="ds-save"]').element as HTMLButtonElement).disabled).toBe(false)
    await w.find('form').trigger('submit')
    await flushPromises()
    const put = pending.find(p => p.opts?.method === 'PUT')!
    expect(put.url).toBe('/api/device-scope/settings')
    expect(put.opts.body).toEqual({ device_scope_layers: true, existence_device_evidence: false })
    pending.splice(pending.indexOf(put), 1); put.resolve({ ok: true })
    await flush((p: any) => ({ device_scope_layers: true, existence_device_evidence: false }))
    expect((w.find('[data-test="ds-save"]').element as HTMLButtonElement).disabled).toBe(true)
  })
  it('載入失敗要顯示原因', async () => {
    const w = mount(DeviceScopeSettings, opts)
    await flushPromises(); pending.splice(0)[0].reject({ data: { detail: '沒有權限' } }); await flushPromises()
    expect(w.find('[data-test="ds-err"]').text()).toContain('沒有權限')
  })
})

// ---------- 6.2 頁首 ----------
describe('6.2 頁首一行結論與要你處理', () => {
  const Collect = () => import('../pages/v2/collect.vue').then(m => m.default)
  async function page(bodies: Record<string, any>) {
    vi.stubGlobal('definePageMeta', () => {})
    vi.stubGlobal('useRouter', () => ({ replace: () => {} }))
    vi.stubGlobal('useApi', () => ({ apiFetch: async (url: string) => bodies[url] ?? { items: [], total: 0, collected: 0 } }))
    const C = await Collect()
    const V2Page = defineComponent({ props: ['modelValue', 'tabs', 'width'], setup(_p, { slots }) { return () => h('div', [slots.title?.(), slots.conclusion?.(), slots.tab?.()]) } })
    const w = mount(defineComponent({ render: () => h(Suspense, null, { default: () => h(C) }) }),
      { global: { components: { V2Page, InfoNote: pass, NuxtLink: Link, ClientOnly: pass, V2San: pass, V2SanFabric: pass, V2Flash: pass, V2Vios: pass, V2Hmc: pass } } })
    await flushPromises(); await flushPromises()
    return w
  }
  const sanBody = layered(ITEMS(), { ...HDR, work: 23, work_collected: 3, uncollected: 20 })
  it('開三層：已收集 3／待處理 23 台、SAN 交換器 20 台未收集；疑似沒在用不進要你處理', async () => {
    const w = await page({ '/api/san/switches': sanBody })
    expect(w.find('[data-testid="collect-concl"]').text()).toContain('SAN 已收集 3／待處理 23 台')
    expect(w.find('[data-testid="collect-todo"]').text()).toContain('SAN 交換器 20 台未收集')
    expect(w.find('[data-testid="collect-todo"]').text()).not.toContain('疑似')
  })
  it('失敗筆數不算疑似沒在用與退役', async () => {
    const items = ITEMS().map(i => ({ ...i, status: '失敗' }))
    const w = await page({ '/api/flash/systems': { ...layered(items, { ...HDR, work: 4, work_collected: 1, uncollected: 0 }) } })
    expect(w.find('[data-testid="collect-todo"]').text()).toContain('IBM FlashSystem 4 台上次收集失敗')
  })
  it('開關關：跟改前一樣（已收集 x／共 N 台、共−已收）', async () => {
    const w = await page({ '/api/san/switches': { items: [], total: 35, collected: 4 } })
    expect(w.find('[data-testid="collect-concl"]').text()).toContain('SAN 已收集 4／35 台')
    expect(w.find('[data-testid="collect-todo"]').text()).toContain('SAN 交換器 31 台未收集')
    expect(w.find('[data-testid="collect-concl"]').text()).not.toContain('待處理')
  })
  it('管理員有「⚙ 設備範圍設定」連結且帶 from；非管理員沒有', async () => {
    const w = await page({})
    expect(w.find('[data-testid="collect-scope-settings"]').attributes('data-to')).toBe(JSON.stringify({ path: '/v2/settings', query: { st: 'identity', sub: 'devicescope', from: 'san' } }))
    auth.isAdmin = false
    const w2 = await page({})
    expect(w2.find('[data-testid="collect-scope-settings"]').exists()).toBe(false)
  })
})

// ---------- 存在等級固定清單 ----------
describe('存在等級固定清單認得 device', () => {
  const read = (f: string) => readFileSync(resolve(__dirname, '..', f), 'utf-8')
  it('每一處寫死的中文對照都有 device（不露出原碼）', () => {
    for (const f of ['components/RackElevation.vue', 'components/SystemMap.vue', 'components/v2/SystemMap.vue', 'pages/datacenter.vue']) expect(read(f), f).toMatch(/device: '設備有回應'/)
    for (const f of ['pages/assets/[serial].vue', 'utils/assetSignals.ts']) expect(read(f), f).toMatch(/device: '設備收集／測連線有回應'/)
    for (const f of ['components/v2/Existence.vue', 'pages/existence.vue']) {
      const s = read(f)
      expect(s, f).toContain("'scan', 'device', 'cia_only'")
      expect(s, f).toContain("lv !== 'device' || !!s.value?.level_label?.device")     // 開關關（後端沒回 device 標籤）不多一格、不多一個 0
    }
  })
})

// ---------- B2：查證清單、登記資料、匯出、孤兒確認、頁首併行 ----------
const CK = (extra: any[] = []) => [
  { source: 'dynassets', label: 'DY 資產', source_latest: '2026-12-19 09:00:00', seen: false, seen_at: null, seen_before_at: null, stale: false },
  { source: 'vcenter', label: 'vCenter', source_latest: null, seen: false, seen_at: null, seen_before_at: null, stale: false },
  { source: 'scan', label: '網路掃描', source_latest: '2026-12-19 02:00:00', seen: false, seen_at: null, seen_before_at: null, stale: true, covered: true },
  { source: 'collect', label: '納管收集（收集帳號）', source_latest: null, seen: false, seen_at: null, seen_before_at: null, stale: false },
  { source: 'device_collect', label: '6.2 收集成功', source_latest: '2026-12-18 08:00:00', seen: true, seen_at: '2026-12-18 08:00:00', seen_before_at: null, stale: false },
  { source: 'device_reach', label: '測連線', source_latest: '2026-12-17 10:00:00', seen: false, seen_at: null, seen_before_at: '2026-12-16 10:00:00', stale: false }, ...extra]
const REG = { serials: ['CIA-77'], hostnames: ['sw-new'], ips: ['10.99.3.3'], rows: [{ asset_serial: 'CIA-77', hostname: 'sw-new', ip: '10.99.3.3', custodian: '王小明' }, { asset_serial: 'CIA-78', hostname: 'sw-new2', ip: '10.99.3.3' }] }
const withChecked = () => { const it = mkItem('10.99.3.3', 'suspect', 'cia_only_scanned_absent', {}, { checked: CK(), registered_as: REG, segments: [{ ip: '10.99.3.3', covered: true, fresh: true, stale_days: 30, net: '10.99.3.0/24', scanned_at: '2026-12-19 02:00:00', alive_others: 12 }, { ip: '10.99.4.4', covered: true, fresh: false, stale_days: 30, net: '10.99.4.0/24', scanned_at: '2026-10-01 02:00:00', alive_others: 3 }, { ip: '10.99.5.5', covered: false, fresh: null, stale_days: 30 }] }); return [it, mkItem('10.99.2.9', 'in_use', 'level_scan', { collected: true })] }

describe('B2 查證清單（basis.checked）', () => {
  it('四種結果：看到／沒看到／以前看過現在沒看到／沒查過；沒查過不算沒看到', () => {
    const c = CK()
    expect(checkResult(c[4])).toMatchObject({ kind: 'seen', text: '看到', at: '2026-12-18 08:00:00' })
    expect(checkResult(c[0])).toMatchObject({ kind: 'unseen', text: '沒看到' })
    expect(checkResult(c[5])).toMatchObject({ kind: 'before', at: '2026-12-16 10:00:00' })
    expect(checkResult(c[1])).toMatchObject({ kind: 'never', text: '沒查過' })
    expect(checkResult(c[1]).text).not.toBe(checkResult(c[0]).text)
  })
  it('主表匯出的來源欄文字', () => {
    const c = CK()
    expect(checkCell(c[4])).toBe('看到 2026-12-18 08:00:00')
    expect(checkCell(c[0])).toBe('沒看到（最近一次查 2026-12-19 09:00:00）')
    expect(checkCell(c[2])).toContain('過期')
    expect(checkCell(c[5])).toBe('以前看過 2026-12-16 10:00:00')
    expect(checkCell(c[1])).toBe('沒查過')
  })
  it('網段近期掃描涵蓋分三種', () => {
    expect(segCover({ covered: true, fresh: true })).toBe('有')
    expect(segCover({ covered: true, fresh: false, stale_days: 30 })).toBe('掃過但已超過 30 天')
    expect(segCover({ covered: false })).toBe('沒掃過')
  })
  it('依據面板：每個來源一列；沒查過用灰字、跟沒看到不同字；過期標在最近一次查旁；登記資料全列、保管人有值才出欄', async () => {
    route.query = { sc: 'suspect' }
    const w = mount(San, opts)
    await flush(reply('san', layered(withChecked())))
    await w.find('[data-test="scope-10.99.3.3"]').trigger('click')
    await flushPromises()
    const b = w.find('[data-test="basis"]')
    expect(b.findAll('[data-prefix="E"] .row').length).toBe(6)
    expect(b.find('[data-test="chk-vcenter"]').text()).toBe('沒查過')
    expect(b.find('[data-test="chk-vcenter"]').classes()).toContain('never')
    expect(b.find('[data-test="chk-dynassets"]').text()).toBe('沒看到')
    expect(b.find('[data-test="chk-dynassets"]').classes()).not.toContain('never')
    expect(b.find('[data-test="chk-device_reach"]').text()).toBe('以前看過、現在沒看到')
    expect(b.find('[data-test="chk-scan"]').element.closest('.row')!.textContent).toContain('過期')
    const reg = tableCalls.filter(c => c.prefix === 'R').at(-1)!
    expect(reg.rows.length).toBe(2)
    expect(reg.cols.map((c: any) => c.label)).toEqual(['資產序號', '登記主機名', '登記位址', '保管人'])
    const seg = b.findAll('[data-prefix="N"] .c-cover_text').map((x: any) => x.text())
    expect(seg).toEqual(['有', '掃過但已超過 30 天', '沒掃過'])
  })
  it('舊後端沒有 checked：退回原本的證據表，也沒有登記資料區', async () => {
    route.query = { sc: 'suspect' }
    const it = mkItem('10.99.3.3', 'suspect', 'cia_only_scanned_absent', {}, { evidence: [{ label: '6.2 收集成功', at: '2026-12-18 08:00:00' }] })
    const w = mount(San, opts)
    await flush(reply('san', layered([it], { ...HDR, n_active: 1, in_use: 0, pending: 0, suspect: 1, work: 0 })))
    await w.find('[data-test="scope-10.99.3.3"]').trigger('click')
    const b = w.find('[data-test="basis"]')
    expect(b.find('[data-prefix="E"] .c-label').text()).toContain('6.2 收集成功')
    expect(b.find('[data-prefix="R"]').exists()).toBe(false)
  })
  it('人工確認那行不再寫「照什麼對上」（後端只剩 key）；歷史照常顯示', async () => {
    const it = mkItem('10.99.1.5', 'in_use', 'mark_in_use', {}, { mark: { state: 'in_use', state_label: '確定在用', by: 'admin', at: '2026-12-20 09:00:00', note: '', key: 'k', matched_by: 'key' } })
    const w = mount(San, opts)
    await flush(reply('san', layered([it])))
    await w.find('[data-test="scope-10.99.1.5"]').trigger('click')
    expect(w.find('[data-test="basis-matched"]').exists()).toBe(false)
    expect(w.find('[data-test="basis-mark"]').text()).not.toContain('對上')
    const hs = pending.filter(p => p.url.startsWith('/api/device-scope/marks/history'))
    expect(hs.length).toBe(1)                                                    // 只傳這一列的 scope_key，後端會串到舊鍵紀錄
    expect(hs[0].url).toContain('key=k-10.99.1.5')
    for (const h of hs) { h.resolve({ items: [{ id: 1, action: 'rematch', state: 'in_use', acted_at: '2026-12-20 09:30:00', acted_by: 'system', note: '登記變動後重新對上' }] }); pending.splice(pending.indexOf(h), 1) }
    await flushPromises()
    const hist = tableCalls.filter(c => c.prefix === 'H').at(-1)!
    expect(hist.rows[0].act_text).toBe('重新對上')
  })
})

describe('B2 匯出', () => {
  it('主表匯出：登記的資產序號＋每個來源一欄；來源由 checked 動態湊，沒見過的來源也有欄', async () => {
    const extra = [{ source: 'brand_new_src', label: '新來源', source_latest: null, seen: false, seen_at: null }]
    const items = withChecked(); items[0].basis.checked = CK(extra)
    tableCalls.length = 0
    const w = mount(San, opts)
    await flush(reply('san', layered(items)))
    route.query = { sc: 'suspect' }
    await flushPromises()
    const t = tableCalls.filter(c => c.prefix === 'S').at(-1)!
    const ks = t.exportCols!.map((c: any) => c.k)
    expect(ks).toEqual(['basis_text', 'reg_serial', 'chk_dynassets', 'chk_vcenter', 'chk_scan', 'chk_collect', 'chk_device_collect', 'chk_device_reach', 'chk_brand_new_src'])
    expect(t.exportCols!.find((c: any) => c.k === 'chk_vcenter')!.label).toBe('查證：vCenter')
    const row = t.rows.find((r: any) => r.ip === '10.99.3.3')
    expect(row.reg_serial).toBe('CIA-77')
    expect(row.chk_vcenter).toBe('沒查過')
    expect(row.chk_device_collect).toBe('看到 2026-12-18 08:00:00')
    expect(checkSources(items).map(x => x.source)).toContain('brand_new_src')
    expect(w.exists()).toBe(true)
  })
  it('匯出這台的查證結果：一個檔、檔名帶設備名與日期、每個來源一列、含登記資料與匯出時間', async () => {
    route.query = { sc: 'suspect' }
    const w = mount(San, opts)
    await flush(reply('san', layered(withChecked())))
    await w.find('[data-test="scope-10.99.3.3"]').trigger('click')
    await flushPromises()
    await w.find('[data-test="basis-export"]').trigger('click')
    await flushPromises()
    expect(exported.length).toBe(1)
    const x = exported[0]
    expect(x.title).toMatch(/^dev-10\.99\.3\.3_查證結果_\d{4}-\d{2}-\d{2}$/)
    const sec = (n: string) => x.rows.filter(r => r[0] === n)
    expect(sec('查證結果').length).toBe(6)
    expect(sec('登記資料').length).toBe(2)
    expect(sec('登記資料')[0].join('|')).toContain('CIA-77')
    expect(sec('登記資料')[0].join('|')).toContain('保管人 王小明')
    expect(sec('設備').map(r => r[1])).toEqual(['設備名', '位址', '範圍', '判定依據', '匯出時間'])
    expect(sec('所在網段').length).toBe(3)
    expect(sec('查證結果').find(r => r[1] === 'vCenter')![2]).toBe('沒查過')
  })
  it('deviceReport 沒有登記時寫明，不空著', () => {
    const r = deviceReport(mkItem('10.99.1.1', 'pending', 'cia_only_segment_unscanned', {}, { checked: CK() }), 'n', '待確認', '2026-12-20 10:00:00')
    expect(r.rows.some(x => x[0] === '登記資料' && x[1].includes('沒有這台的登記'))).toBe(true)
  })
})

describe('B2 頁首併行、孤兒確認、新範圍', () => {
  it('帳與範圍切換在同一行（同一個 line 容器）；批次鈕沒勾選不出現', async () => {
    const w = mount(San, opts)
    await flush(reply('san', layered()))
    const line = w.find('[data-test="dsb-eq"]')
    expect(line.find('[data-test="dsb-sw-work"]').exists()).toBe(true)
    expect(line.find('[data-test="dsb-eqtext"]').exists()).toBe(true)
    expect(line.find('[data-test="dsb-work"]').exists()).toBe(true)
    expect(w.findAll('.dsb .line').length).toBe(1)
    expect(w.find('[data-test="mk-batch"]').exists()).toBe(false)
  })
  it('對不到機器的人工確認：頁首有數字、點開清單、可取消（走 /marks/clear，keys 放 scope_key）', async () => {
    const w = mount(San, opts)
    await flush(reply('san', layered(ITEMS(), { ...HDR, orphan_marks: 1, scan_stale: 2 })))
    expect(w.find('[data-test="dsb-orphan_marks"]').text()).toContain('1')
    expect(w.find('[data-test="dsb-scan_stale"]').text()).toContain('2')
    await w.find('[data-test="dsb-orphan_marks"]').trigger('click')
    await flushPromises()
    const req = pending.find(p => p.url === '/api/san/switches?scope=orphan_marks')!
    expect(req).toBeDefined()
    req.resolve({ items: [{ scope_key: 'gone|10.99.8.1', kind: 'san', state: 'in_use', state_label: '確定在用', note: '申請中', by: 'admin', at: '2026-12-19 10:00:00', serials: ['CIA-1'], addrs: ['10.99.8.1'] }] }); pending.splice(pending.indexOf(req), 1)
    await flushPromises()
    const d = w.find('[data-test="dsb-drill"]')
    expect(d.text()).toContain('gone|10.99.8.1')
    await d.find('[data-test="orphan-clear-gone|10.99.8.1"]').trigger('click')
    expect(w.find('[data-test="mk-dialog"]').text()).toContain('取消人工確認')
    await w.find('[data-test="mk-submit"]').trigger('click')
    await flushPromises()
    const post = pending.find(p => p.url === '/api/device-scope/marks/clear')!
    expect(post.opts.body).toEqual({ kind: 'san', keys: ['gone|10.99.8.1'], orphan: true })   // 孤兒清單的取消只清那一筆
  })
  it('頁首沒有孤兒與過期時，不多出任何東西（舊後端也一樣）', async () => {
    const w = mount(San, opts)
    await flush(reply('san', layered()))
    expect(w.find('[data-test="dsb-orphan"]').exists()).toBe(false)
    expect(w.find('[data-test="dsb-stale"]').exists()).toBe(false)
  })
  it('新理由碼 cia_only_segment_scan_stale：範圍欄寫只有 CIA・待確認，提示字用後端白話', async () => {
    const it = mkItem('10.99.6.6', 'pending', 'cia_only_segment_scan_stale', {}, { reason_text: '網段最近掃描 2026-10-01，已超過 30 天，系統無法判斷' })
    const w = mount(San, opts)
    await flush(reply('san', layered([it], { ...HDR, n_active: 1, in_use: 0, pending: 1, suspect: 0, work: 1 })))
    const b = w.find('[data-test="scope-10.99.6.6"]')
    expect(b.text()).toBe('只有 CIA・待確認')
    expect(b.attributes('title')).toContain('已超過 30 天')
  })
  it('一次超過 500 台後端回 400：把後端的字原樣顯示在確認框', async () => {
    const w = mount(San, opts)
    await flush(reply('san', layered()))
    await w.find('[data-test="scope-10.99.1.5"]').trigger('click')
    await w.find('[data-test="basis-in"]').trigger('click')
    await w.find('[data-test="mk-submit"]').trigger('click')
    await flushPromises()
    const post = pending.find(p => p.url === '/api/device-scope/marks')!
    pending.splice(pending.indexOf(post), 1); post.reject({ data: { detail: '一次最多 500 台，這次 612 台' } })
    await flushPromises()
    expect(w.find('[data-test="mk-err"]').text()).toContain('一次最多 500 台，這次 612 台')
  })
  it('孤兒清單：同位址現在是哪一台有值才多一欄；沒有就沒有這欄', async () => {
    for (const withNow of [true, false]) {
      pending = []
      const w = mount(San, opts)
      await flush(reply('san', layered(ITEMS(), { ...HDR, orphan_marks: 1 })))
      await w.find('[data-test="dsb-orphan_marks"]').trigger('click')
      await flushPromises()
      const req = pending.find(p => p.url === '/api/san/switches?scope=orphan_marks')!
      req.resolve({ items: [{ scope_key: 'gone|10.99.8.1', state_label: '確定在用', serials: [], addrs: ['10.99.8.1'], ...(withNow ? { same_addr_now: { scope_key: 'new|10.99.8.1', hostname: 'sw-new', serials: ['CIA-9', 'CIA-10'] } } : {}) }] }); pending.splice(pending.indexOf(req), 1)
      await flushPromises()
      const cols = tableCalls.filter(c => c.prefix === 'X').at(-1)!
      expect(cols.cols.some((c: any) => c.k === 'now_text')).toBe(withNow)
      if (withNow) expect(cols.rows[0].now_text).toBe('sw-new（CIA-9、CIA-10）')
      w.unmount()
    }
  })
  it('依據面板：同一台另有確認時列出「這台另有 N 筆確認」；沒有 others 不出這一行', async () => {
    const mark = { state: 'in_use', state_label: '確定在用', by: 'a', at: '2026-12-20 09:00:00', note: '', key: 'k', matched_by: 'key' }
    const withOthers = mkItem('10.99.1.5', 'in_use', 'mark_in_use', {}, { mark: { ...mark, others: [{ key: 'k2', state: 'not_in_use', note: '重複登記那列', by: 'b', at: '2026-12-19 08:00:00' }] } })
    const w = mount(San, opts)
    await flush(reply('san', layered([withOthers])))
    await w.find('[data-test="scope-10.99.1.5"]').trigger('click')
    expect(w.find('[data-test="basis-others"]').text()).toContain('這台另有 1 筆確認')
    expect(w.find('[data-test="basis-others"]').text()).toContain('重複登記那列')
    const plainMk = mkItem('10.99.1.6', 'in_use', 'mark_in_use', {}, { mark })
    const w2 = mount(San, opts)
    await flush(reply('san', layered([plainMk])))
    await w2.find('[data-test="scope-10.99.1.6"]').trigger('click')
    expect(w2.find('[data-test="basis-others"]').exists()).toBe(false)
  })
  it('取消確認提示字：affected＝清掉幾「筆」確認（不是幾台）；skipped 有值照實寫沒有對上的確認', async () => {
    const run = async (body: any) => {
      pending = []; toasts.length = 0
      const it = mkItem('10.99.1.5', 'in_use', 'mark_in_use', {}, { mark: { state: 'in_use', state_label: '確定在用', by: 'a', at: 't', note: '' } })
      const w = mount(San, opts)
      await flush(reply('san', layered([it])))
      await w.find('[data-test="scope-10.99.1.5"]').trigger('click')
      await w.find('[data-test="basis-clear"]').trigger('click')
      await w.find('[data-test="mk-submit"]').trigger('click')
      await flushPromises()
      const post = pending.find(p => p.url === '/api/device-scope/marks/clear')!
      pending.splice(pending.indexOf(post), 1); post.resolve(body)
      await flushPromises()
      expect(w.find('[data-test="mk-err"]').exists()).toBe(false)
      expect(w.find('[data-test="mk-dialog"]').exists()).toBe(false)
      w.unmount()
      return toasts.at(-1)!
    }
    expect(await run({ affected: 2, keys: ['a', 'b'], skipped: [] })).toBe('已取消人工確認：清掉 2 筆確認')
    expect(await run({ affected: 1, keys: ['a'], skipped: ['x', 'y'] })).toBe('已取消人工確認：清掉 1 筆確認（2 台沒有對上的確認）')
    expect(await run({ affected: 0, keys: [], skipped: ['k-10.99.1.5'] })).toBe('已取消人工確認：清掉 0 筆確認（這台沒有對上的確認）')
  })
  it('確定在用提示字：rejected（{key, reason}，舊後端是鍵字串）有值時每台的原因都顯示，不吞掉', async () => {
    const it = mkItem('10.99.1.5', 'pending', 'cia_only_segment_unscanned')
    const w = mount(San, opts)
    await flush(reply('san', layered([it])))
    await w.find('[data-test="scope-10.99.1.5"]').trigger('click')
    await w.find('[data-test="basis-in"]').trigger('click')
    await w.find('[data-test="mk-submit"]').trigger('click')
    await flushPromises()
    const post = pending.find(p => p.url === '/api/device-scope/marks')!
    pending.splice(pending.indexOf(post), 1); post.resolve({ affected: 1, keys: ['k-10.99.1.5'], rejected: [{ key: 'gone-1', reason: '找不到這台（可能已改名、退役或被別人改過），請重新整理' }, 'gone-2'], rejected_keys: ['gone-1', 'gone-2'], state: 'in_use' })
    await flushPromises()
    expect(toasts.at(-1)).toBe('已確定在用：1 台（2 台沒寫入（gone-1：找不到這台（可能已改名、退役或被別人改過），請重新整理；gone-2））')   // 每台的原因都顯示，不只顯示鍵
  })
  it('同位址現在是：沒有主機名與序號就退回機器鍵', async () => {
    const w = mount(San, opts)
    await flush(reply('san', layered(ITEMS(), { ...HDR, orphan_marks: 1 })))
    await w.find('[data-test="dsb-orphan_marks"]').trigger('click')
    await flushPromises()
    const req = pending.find(p => p.url === '/api/san/switches?scope=orphan_marks')!
    req.resolve({ items: [{ scope_key: 'gone|10.99.8.2', state_label: '確定在用', serials: [], addrs: [], same_addr_now: { scope_key: 'new|10.99.8.2', hostname: null, serials: [] } }] }); pending.splice(pending.indexOf(req), 1)
    await flushPromises()
    expect(tableCalls.filter(c => c.prefix === 'X').at(-1)!.rows[0].now_text).toBe('new|10.99.8.2')
  })
  it('collect.vue：孤兒確認進「要你處理」，查看帶 od=orphan_marks', () => {
    const src = readFileSync(resolve(__dirname, '../pages/v2/collect.vue'), 'utf8')
    expect(src).toContain("od: 'orphan_marks'")
    expect(src).toContain('人工確認對不到機器')
    expect(src).toContain('webit3:device-scope-changed')                          // 取消確認後頁首結論與要你處理重算
    expect(readFileSync(resolve(__dirname, '../composables/useDeviceScope.ts'), 'utf8')).toContain('webit3:device-scope-changed')
  })
})

// ---------- B4：人工確認跟現況衝突（後端 A5） ----------
const ALIVE_MARK = { state: 'not_in_use', state_label: '確認沒在用', by: 'admin', at: '2026-12-19 09:00:00', note: '已報廢', key: 'k-10.99.1.5', matched_by: 'key', effective: false, conflict: 'alive', conflict_source: 'device_collect', conflict_at: '2026-12-20 08:30:00', conflict_text: '6.2 收集 12-20 成功收到這台', others: [] }
const CONTRA_MARK = { state: null, state_label: null, by: null, at: null, note: null, key: null, matched_by: null, effective: false, conflict: 'contradict', conflict_source: null, conflict_at: null,
  others: [{ key: 'k-a', state: 'in_use', note: '現場看到', by: 'a1', at: '2026-12-18 10:00:00' }, { key: 'k-b', state: 'not_in_use', note: '已搬走', by: 'b1', at: '2026-12-19 11:00:00' }] }
const aliveItem = () => mkItem('10.99.1.5', 'in_use', 'level_device', {}, { mark: { ...ALIVE_MARK }, checked: [{ source: 'device_collect', label: '6.2 收集成功', source_latest: '2026-12-20 08:30:00', seen: true, seen_at: '2026-12-20 08:30:00' }] })
const contraItem = () => mkItem('10.99.1.6', 'pending', 'cia_only_segment_unscanned', {}, { mark: JSON.parse(JSON.stringify(CONTRA_MARK)) })
const openOd = async (w: any, items: any[]) => {
  await flush(reply('san', layered(ITEMS(), { ...HDR, mark_conflicts: items.length })))
  await w.find('[data-test="dsb-mark_conflicts"]').trigger('click')
  await flushPromises()
  const req = pending.find(p => p.url === '/api/san/switches?scope=mark_conflicts')!
  req.resolve({ items }); pending.splice(pending.indexOf(req), 1)
  await flushPromises()
}
describe('B4 人工確認跟現況衝突', () => {
  it('頁首可點數字＋清單：欄位、兩種原因白話、矛盾時兩筆都列、操作開依據面板', async () => {
    const w = mount(San, opts)
    await openOd(w, [aliveItem(), contraItem()])
    expect(w.find('[data-test="dsb-mark_conflicts"]').text()).toContain('2')
    const t = tableCalls.filter(c => c.prefix === 'X').at(-1)!
    expect(t.cols.map((c: any) => c.label)).toEqual(['設備', '原本的確認', '衝突原因', '操作'])
    expect(t.exportName).toContain('人工確認跟現況衝突')
    expect(t.rows[0].origin_text).toBe('確認沒在用（admin，2026-12-19 09:00:00）')
    expect(t.rows[0].conflict_text).toBe('之後又有來源看到它（6.2 收集 12-20 成功收到這台）')
    expect(t.rows[1].origin_text).toBe('確定在用（a1，2026-12-18 10:00:00）；確認沒在用（b1，2026-12-19 11:00:00）')
    expect(t.rows[1].conflict_text).toContain('互相矛盾')
    await w.find('[data-test="conflict-open-10.99.1.5"]').trigger('click')
    expect(w.find('[data-test="basis"]').exists()).toBe(true)
  })
  it('頁首沒有衝突（或舊後端沒這個欄位）就沒有這個入口', async () => {
    const w = mount(San, opts)
    await flush(reply('san', layered()))
    expect(w.find('[data-test="dsb-mark_conflicts"]').exists()).toBe(false)
  })
  it('依據面板：alive 寫明不生效與原因、來源白話名與時間；兩顆重新確認＋取消；範圍欄旁有小標、不寫人工', async () => {
    const w = mount(San, opts)
    await flush(reply('san', layered([aliveItem()])))
    expect(w.find('[data-test="scope-10.99.1.5"]').text()).toBe('在用')          // 不寫「人工：確認沒在用」，照系統判定
    expect(w.find('[data-test="ineff-10.99.1.5"]').text()).toBe('確認不生效')
    await w.find('[data-test="ineff-10.99.1.5"]').trigger('click')
    const c = w.find('[data-test="basis-conflict"]')
    expect(c.text()).toContain('這筆確認目前不生效')
    expect(c.text()).toContain('之後又有來源看到它（6.2 收集 12-20 成功收到這台）')
    expect(w.find('[data-test="basis-kv"]').text()).not.toContain('人工：')
    expect(w.find('[data-test="basis-ineffective"]').exists()).toBe(true)
    expect(w.find('[data-test="basis-in"]').text()).toBe('重新確認：確定在用')
    expect(w.find('[data-test="basis-out"]').text()).toBe('重新確認：確認沒在用')
    expect(w.find('[data-test="basis-clear"]').exists()).toBe(true)
    // 設備列／面板的取消不帶 orphan（清這一組全部）
    await w.find('[data-test="basis-clear"]').trigger('click')
    await w.find('[data-test="mk-submit"]').trigger('click')
    await flushPromises()
    const post = pending.find(p => p.url === '/api/device-scope/marks/clear')!
    expect(post.opts.body).toEqual({ kind: 'san', keys: ['k-10.99.1.5'] })
  })
  it('依據面板：contradict 列出每一筆；seen_sources_at_mark 已拿掉，後端就算還帶也不顯示', async () => {
    const w = mount(San, opts)
    await flush(reply('san', layered([contraItem()])))
    await w.find('[data-test="ineff-10.99.1.6"]').trigger('click')
    const items = w.findAll('[data-test="basis-conflict-item"]').map((x: any) => x.text())
    expect(items.length).toBe(2)
    expect(items[0]).toContain('確定在用・a1'); expect(items[1]).toContain('確認沒在用・b1・2026-12-19 11:00:00・備註：已搬走')
    expect(w.find('[data-test="basis-conflict"]').text()).toContain('互相矛盾')
    expect(w.find('[data-test="basis-seen-at-mark"]').exists()).toBe(false)
    expect(w.find('[data-test="basis-mark"]').exists()).toBe(false)           // 矛盾時沒有主確認那一行
    expect(w.find('[data-test="basis-in"]').exists() && w.find('[data-test="basis-out"]').exists()).toBe(true)
    const it2 = contraItem(); (it2.basis.mark as any).seen_sources_at_mark = ['device_collect', 'vcenter']
    const w2 = mount(San, opts)
    await flush(reply('san', layered([it2])))
    await w2.find('[data-test="ineff-10.99.1.6"]').trigger('click')
    expect(w2.find('[data-test="basis"]').text()).not.toContain('標記當時')
  })
  it('範圍欄：effective=false 時不寫「人工：…」，照系統判定；生效的照舊寫人工', () => {
    const bad = mkItem('1', 'pending', 'mark_not_in_use', {}, { mark: { ...ALIVE_MARK } })
    expect(scopeText(bad)).toBe('待確認')
    const ok = mkItem('1', 'suspect', 'mark_not_in_use', {}, { mark: { ...ALIVE_MARK, effective: true, conflict: null } })
    expect(scopeText(ok)).toBe('人工：確認沒在用')
    const old = mkItem('1', 'suspect', 'mark_not_in_use', {}, { mark: { state: 'not_in_use' } })           // 舊後端沒有 effective 欄位 → 當生效
    expect(scopeText(old)).toBe('人工：確認沒在用')
    expect(markOriginText(mkItem('1', 'in_use', 'x'))).toBe(''); expect(markConflictText(mkItem('1', 'in_use', 'x'))).toBe('')
  })
  it('孤兒清單：多「原因」欄與「同鍵現在是」欄（有值才出）；取消帶 orphan:true', async () => {
    for (const withKey of [true, false]) {
      pending = []
      const w = mount(San, opts)
      await flush(reply('san', layered(ITEMS(), { ...HDR, orphan_marks: 1 })))
      await w.find('[data-test="dsb-orphan_marks"]').trigger('click')
      await flushPromises()
      const req = pending.find(p => p.url === '/api/san/switches?scope=orphan_marks')!
      req.resolve({ items: [{ scope_key: 'old|10.99.8.1', state_label: '確認沒在用', serials: [], addrs: [], reason: 'registration_changed', reason_text: '登記變了，請重新確認',
        ...(withKey ? { same_key_now: { scope_key: 'old|10.99.8.1', hostname: 'sw-now', serials: ['CIA-7', 'CIA-8'] } } : {}) }] }); pending.splice(pending.indexOf(req), 1)
      await flushPromises()
      const t = tableCalls.filter(c => c.prefix === 'X').at(-1)!
      expect(t.cols.some((c: any) => c.label === '原因')).toBe(true)
      expect(t.rows[0].reason_text).toBe('登記變了，請重新確認')
      expect(t.cols.some((c: any) => c.k === 'key_now_text')).toBe(withKey)
      if (withKey) expect(t.rows[0].key_now_text).toBe('sw-now（CIA-7、CIA-8）')
      await w.find('[data-test="orphan-clear-old|10.99.8.1"]').trigger('click')
      await w.find('[data-test="mk-submit"]').trigger('click')
      await flushPromises()
      expect(pending.find(p => p.url === '/api/device-scope/marks/clear')!.opts.body).toEqual({ kind: 'san', keys: ['old|10.99.8.1'], orphan: true })
      w.unmount()
    }
  })
  it('collect.vue：衝突進「要你處理」，查看帶 od=mark_conflicts', () => {
    const src = readFileSync(resolve(__dirname, '../pages/v2/collect.vue'), 'utf8')
    expect(src.split("od: 'mark_conflicts'").length - 1).toBe(4)       // SAN／FlashSystem／HMC／VIOS 各一項
    expect(src).toContain('人工確認跟現況衝突')
  })
})

// ---------- B5：跟上人工確認的新規則（後端 A7） ----------
const CAN = (extra: any = {}) => ({ can_mark_not_in_use: true, cannot_reason: null, ...extra })
const CANNOT_DY = '6.2 收集 12-18 成功收到這台；不能標沒在用，若來源有誤請先更正來源'
const NO_SERIAL = '這台沒有資產序號，無法確認是哪一台'
const unmarked = (ip: string, layer: any, reason: string, basis: any, extra: any = {}) => mkItem(ip, layer, reason, extra, basis)
describe('B5 確認沒在用的限制與新字樣', () => {
  it('can_mark_not_in_use=false：按鈕停用（disabled＋停用樣式）並寫出後端原因；確定在用不受影響', async () => {
    const it = unmarked('10.99.1.5', 'in_use', 'level_device', { can_mark_not_in_use: false, cannot_reason: CANNOT_DY })
    const w = mount(San, opts)
    await flush(reply('san', layered([it])))
    await w.find('[data-test="scope-10.99.1.5"]').trigger('click')
    const out = w.find('[data-test="basis-out"]')
    expect(out.attributes('disabled')).toBeDefined()
    expect(out.classes()).toContain('off')
    expect(out.text()).toContain('⊘')                                         // 停用時按鈕前綴禁止符號，一眼看得出
    expect(out.element.parentElement!.classList.contains('outblk')).toBe(true)  // 原因句跟按鈕同一個區塊
    expect(out.element.parentElement!.querySelector('[data-test="basis-cannot"]')).not.toBeNull()
    expect(w.find('[data-test="basis-cannot"]').text()).toBe(CANNOT_DY)
    expect(w.find('[data-test="basis-in"]').attributes('disabled')).toBeUndefined()
    await out.trigger('click')
    expect(w.find('[data-test="mk-dialog"]').exists()).toBe(false)
  })
  it('沒登記設備：原因是沒有資產序號，確定在用可按', async () => {
    const it = unmarked('10.99.1.6', 'pending', 'unregistered_attempt_only', { registered: false, can_mark_not_in_use: false, cannot_reason: NO_SERIAL })
    const w = mount(San, opts)
    await flush(reply('san', layered([it])))
    await w.find('[data-test="scope-10.99.1.6"]').trigger('click')
    expect(w.find('[data-test="basis-cannot"]').text()).toBe(NO_SERIAL)
    expect(w.find('[data-test="basis-out"]').attributes('disabled')).toBeDefined()
    expect(w.find('[data-test="basis-in"]').attributes('disabled')).toBeUndefined()
  })
  it('舊後端沒有 can_mark_not_in_use：按鈕照常可按、沒有原因句', async () => {
    const it = mkItem('10.99.1.5', 'pending', 'cia_only_segment_unscanned')
    expect(canMarkOut(it)).toBe(true); expect(cannotReason(it)).toBe('')
    const w = mount(San, opts)
    await flush(reply('san', layered([it])))
    await w.find('[data-test="scope-10.99.1.5"]').trigger('click')
    expect(w.find('[data-test="basis-out"]').attributes('disabled')).toBeUndefined()
    expect(w.find('[data-test="basis-cannot"]').exists()).toBe(false)
    await w.find('[data-test="basis-out"]').trigger('click')
    expect(w.find('[data-test="mk-dialog"]').exists()).toBe(true)
  })
  const batchItems = () => [unmarked('10.99.1.5', 'pending', 'cia_only_segment_unscanned', CAN()),
    unmarked('10.99.1.6', 'in_use', 'level_device', { can_mark_not_in_use: false, cannot_reason: CANNOT_DY }),
    unmarked('10.99.1.7', 'pending', 'unregistered_attempt_only', { registered: false, can_mark_not_in_use: false, cannot_reason: NO_SERIAL })]
  it('批次勾 3 台（1 能標、2 不能）：按鈕台數只算能標的、另有 2 台不能標、點開看每台原因、送出只送能標的', async () => {
    const w = mount(San, opts)
    await flush(reply('san', layered(batchItems())))
    for (const ip of ['10.99.1.5', '10.99.1.6', '10.99.1.7']) { await w.find(`[data-ip="${ip}"] .pick`).trigger('change'); await flushPromises() }
    expect(w.find('[data-test="mk-in"]').text()).toBe('確定在用（3）')
    expect(w.find('[data-test="mk-out"]').text()).toBe('確認沒在用（1）')
    expect(w.find('[data-test="mk-blocked"]').text()).toBe('另有 2 台不能標')
    expect(w.find('[data-test="mk-blocked-list"]').exists()).toBe(false)
    await w.find('[data-test="mk-blocked"]').trigger('click')
    const items = w.findAll('[data-test="mk-blocked-item"]').map((x: any) => x.text())
    expect(items.length).toBe(2); expect(items[0]).toContain(CANNOT_DY); expect(items[1]).toContain(NO_SERIAL)
    await w.find('[data-test="mk-out"]').trigger('click')
    await w.find('[data-test="mk-note"]').setValue('機房說沒這台')
    await w.find('[data-test="mk-submit"]').trigger('click')
    await flushPromises()
    const post = pending.find(p => p.url === '/api/device-scope/marks')!
    expect(post.opts.body.keys).toEqual(['k-10.99.1.5'])
    expect(post.opts.body.state).toBe('not_in_use')
  })
  it('批次全部不能標：確認沒在用鈕停用（0）', async () => {
    const w = mount(San, opts)
    await flush(reply('san', layered(batchItems().slice(1))))
    for (const ip of ['10.99.1.6', '10.99.1.7']) { await w.find(`[data-ip="${ip}"] .pick`).trigger('change'); await flushPromises() }
    expect(w.find('[data-test="mk-out"]').text()).toBe('⊘ 確認沒在用（0）')
    expect(w.find('[data-test="mk-out"]').attributes('disabled')).toBeDefined()
  })
  it('後端仍回 rejected [{key, reason}]：每台的原因都顯示', () => {
    expect(rejectedOf([{ key: 'a', reason: '原因A' }, 'b', null])).toEqual([{ key: 'a', reason: '原因A' }, { key: 'b', reason: '' }, { key: '', reason: '' }])
    expect(rejectedOf(undefined)).toEqual([])
  })
  it('寫入回 409：顯示後端的字、關掉視窗並自動重新載入清單，不當一般失敗', async () => {
    const it = mkItem('10.99.1.5', 'pending', 'cia_only_segment_unscanned')
    const w = mount(San, opts)
    await flush(reply('san', layered([it])))
    await w.find('[data-test="scope-10.99.1.5"]').trigger('click')
    await w.find('[data-test="basis-in"]').trigger('click')
    await w.find('[data-test="mk-submit"]').trigger('click')
    await flushPromises()
    const post = pending.find(p => p.url === '/api/device-scope/marks')!
    pending.splice(pending.indexOf(post), 1)
    post.reject({ status: 409, data: { detail: '資料剛被別人改過，請重新整理' } })
    await flushPromises()
    expect(toasts.at(-1)).toBe('沒有寫入：資料剛被別人改過，請重新整理')
    expect(w.find('[data-test="mk-dialog"]').exists()).toBe(false)
    expect(w.find('[data-test="basis"]').exists()).toBe(false)
    expect(pending.some(p => p.url.startsWith('/api/san/switches'))).toBe(true)      // 自動重新載入清單
  })
  it('非 409 的失敗還是留在確認框顯示錯誤，不重新載入', async () => {
    const it = mkItem('10.99.1.5', 'pending', 'cia_only_segment_unscanned')
    const w = mount(San, opts)
    await flush(reply('san', layered([it])))
    await w.find('[data-test="scope-10.99.1.5"]').trigger('click')
    await w.find('[data-test="basis-in"]').trigger('click')
    await w.find('[data-test="mk-submit"]').trigger('click')
    await flushPromises()
    const post = pending.find(p => p.url === '/api/device-scope/marks')!
    pending.splice(pending.indexOf(post), 1)
    post.reject({ status: 500, data: { detail: '伺服器錯' } })
    await flushPromises()
    expect(w.find('[data-test="mk-err"]').text()).toContain('伺服器錯')
    expect(pending.some(p => p.url.startsWith('/api/san/switches'))).toBe(false)
  })
  it('conflict=alive 與 contradict 的字樣；舊值 alive_after_mark 也認得；沒有 conflict_text 時用來源名與時間', () => {
    const a = mkItem('1', 'in_use', 'x', {}, { mark: { ...ALIVE_MARK } })
    expect(markConflictText(a)).toBe('之後又有來源看到它（6.2 收集 12-20 成功收到這台）')
    const noText = mkItem('1', 'in_use', 'x', {}, { mark: { ...ALIVE_MARK, conflict_text: null }, checked: [{ source: 'device_collect', label: '6.2 收集成功' }] })
    expect(markConflictText(noText)).toBe('之後又有來源看到它（6.2 收集成功，2026-12-20 08:30:00）')
    expect(markConflictText(mkItem('1', 'in_use', 'x', {}, { mark: { ...ALIVE_MARK, conflict: 'alive_after_mark' } }))).toContain('之後又有來源看到它')
    expect(markConflictText(mkItem('1', 'in_use', 'x', {}, { mark: JSON.parse(JSON.stringify(CONTRA_MARK)) }))).toContain('互相矛盾')
  })
  it('退役備查的列有 retired_alive：範圍欄多警示小標；頁首多「退役但最近收得到」，點開看 scope=retired_alive 清單', async () => {
    const ra = mkItem('10.99.1.9', 'in_use', 'retired', {}, { retired_alive: { source: 'device_collect', at: '2026-12-18 10:00:00' }, retired_alive_text: '登記是退役，但 12-18 還收得到' })
    ;(ra as any).retired = true
    const w = mount(San, opts)
    await flush(reply('san', layered(ITEMS(), { ...HDR, retired_alive: 2 })))
    expect(w.find('[data-test="dsb-retired_alive"]').text()).toBe('退役但最近收得到 2')
    await w.find('[data-test="dsb-retired_alive"]').trigger('click')
    await flushPromises()
    const req = pending.find(p => p.url === '/api/san/switches?scope=retired_alive')!
    expect(req).toBeDefined()
    req.resolve({ items: [ra, { ...mkItem('10.99.1.10', 'in_use', 'retired'), retired: true }] }); pending.splice(pending.indexOf(req), 1)
    await flushPromises()
    const t = tableCalls.filter(c => c.prefix === 'X').at(-1)!
    expect(t.rows[0].ra_text).toBe('登記是退役，但 12-18 還收得到')
    expect(t.rows[1].ra_text).toBe('')                                                 // 欄位不存在就不顯示
    expect(w.findAll('[data-test="ra-tag"]').length).toBe(1)
    expect(w.find('[data-test="ra-tag"]').text()).toBe('登記是退役，但 12-18 還收得到')
  })
  it('頁首沒有 retired_alive（欄位不存在或 0）：不出現入口；collect.vue 的要你處理有四個設備的項', () => {
    const w = mount(San, opts)
    return flush(reply('san', layered(ITEMS(), { ...HDR, retired_alive: 0 }))).then(async () => {
      expect(w.find('[data-test="dsb-retired_alive"]').exists()).toBe(false)
      const w2 = mount(San, opts)
      await flush(reply('san', layered(ITEMS())))
      expect(w2.find('[data-test="dsb-retired_alive"]').exists()).toBe(false)
      const src = readFileSync(resolve(__dirname, '../pages/v2/collect.vue'), 'utf8')
      expect(src.split("od: 'retired_alive'").length - 1).toBe(4)
      expect(retiredAliveText(mkItem('1', 'in_use', 'x'))).toBe('')
      expect(retiredAliveText(mkItem('1', 'in_use', 'x', {}, { retired_alive: { source: 's', at: 't' } }))).toBe('登記是退役，但最近還收得到')   // 有標記沒有文字：退回通用句
    })
  })
  it('seen_elsewhere（layer=pending）：範圍欄只放短句、依據面板照後端的完整文字', async () => {
    const it = mkItem('10.99.1.8', 'pending', 'seen_elsewhere', {}, { reason_text: 'DY 12-20 的匯入裡有這台；系統看得到這台，不能判成疑似沒在用，先留在待處理' })
    expect(it.layer).toBe('pending'); expect(pickRows([it], 'work').length).toBe(1)
    expect(scopeText(it)).toBe('待確認・另有來源看得到')
    const w = mount(San, opts)
    await flush(reply('san', layered([it])))
    expect(w.find('[data-test="scope-10.99.1.8"]').text()).toBe('待確認・另有來源看得到')
    await w.find('[data-test="scope-10.99.1.8"]').trigger('click')
    expect(w.find('[data-test="basis-reason"]').text()).toBe('DY 12-20 的匯入裡有這台；系統看得到這台，不能判成疑似沒在用，先留在待處理')
  })
  it('設備列取消回 skipped 帶原因字：照實顯示並重新載入清單', async () => {
    expect(skippedReason({ skipped: ['a'], skipped_reason: '找不到這台設備，請重新整理' })).toBe('找不到這台設備，請重新整理')
    expect(skippedReason({ skipped: ['a'], skipped_reason: null })).toBe('')            // 後端沒有要跳過的就是 null
    expect(skippedReason({ skipped: ['a'] })).toBe('')                                   // 舊後端沒有這欄
    const it = mkItem('10.99.1.5', 'in_use', 'mark_in_use', {}, { mark: { state: 'in_use', state_label: '確定在用', by: 'a', at: 't', note: '' } })
    const w = mount(San, opts)
    await flush(reply('san', layered([it])))
    await w.find('[data-test="scope-10.99.1.5"]').trigger('click')
    await w.find('[data-test="basis-clear"]').trigger('click')
    await w.find('[data-test="mk-submit"]').trigger('click')
    await flushPromises()
    const post = pending.find(p => p.url === '/api/device-scope/marks/clear')!
    pending.splice(pending.indexOf(post), 1); post.resolve({ affected: 0, keys: [], skipped: ['k-10.99.1.5'], skipped_reason: '找不到這台設備，請重新整理' })
    await flushPromises()
    expect(toasts.at(-1)).toBe('已取消人工確認：清掉 0 筆確認（找不到這台設備，請重新整理）')
    expect(pending.some(p => p.url.startsWith('/api/san/switches'))).toBe(true)
  })
  it('匯出這台的查證結果：確認不生效時人工確認列寫明目前不生效', () => {
    const rep = deviceReport(mkItem('1', 'in_use', 'x', {}, { mark: { ...ALIVE_MARK } }), 'sw', '', 'now')
    expect(rep.rows.find(r => r[0] === '人工確認')![4]).toContain('目前不生效')
  })
  it('conflict=alive 的設備分層可能是待確認或在用：兩種都留在待處理、範圍欄文字照分層、都有確認不生效小標', async () => {
    const pend = mkItem('10.99.1.5', 'pending', 'cia_only_segment_unscanned', {}, { mark: { ...ALIVE_MARK } })
    const used = mkItem('10.99.1.6', 'in_use', 'level_device', {}, { mark: { ...ALIVE_MARK, key: 'k-10.99.1.6' } })
    expect(pickRows([pend, used], 'work').length).toBe(2)
    expect(scopeText(pend)).toBe('只有 CIA・待確認'); expect(scopeText(used)).toBe('')
    const w = mount(San, opts)
    await flush(reply('san', layered([pend, used])))
    expect(w.find('[data-test="scope-10.99.1.5"]').text()).toBe('只有 CIA・待確認')
    expect(w.find('[data-test="scope-10.99.1.6"]').text()).toBe('在用')
    expect(w.find('[data-test="ineff-10.99.1.5"]').exists() && w.find('[data-test="ineff-10.99.1.6"]').exists()).toBe(true)
  })
  it('批次：確認沒在用停用時有禁止符號與 off 樣式，不能標的原因在同一區塊', async () => {
    const w = mount(San, opts)
    await flush(reply('san', layered([unmarked('10.99.1.6', 'in_use', 'level_device', { can_mark_not_in_use: false, cannot_reason: CANNOT_DY })])))
    await w.find('[data-ip="10.99.1.6"] .pick').trigger('change'); await flushPromises()
    const out = w.find('[data-test="mk-out"]')
    expect(out.attributes('disabled')).toBeDefined(); expect(out.classes()).toContain('off'); expect(out.text()).toContain('⊘')
    expect(out.element.parentElement!.querySelector('[data-test="mk-blocked"]')).not.toBeNull()
  })
})
