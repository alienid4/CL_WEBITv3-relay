/**
 * 2.048.14 V14／V22：7.2 收集身分（盤點作業）、6.1 一鍵批次自動納管改 V2 原生，實掛：
 *   - 收集身分：一般帳號不打 collect-config（後端 ADMIN_READ）、沒有立即收集／排除；載入失敗要看得到；收集健檢 query 正確
 *   - 管理員：改收集器位址 PUT body 帶目前帳號；排除送 exclude:true
 *   - 批次自動納管：預覽 body；未登記沒勾不送、勾了才進 include_ips；統一密碼沒打 YES 不送；送出後密碼清空；
 *     中斷後「繼續剩下的」只送 remaining、當 include_ips；結果卡片下鑽
 */
import { enableAutoUnmount, flushPromises, mount } from '@vue/test-utils'
import { computed, defineComponent, h, onBeforeUnmount, onMounted, reactive, ref, Suspense, watch } from 'vue'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { useLatest } from '../composables/useLatest'
import AccountOps from '../components/v2/AccountOps.vue'
import CollectIdentitySettings from '../components/v2/CollectIdentitySettings.vue'
import BatchAuto from '../components/v2/BatchAuto.vue'
import AccountOpsPage from '../pages/account-ops.vue'

const EXCLUDE_TOASTS = ['warn|已排除這筆登記；同位址另有 2 筆登記仍在稽核，這個位址仍會被收集', 'success|已排除，不再納入稽核']

let pending: { url: string; opts: any; resolve: (v: any) => void; reject: (e: any) => void }[] = []
const route = reactive<{ query: Record<string, string> }>({ query: {} })
const auth = { isAdmin: false, canWrite: true }
beforeEach(() => {
  pending = []; route.query = {}; auth.isAdmin = false; auth.canWrite = true
  for (const [k, v] of Object.entries({ ref, reactive, computed, watch, onMounted, onBeforeUnmount, useLatest })) vi.stubGlobal(k, v)
  vi.stubGlobal('useRoute', () => route)
  vi.stubGlobal('useToast', () => ({ showToast: () => {} }))
  vi.stubGlobal('useClipboard', () => ({ copy: async () => true }))
  vi.stubGlobal('useRuntimeConfig', () => ({ public: { apiBase: '' } }))
  vi.stubGlobal('useAuth', () => ({ isAdmin: ref(auth.isAdmin), canWrite: ref(auth.canWrite), isViewer: ref(!auth.canWrite) }))
  vi.stubGlobal('useApi', () => ({ apiFetch: (url: string, opts: any) => new Promise((resolve, reject) => pending.push({ url, opts, resolve, reject })) }))
})
afterEach(() => vi.unstubAllGlobals())
enableAutoUnmount(afterEach)

const V2Table = defineComponent({ props: ['rows', 'cols', 'prefix', 'selectable', 'selected', 'rowKey'], emits: ['update:selected'], setup(p, { slots, emit }) {
  return () => h('div', { 'data-prefix': p.prefix }, (p.rows ?? []).map((r: any) => h('div', { class: 'row' }, [
    p.selectable ? h('input', { type: 'checkbox', class: 'pick', onChange: () => emit('update:selected', { ...p.selected, [r[p.rowKey]]: true }) }) : null,
    ...(p.cols ?? []).map((c: any) => h('span', { class: `c-${c.k}` }, slots[`cell-${c.k}`] ? slots[`cell-${c.k}`]!({ row: r }) : String(r[c.k] ?? '')))])))
} })
const pass = defineComponent({ setup(_p, { slots }) { return () => h('span', slots.default?.()) } })
const opts = { global: { components: { V2Table, InfoNote: pass, NuxtLink: pass, V2OcpTag: pass } } }
const flush = async (fn: (p: any) => any) => { await flushPromises(); for (const p of pending.splice(0)) p.resolve(fn(p)); await flushPromises() }
const btn = (w: any, t: string) => w.findAll('button').find((b: any) => b.text().startsWith(t))
const cfg = { account: 'webit3sc', options: [{ value: 'webit3sc', label: '唯讀' }, { value: 'sysinfra', label: '管理' }], pubkey: 'ssh-ed25519 AAA', provision_hint: 'h',
  collector_ip: '10.99.0.5', collector_ip_source: '自動', collector_ip_detected: '10.99.0.5', account_comment: 'c' }
const opsReply = (p: any) => (p.url === '/api/accounts/findings' ? { summary: { has_data: true, failed_count: 1, host_count: 3, hosts_needing_root: 0 }, thresholds: { acct_pw_max_days: 90, acct_idle_days: 60 } }
  : p.url === '/api/accounts/hosts' ? { hosts: [{ asset_serial: 'S1', hostname: 'h1', ip: '10.99.0.1', excluded: false }] } : p.url === '/api/accounts/collect-config' ? cfg : { ok: true })

// U187 後續三：畫面上只留短句（含不可逆警語），清資料的條件收進「註」（InfoNote 在這裡是 <span> 樁）
function expectShortExcludeNote(w: any) {
  const p = w.findAll('p').find((x: any) => x.text().includes('隨時可納回'))!
  const shown = p.element.cloneNode(true) as HTMLElement
  shown.querySelector('span')!.remove()                     // 只看畫面上直接顯示的字
  expect(shown.textContent!.trim()).toBe('排除可能清掉上次收到的帳號資料；隨時可納回。')
  expect(p.find('span').text()).toContain('同位址沒有其他登記還在稽核時，排除才會清掉')
}

describe('收集身分（V14）', () => {
  it('一般帳號：不打 collect-config、沒有立即收集與排除、看不到「更多」（設定與健檢）', async () => {
    route.query = { tab: 'identity', ax: '1' }
    const w = mount(AccountOps, opts)
    await flushPromises()
    expect(pending.some(p => p.url === '/api/accounts/collect-config')).toBe(false)
    await flush(opsReply)
    expect(btn(w, '立即收集')).toBeUndefined()
    expect(btn(w, '排除')).toBeUndefined()
    expect(w.find('[data-test="admin-only"]').exists()).toBe(true)
    expect(w.find('[data-test="failed"]').text()).toContain('1 個位址收不到資料')
    expect(w.find('[data-test="more"]').exists()).toBe(false)
    expect(btn(w, '執行健檢')).toBeUndefined()
  })
  it('管理員：「更多」裡的收集健檢 query 帶序號', async () => {
    auth.isAdmin = true
    route.query = { tab: 'identity' }
    const w = mount(AccountOps, opts)
    await flush(opsReply)
    await w.find('select[aria-label="健檢主機"]').setValue('S1')
    await btn(w, '執行健檢').trigger('click')
    await flushPromises()
    const g = pending.splice(0)[0]
    expect(g.url).toBe('/api/accounts/diagnose')
    expect(g.opts.query).toEqual({ asset_serial: 'S1' })
  })
  it('載入失敗看得到（不吞成沒資料）', async () => {
    const w = mount(AccountOps, opts)
    await flushPromises()
    for (const p of pending.splice(0)) p.reject({ data: { detail: 'boom' } })
    await flushPromises()
    expect(w.text()).toContain('盤點摘要載入失敗：boom')
  })
  it('管理員：7.2 只留 ⚙ 連結；排除送 exclude:true', async () => {
    auth.isAdmin = true
    route.query = { tab: 'identity', ax: '1' }
    const w = mount(AccountOps, opts)
    await flush(opsReply)
    expect(btn(w, '立即收集')).toBeDefined()                  // U206②：按鈕叫「立即收集」
    expect(w.find('[data-test="cfg-link"]').exists()).toBe(true)
    expect(w.find('input[aria-label="收集器位址"]').exists()).toBe(false)
    await btn(w, '排除').trigger('click')
    await flushPromises()
    expect(pending.splice(0)[0].opts).toEqual({ method: 'PUT', body: { asset_serial: 'S1', exclude: true } })
  })
  it('管理員：排除後的提示看回傳的 still_audited_by（U187）', async () => {
    const toasts: string[] = []
    vi.stubGlobal('useToast', () => ({ showToast: (m: string, level: string) => toasts.push(`${level}|${m}`) }))
    auth.isAdmin = true
    route.query = { tab: 'identity', ax: '1' }
    const w = mount(AccountOps, opts)
    await flush(opsReply)
    for (const still_audited_by of [['S8', 'S9'], []]) {
      await btn(w, '排除').trigger('click')
      await flushPromises()
      pending.splice(0)[0].resolve({ still_audited_by })
      await flush(opsReply)
      await flush(opsReply)
    }
    expect(toasts).toEqual(EXCLUDE_TOASTS)
    expectShortExcludeNote(w)
  })
  it('舊版盤點作業頁：排除後兩種提示與等級（U187 後續五）', async () => {
    const toasts: string[] = []
    vi.stubGlobal('useToast', () => ({ showToast: (m: string, level: string) => toasts.push(`${level}|${m}`) }))
    auth.isAdmin = true
    // 舊頁是 async setup（頂層 await），要包 Suspense 才掛得起來
    const w = mount(defineComponent({ setup: () => () => h(Suspense, null, { default: () => h(AccountOpsPage) }) }),
      { global: { components: { ...opts.global.components, V2Banner: pass } } })
    for (let i = 0; i < 4; i++) await flush(opsReply)
    await btn(w, '非標準受管主機').trigger('click')            // 有收集失敗才有這顆（opsReply 的 failed_count＝1）
    for (const still_audited_by of [['S8', 'S9'], []]) {
      await btn(w, '排除').trigger('click')
      await flushPromises()
      pending.splice(0)[0].resolve({ still_audited_by })
      await flush(opsReply)
      await flush(opsReply)
    }
    expect(toasts).toEqual(EXCLUDE_TOASTS)
    expectShortExcludeNote(w)
  })
  it('⚙ 收集身分設定（H9 搬家後）：改收集器位址帶目前帳號', async () => {
    auth.isAdmin = true
    const w = mount(CollectIdentitySettings, opts)
    await flushPromises()
    for (const p of pending.splice(0)) p.resolve(p.url === '/api/accounts/collect-config' ? cfg : {})
    await flushPromises()
    await w.find('input[aria-label="收集器位址"]').setValue('10.99.0.9')
    await btn(w, '儲存').trigger('click')
    await flushPromises()
    const put = pending.splice(0)[0]
    expect(put.opts).toMatchObject({ method: 'PUT', body: { account: 'webit3sc', collector_ip: '10.99.0.9' } })
  })
})

const st = (extra: any = {}) => ({ running: false, run: { id: 1, status: 'done', unify: 0, started_at: 't' }, total: 2, done: 2,
  results: [{ ip: '10.99.1.1', login_ok: 1, password_index: 0, onboarded: 1, password_unified: 0 }, { ip: '10.99.1.2', login_ok: 0, password_index: null, onboarded: 0, password_unified: 0, fail_reason: 'auth' }], ...extra })
async function fill(w: any) {
  await w.find('textarea').setValue('10.99.1.1 10.99.1.9')
  const pw = w.findAll('input[type="password"]')
  await pw[0].setValue('A'); await pw[1].setValue('B')
}
describe('一鍵批次自動納管（V22）', () => {
  it('預覽 body；未登記沒勾不送，勾了才進 include_ips；送出後密碼清空', async () => {
    const w = mount(BatchAuto, opts)
    await flush(() => ({ running: false, run: null, results: [] }))
    await fill(w)
    await btn(w, '先預覽範圍').trigger('click')
    await flushPromises()
    const p = pending.splice(0)[0]
    expect(p.opts.body).toEqual({ ips: ['10.99.1.1', '10.99.1.9'], username: 'root', passwords: ['A'] })
    p.resolve({ run: [{ ip: '10.99.1.1' }], windows: [], other: [], blocked_production: [], unknown: [{ ip: '10.99.1.9', reason: '未登記' }], excluded: [] })
    await flushPromises()
    await w.find('.pick1').setValue(true)
    await btn(w, '開始自動納管').trigger('click')
    await flushPromises()
    const s = pending.splice(0)[0]
    expect(s.url).toBe('/api/onboard/batch-auto')
    expect(s.opts.body).toEqual({ ips: ['10.99.1.1', '10.99.1.9'], username: 'root', passwords: ['A', 'B'], unify_password: false, confirm: '', include_ips: ['10.99.1.9'] })
    s.resolve({})
    await flushPromises()
    for (const x of w.findAll('input[type="password"]')) expect((x.element as HTMLInputElement).value).toBe('')
  })
  it('U93：OpenShift 節點（excluded 裡 kind＝immutable）自成一桶，不跟設備混', async () => {
    const w = mount(BatchAuto, opts)
    await flush(() => ({ running: false, run: null, results: [] }))
    await fill(w)
    await btn(w, '先預覽範圍').trigger('click')
    await flush(() => ({ run: [], windows: [], other: [], blocked_production: [], unknown: [],
      excluded: [{ ip: '10.99.3.1', kind: 'immutable', reason: '依據：登記用途「OCP AP 01」' }, { ip: '10.99.3.2', kind: 'immutable', reason: 'CoreOS' }, { ip: '10.99.3.9', kind: 'storage', reason: '儲存' }] }))
    expect(w.find('[data-bucket="ocp"] .n').text()).toBe('2')
    expect(w.find('[data-bucket="excluded"] .n').text()).toBe('1')
    expect(w.find('[data-test="ba-ocp-note"]').text()).toContain('2 台不會被納管')
    await w.find('[data-bucket="ocp"]').trigger('click')
    expect(w.text()).toContain('OCP AP 01')
  })
  it('勾統一密碼沒打 YES：不送', async () => {
    const w = mount(BatchAuto, opts)
    await flush(() => ({ running: false, run: null, results: [] }))
    await fill(w)
    await btn(w, '先預覽範圍').trigger('click')
    await flush(() => ({ run: [{ ip: '10.99.1.1' }], windows: [], other: [], blocked_production: [], unknown: [], excluded: [] }))
    await w.find('.unify input[type="checkbox"]').setValue(true)
    await w.find('input[aria-label="確認 YES"]').setValue('yes')
    await btn(w, '開始自動納管').trigger('click')
    await flushPromises()
    expect(pending.some(p => p.url === '/api/onboard/batch-auto')).toBe(false)
  })
  it('中斷後繼續：只送 remaining 當 include_ips；結果卡片下鑽失敗那幾台', async () => {
    const w = mount(BatchAuto, opts)
    await flush(() => st({ interrupted: true, remaining: [{ ip: '10.99.1.3' }] }))
    expect(w.find('[data-test="interrupted"]').exists()).toBe(true)
    await w.find('[data-res="failed"]').trigger('click')
    expect(w.findAll('[data-prefix="R"] .row').length).toBe(1)
    await w.findAll('input[type="password"]')[0].setValue('A')
    await btn(w, '繼續剩下的').trigger('click')
    await flushPromises()
    const s = pending.find(p => p.url === '/api/onboard/batch-auto')!
    expect(s.opts.body.ips).toEqual(['10.99.1.3'])
    expect(s.opts.body.include_ips).toEqual(['10.99.1.3'])
  })
})

describe('第 8 批審查補測（2.048.15）', () => {
  const pvReply = (unknown: any[]) => ({ run: [{ ip: '10.99.1.1' }], windows: [], other: [], blocked_production: [], unknown, excluded: [] })
  async function previewWith(w: any, unknown: any[]) {
    await btn(w, '先預覽範圍').trigger('click')
    await flushPromises()
    pending.splice(0)[0].resolve(pvReply(unknown))
    await flushPromises()
  }
  it('未登記逐台勾：沒有全選；勾兩台再取消一台，只送剩下那台；重新預覽後勾選清空', async () => {
    const w = mount(BatchAuto, opts)
    await flush(() => ({ running: false, run: null, results: [] }))
    await fill(w)
    await previewWith(w, [{ ip: '10.99.1.8' }, { ip: '10.99.1.9' }])
    expect(w.find('[data-prefix="U"] .pick').exists()).toBe(false)          // 不給表格的勾選（含全選）
    const cb = w.findAll('.pick1')
    await cb[0].setValue(true); await cb[1].setValue(true); await cb[0].setValue(false)
    await btn(w, '開始自動納管').trigger('click')
    await flushPromises()
    const first = pending.splice(0)[0]
    expect(first.opts.body.include_ips).toEqual(['10.99.1.9'])
    first.resolve({}); await flushPromises(); pending.splice(0).forEach(p => p.resolve(st()))
    await flushPromises()
    await fill(w)
    await previewWith(w, [{ ip: '10.99.1.8' }, { ip: '10.99.1.9' }])
    expect(w.findAll('.pick1').every(c => !(c.element as HTMLInputElement).checked)).toBe(true)
    await btn(w, '開始自動納管').trigger('click')
    await flushPromises()
    expect(pending.splice(0)[0].opts.body.include_ips).toEqual([])
  })
  it('沒輸入密碼不送；進度讀取失敗看得到', async () => {
    const w = mount(BatchAuto, opts)
    await flushPromises()
    pending.splice(0)[0].reject({ data: { detail: 'down' } })
    await flushPromises()
    expect(w.text()).toContain('進度讀取失敗')
    await w.find('textarea').setValue('10.99.1.1')
    await btn(w, '先預覽範圍').trigger('click')
    await flush(() => pvReply([]))
    await btn(w, '開始自動納管').trigger('click')
    await flushPromises()
    expect(pending.some(p => p.url === '/api/onboard/batch-auto')).toBe(false)
  })
  it('輪詢：跑完就停、unmount 也停；展開時那批還在跑會接著輪詢', async () => {
    vi.useFakeTimers()
    try {
      const w = mount(BatchAuto, opts)
      await flushPromises()
      pending.splice(0)[0].resolve(st({ running: true }))
      await flushPromises()
      vi.advanceTimersByTime(2000); await flushPromises()
      expect(pending.length).toBe(1)                                          // 還在跑 → 接著輪詢
      pending.splice(0)[0].resolve(st({ running: false }))
      await flushPromises()
      vi.advanceTimersByTime(6000); await flushPromises()
      expect(pending.length).toBe(0)                                          // 跑完就停
      const w2 = mount(BatchAuto, opts)
      await flushPromises()
      pending.splice(0)[0].resolve(st({ running: true }))
      await flushPromises()
      w2.unmount()
      vi.advanceTimersByTime(6000); await flushPromises()
      expect(pending.length).toBe(0)                                          // unmount 後不再打
      w.unmount()
    } finally { vi.useRealTimers() }
  })
  it('收集身分：納回送 exclude:false；只能看的帳號不打摘要與主機清單', async () => {
    auth.isAdmin = true
    route.query = { tab: 'identity', ax: '1' }
    const w = mount(AccountOps, opts)
    await flush((p: any) => (p.url === '/api/accounts/hosts' ? { hosts: [{ asset_serial: 'S2', hostname: 'h2', ip: '10.99.0.2', excluded: true }] } : opsReply(p)))
    await btn(w, '納回').trigger('click')
    await flushPromises()
    expect(pending.splice(0)[0].opts.body).toEqual({ asset_serial: 'S2', exclude: false })
    auth.isAdmin = false; auth.canWrite = false
    const w2 = mount(AccountOps, opts)
    await flushPromises()
    expect(pending.length).toBe(0)
    expect(w2.find('[data-test="viewer"]').exists()).toBe(true)
  })
})
