// W-U96b：每週整片網段收集——設定元件（WeeklyCollectSettings）與 6.1 頁首（WeeklyCollectTodo）實掛驗行為。全假資料、例子位址 10.99.x。
import { enableAutoUnmount, flushPromises, mount } from '@vue/test-utils'
import { computed, defineComponent, h, onBeforeUnmount, onMounted, reactive, ref, watch } from 'vue'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import WeeklyCollectSettings from '../components/v2/WeeklyCollectSettings.vue'
import WeeklyCollectTodo from '../components/v2/WeeklyCollectTodo.vue'

enableAutoUnmount(afterEach)
let calls: { url: string; opts: any }[] = []
let handler: (url: string, opts: any) => any = () => ({})
let admin = true
let query: Record<string, string> = {}
let routeUpdate: ((to: any, from: any) => any) | null = null
let confirmAns = true
const Table = defineComponent({ props: ['rows', 'cols'], setup(p) { return () => h('table', {}, (p.rows ?? []).map((r: any) => h('tr', {}, r.ip))) } })
const stubs = { InfoNote: { template: '<i />' }, V2Table: Table, NuxtLink: { props: ['to'], template: '<a :href="to"><slot /></a>' },
  V2WeeklyCollectDrawer: { props: ['kind', 'params'], template: '<div class="drawer" :data-kind="kind" :data-params="JSON.stringify(params)" />' } }

const AUTO = { count: 3, registered: 5, env_filtered_out: 0, excluded_force: 1, excluded_advice: 1, dead_skipped: 0, responded: 2, never_probed: 1,
  envs: [], excluded_unparsed: { total: 0, force: 0, advice: 0 }, ipv6_segments_skipped: 0, advice_managed: 1, advice_managed_error: null,
  advice_managed_on: false, advice_managed_included: 0, advice_managed_sent: 0, advice_managed_dead: 0 }
function weekly(over: any = {}) {
  return { enabled: true, weekday: 5, weekday_label: '週六', time: '22:00', targets: '10.99.9.0/30', target_count: 2, range_missing: false,
    source: 'manual', auto_envs: [], advice_managed: false, surge_pct: 20, surge_abs: 500, auto_batch_size: 256, auto_gap_seconds: 120, auto_workers: 16, overdue_days: 8,
    num_defaults: { surge_pct: 20, surge_abs: 500, auto_batch_size: 256, auto_gap_seconds: 120, auto_workers: 16, overdue_days: 8 },
    num_range: { surge_pct: [0, 1000], surge_abs: [0, 100000], auto_batch_size: [16, 1024], auto_gap_seconds: [0, 3600], auto_workers: [16, 128], overdue_days: [1, 60] },
    effective_pace: { batch_size: 256, gap_seconds: 120, workers: 16 }, pace_clamped: [], next_run: '2026-12-19 22:00', auto: AUTO,
    env_choices: ['正式', '測試'], auto_baseline: null, auto_baseline_at: null, pre_check: { ok: true, blockers: [] }, time_in_market: false,
    state: '正常', deferred: false, ipv6_note: null, preview_surge: null, last_success: null, last_run: null, todo: [], baseline_has_snapshot: false, ...over }
}
beforeEach(() => {
  calls = []
  admin = true
  query = {}
  handler = () => weekly()
  for (const [k, v] of Object.entries({ ref, reactive, computed, onMounted, onBeforeUnmount, watch })) vi.stubGlobal(k, v)
  vi.stubGlobal('useToast', () => ({ showToast: () => {} }))
  vi.stubGlobal('useAuth', () => ({ isAdmin: computed(() => admin) }))
  vi.stubGlobal('useRoute', () => ({ query }))
  vi.stubGlobal('onBeforeRouteLeave', () => {})
  routeUpdate = null
  confirmAns = true
  vi.stubGlobal('onBeforeRouteUpdate', (fn: any) => { routeUpdate = fn })
  vi.stubGlobal('navigateTo', vi.fn())
  vi.stubGlobal('confirm', () => confirmAns)
  vi.stubGlobal('useApi', () => ({ apiFetch: async (url: string, opts: any = {}) => { calls.push({ url, opts }); return handler(url, opts) } }))
})
afterEach(() => vi.unstubAllGlobals())
const puts = () => calls.filter(c => c.opts.method === 'PUT')

describe('每週收集設定（WeeklyCollectSettings）', () => {
  it('切到自動：自動試算一次；沒試算不能存；存檔帶試算數字、只送有改的欄位', async () => {
    const w = mount(WeeklyCollectSettings, { global: { stubs } })
    await flushPromises()
    expect(calls[0].url).toBe('/api/collect/dispatch/weekly?preview_auto=1')
    await w.find('[data-test="weekly-src-auto"]').setValue(true)
    await flushPromises()
    expect(calls.some(c => c.url === '/api/collect/dispatch/weekly?envs=&advice_managed=0')).toBe(true)  // R12：切自動就試算
    expect(w.find('[data-test="weekly-save"]').attributes('disabled')).toBeUndefined()
    await w.find('form').trigger('submit'); await flushPromises()
    expect(puts()[0].opts.body).toEqual({ source: 'auto', expected_count: 3 })
  })
  it('試算後改了開關：試算過時、存檔鎖住、標「先試算」', async () => {
    handler = () => weekly({ source: 'auto' })
    const w = mount(WeeklyCollectSettings, { global: { stubs } })
    await flushPromises()
    await w.find('[data-test="weekly-preview"]').trigger('click'); await flushPromises()
    await w.find('[data-test="weekly-advice-managed"]').setValue(true)
    expect(w.find('[data-test="weekly-preview-stale"]').exists()).toBe(true)
    expect(w.find('[data-test="weekly-need-preview"]').exists()).toBe(true)
    expect(w.find('[data-test="weekly-save"]').attributes('disabled')).toBeDefined()
    await w.find('form').trigger('submit'); await flushPromises()
    expect(puts().length).toBe(0)
  })
  it('只改時間、煞車：不用試算，送出只有那幾欄（不帶 expected_count）', async () => {
    handler = () => weekly({ source: 'auto' })
    const w = mount(WeeklyCollectSettings, { global: { stubs } })
    await flushPromises()
    await w.find('input[aria-label="每週收集時間"]').setValue('23:00')
    await w.find('input[aria-label="暴增：多幾 %"]').setValue(30)
    await w.find('form').trigger('submit'); await flushPromises()
    expect(puts()[0].opts.body).toEqual({ time: '23:00', surge_pct: 30 })
  })
  it('漏斗數字點了開下鑽（帶試算參數）；非管理員不開、沒有試算鈕可按', async () => {
    handler = (url) => (url.includes('envs=') ? weekly({ source: 'auto', auto: { ...AUTO, count: 4 } }) : weekly({ source: 'auto' }))
    let w = mount(WeeklyCollectSettings, { global: { stubs } })
    await flushPromises()
    await w.find('[data-test="weekly-preview"]').trigger('click'); await flushPromises()
    expect(w.find('[data-test="weekly-sent"]').text()).toBe('4')
    await w.find('[data-test="weekly-sent"]').trigger('click')
    const d = w.find('.drawer')
    expect(d.attributes('data-kind')).toBe('sent')
    expect(JSON.parse(d.attributes('data-params')!)).toEqual({ envs: '', advice_managed: false })
    w.unmount()
    admin = false
    w = mount(WeeklyCollectSettings, { global: { stubs } })
    await flushPromises()
    expect(w.find('[data-test="weekly-admin-only"]').exists()).toBe(true)
    expect(w.find('[data-test="weekly-preview"]').attributes('disabled')).toBeDefined()
    await w.find('[data-test="weekly-sent"]').trigger('click')
    expect(w.find('.drawer').exists()).toBe(false)
  })
  it('已存的時間落在盤中：標出來；手動沒範圍：提醒', async () => {
    handler = () => weekly({ weekday: 1, time: '09:30', time_in_market: true, targets: '', range_missing: true, state: '待設定' })
    const w = mount(WeeklyCollectSettings, { global: { stubs } })
    await flushPromises()
    expect(w.find('[data-test="weekly-in-market"]').exists()).toBe(true)
    expect(w.find('[data-test="weekly-range-missing"]').exists()).toBe(true)
    expect(w.find('[data-test="weekly-state"]').classes()).toContain('bad')
  })
  it('讀取失敗要講出來', async () => {
    handler = () => { throw { data: { detail: '壞了' } } }
    const w = mount(WeeklyCollectSettings, { global: { stubs } })
    await flushPromises()
    expect(w.text()).toContain('每週收集設定讀取失敗：壞了')
  })
  it('F8：存檔被擋「不一致，請重新試算」→ 試算標過時、存檔鎖住', async () => {
    handler = (url, opts) => {
      if (opts.method === 'PUT') throw { data: { detail: '自動範圍現在算出 5 個位址，跟你試算看到的 3 個不一致，請重新試算' } }
      return weekly()
    }
    const w = mount(WeeklyCollectSettings, { global: { stubs } })
    await flushPromises()
    await w.find('[data-test="weekly-src-auto"]').setValue(true); await flushPromises()
    expect(w.find('[data-test="weekly-preview-stale"]').exists()).toBe(false)
    await w.find('form').trigger('submit'); await flushPromises()
    expect(puts().length).toBe(1)
    expect(w.find('[data-test="weekly-preview-stale"]').exists()).toBe(true)
    expect(w.find('[data-test="weekly-need-preview"]').exists()).toBe(true)
    expect(w.find('[data-test="weekly-save"]').attributes('disabled')).toBeDefined()
    await w.find('[data-test="weekly-preview"]').trigger('click'); await flushPromises()   // 重新試算後可以再存
    expect(w.find('[data-test="weekly-save"]').attributes('disabled')).toBeUndefined()
  })
  it('F9：有未存變更時切設定頁籤／子頁籤要確認；只換別的參數不問；沒改不問', async () => {
    const w = mount(WeeklyCollectSettings, { global: { stubs } })
    await flushPromises()
    const here = { path: '/v2/settings', query: { st: 'identity', sub: 'schedule' } }
    expect(routeUpdate).not.toBeNull()
    expect(routeUpdate!({ path: '/v2/settings', query: { st: 'notify' } }, here)).toBe(true)   // 沒改
    await w.find('input[aria-label="每週收集時間"]').setValue('23:00')
    confirmAns = false
    expect(routeUpdate!({ path: '/v2/settings', query: { st: 'notify' } }, here)).toBe(false)
    expect(routeUpdate!({ path: '/v2/settings', query: { st: 'identity', sub: 'other' } }, here)).toBe(false)
    expect(routeUpdate!({ path: '/v2/settings', query: { ...here.query, from: 'onboard' } }, here)).toBe(true)
    confirmAns = true
    expect(routeUpdate!({ path: '/v2/settings', query: { st: 'notify' } }, here)).toBe(true)
  })
  it('W-AGY-WK：試算過時，漏斗數字不可點；重新試算後可點且帶試算參數', async () => {
    handler = (url) => (url.includes('envs=') ? weekly({ source: 'auto', auto: { ...AUTO, count: 4 } }) : weekly({ source: 'auto' }))
    const w = mount(WeeklyCollectSettings, { global: { stubs } })
    await flushPromises()
    await w.find('[data-test="weekly-preview"]').trigger('click'); await flushPromises()
    await w.find('[data-test="weekly-advice-managed"]').setValue(true)
    expect(w.find('[data-test="weekly-preview-stale"]').exists()).toBe(true)
    await w.find('[data-test="weekly-sent"]').trigger('click')
    expect(w.find('.drawer').exists()).toBe(false)
    await w.find('[data-test="weekly-preview"]').trigger('click'); await flushPromises()
    await w.find('[data-test="weekly-sent"]').trigger('click')
    expect(JSON.parse(w.find('.drawer').attributes('data-params')!)).toEqual({ envs: '', advice_managed: true })
  })
  it('F1：切手動時保留的暴增，設定頁標出來', async () => {
    handler = () => weekly({ surge_hold: { at: '2026-12-16 10:00:00', count: 20 } })
    const w = mount(WeeklyCollectSettings, { global: { stubs } })
    await flushPromises()
    expect(w.find('[data-test="weekly-surge-hold"]').exists()).toBe(true)
  })
  // U107①：切回自動／改範圍的確認框，有上次基準時寫差幾個（試算 count=3）
  it.each([
    [1, '暴增煞車基準記成 3。比上次基準（1 個）多 2 個。確定？'],
    [10, '暴增煞車基準記成 3。比上次基準（10 個）少 7 個。確定？'],
    [3, '暴增煞車基準記成 3。比上次基準（3 個）一樣。確定？'],
    [0, '暴增煞車基準記成 3。比上次基準（0 個）多 3 個。確定？'],
    [null, '暴增煞車基準記成 3。確定？'],
  ])('U107：上次基準 %s 的確認框', async (base, tail) => {
    handler = () => weekly({ auto_baseline: base })
    const asked: string[] = []
    vi.stubGlobal('confirm', (m: string) => { asked.push(m); return false })
    const w = mount(WeeklyCollectSettings, { global: { stubs } })
    await flushPromises()
    await w.find('[data-test="weekly-src-auto"]').setValue(true); await flushPromises()
    await w.find('form').trigger('submit'); await flushPromises()
    expect(asked).toEqual([`改成這個範圍：下一次（2026-12-19 22:00）會收 3 個位址，${tail}`])
    expect(puts().length).toBe(0)
  })
})

describe('W-B122-FE(6) 每週收集設定：漏斗字樣、未試算、過時時按鈕與抽屜', () => {
  const autoWeekly = (over: any = {}) => weekly({ source: 'auto', ...over })
  it('開關開：寫「已放回已納管 N」，不再有「其中已納管 N（已放回」', async () => {
    handler = () => autoWeekly({ auto: { ...AUTO, advice_managed: 4, advice_managed_on: true, advice_managed_included: 3, advice_managed_sent: 2, advice_managed_dead: 1 } })
    const w = mount(WeeklyCollectSettings, { global: { stubs } })
    await flushPromises()
    const t = w.find('[data-test="weekly-funnel"]').text()
    expect(t).toContain('已放回已納管 3')
    expect(t).toContain('送出 2、一直不通 1')
    expect(t).not.toContain('其中已納管')
    expect(t).not.toContain('（已放回')
    expect(w.find('[data-test="weekly-advice-managed-n"]').text()).toBe('4')   // 已納管共 N 仍可下鑽（筆數＝清單列數）
    // W-INT-2122：已放回 N 可點，開的是「已放回」那一種清單（後端 advice_managed_back，筆數＝N）
    const back = w.find('[data-test="weekly-advice-managed-back"]')
    expect(back.element.tagName).toBe('BUTTON')
    await back.trigger('click')
    expect(w.find('.drawer').attributes('data-kind')).toBe('advice_managed_back')
  })
  it('W-INT-2122：已放回 N 的按鈕試算過時不可點、已開抽屜自動關', async () => {
    handler = (url) => autoWeekly({ auto: { ...AUTO, advice_managed: 4, advice_managed_on: true, advice_managed_included: 3, advice_managed_sent: 2, advice_managed_dead: 1 } })
    const w = mount(WeeklyCollectSettings, { global: { stubs } })
    await flushPromises()
    await w.find('[data-test="weekly-preview"]').trigger('click'); await flushPromises()
    await w.find('[data-test="weekly-advice-managed-back"]').trigger('click')
    expect(w.find('.drawer').exists()).toBe(true)
    await w.find('[data-test="weekly-advice-managed"]').setValue(true)
    expect(w.find('[data-test="weekly-preview-stale"]').exists()).toBe(true)
    expect(w.find('[data-test="weekly-advice-managed-back"]').attributes('disabled')).toBeDefined()
    expect(w.find('.drawer').exists()).toBe(false)
  })
  it('W-INT-2122(b)：狀態「待設定」「失敗」設定頁與 6.1 頁首都標成要注意（bad），「正常」是 ok', async () => {
    for (const [st, cls] of [['待設定', 'bad'], ['失敗', 'bad'], ['正常', 'ok']] as const) {
      handler = () => weekly({ state: st })
      const a = mount(WeeklyCollectSettings, { global: { stubs } }); const b = mount(WeeklyCollectTodo, { global: { stubs } })
      await flushPromises()
      expect(a.find('[data-test="weekly-state"]').text()).toBe(st); expect(a.find('[data-test="weekly-state"]').classes()).toContain(cls)
      expect(b.find('[data-test="weekly-todo-state"]').text()).toContain(st); expect(b.find('[data-test="weekly-todo-state"]').classes()).toContain(cls)
      a.unmount(); b.unmount()
    }
  })
  it('開關關：仍寫「其中已納管 N」', async () => {
    handler = () => autoWeekly()
    const w = mount(WeeklyCollectSettings, { global: { stubs } })
    await flushPromises()
    expect(w.find('[data-test="weekly-funnel"]').text()).toContain('其中已納管 1')
    expect(w.find('[data-test="weekly-funnel"]').text()).not.toContain('已放回')
  })
  it('還沒試算、已納管數沒算：標「未試算」不是「—」；試算後算不出才是「—」', async () => {
    handler = (url) => (url.includes('envs=') ? autoWeekly({ auto: { ...AUTO, advice_managed: null, advice_managed_error: '壞了' } }) : autoWeekly({ auto: { ...AUTO, advice_managed: null } }))
    admin = false   // 非管理員不會自動試算：沒有 preview，漏斗用已存設定那份、已納管數沒算
    let w = mount(WeeklyCollectSettings, { global: { stubs } })
    await flushPromises()
    expect(w.find('[data-test="weekly-advice-managed-n"]').text()).toBe('未試算')
    expect(w.find('[data-test="weekly-advice-managed-n"]').element.tagName).toBe('SPAN')
    w.unmount()
    admin = true    // 管理員切到自動會自動試算一次：試算回來算不出才是「—」
    w = mount(WeeklyCollectSettings, { global: { stubs } })
    await flushPromises()
    expect(w.find('[data-test="weekly-advice-managed-n"]').text()).toBe('—')
  })
  it('試算過時：漏斗數字按鈕全 disabled、已開著的下鑽抽屜自動關掉；重新試算後恢復', async () => {
    handler = () => autoWeekly()
    const w = mount(WeeklyCollectSettings, { global: { stubs } })
    await flushPromises()
    await w.find('[data-test="weekly-preview"]').trigger('click'); await flushPromises()
    const nums = () => w.findAll('[data-test="weekly-funnel"] button.num')
    expect(nums().length).toBeGreaterThan(5)
    expect(nums().every(b => b.attributes('disabled') === undefined)).toBe(true)
    await w.find('[data-test="weekly-sent"]').trigger('click')
    expect(w.find('.drawer').exists()).toBe(true)
    await w.find('[data-test="weekly-advice-managed"]').setValue(true)
    expect(w.find('[data-test="weekly-preview-stale"]').exists()).toBe(true)
    expect(nums().every(b => b.attributes('disabled') !== undefined)).toBe(true)
    expect(w.find('.drawer').exists()).toBe(false)
    await w.find('[data-test="weekly-preview"]').trigger('click'); await flushPromises()
    expect(nums().every(b => b.attributes('disabled') === undefined)).toBe(true)
  })
})

describe('W-B122-FE(2) 6.1 頁首每週收集：等首屏好了才發請求', () => {
  it('ready=false 不打 weekly；變 true 才打一次、之後再變不重打', async () => {
    const w = mount(WeeklyCollectTodo, { props: { ready: false }, global: { stubs } })
    await flushPromises()
    expect(calls.length).toBe(0)
    await w.setProps({ ready: true }); await flushPromises()
    expect(calls.map(c => c.url)).toEqual(['/api/collect/dispatch/weekly'])
    await w.setProps({ ready: false }); await w.setProps({ ready: true }); await flushPromises()
    expect(calls.length).toBe(1)
  })
  it('沒傳 ready 的呼叫端維持掛上就載', async () => {
    mount(WeeklyCollectTodo, { global: { stubs } })
    await flushPromises()
    expect(calls.length).toBe(1)
  })
})

describe('6.1 頁首（WeeklyCollectTodo）', () => {
  const SURGE = { kind: 'surge', text: '暴增', base: 10, count: 13, grow: 3, pct: 20, abs: 500, hit: ['pct'] }
  const UNP = { kind: 'unparsed_advice', text: '建議排除段有 1 段解析不出', count: 1, fingerprint: 'f'.repeat(64) }
  it('沒事：一行狀態、不展開要你處理', async () => {
    const w = mount(WeeklyCollectTodo, { global: { stubs } })
    await flushPromises()
    expect(w.text()).toContain('週六 22:00・手動 2 個位址')
    expect(w.find('[data-test="weekly-todo-state"]').text()).toContain('正常')
    expect(w.find('[data-test="weekly-todo-list"]').exists()).toBe(false)
  })
  it('暴增與清單：各一列；確認暴增只送 accept_surge＋數字；確認清單只送指紋', async () => {
    handler = (url, opts) => (opts.method ? { accept_note: 'ok' } : weekly({ source: 'auto', state: '失敗',
      pre_check: { ok: false, blockers: [SURGE, UNP] },
      todo: [{ kind: 'surge', text: '暴增', action: 'surge' }, { kind: 'unparsed_advice', text: '清單', action: 'unparsed' }] }))
    const w = mount(WeeklyCollectTodo, { global: { stubs } })
    await flushPromises()
    expect(w.text()).toContain('要你處理（2 件）')
    await w.find('[data-test="weekly-act-surge"]').trigger('click')
    expect(w.find('[data-test="weekly-surge-dialog"]').text()).toContain('13')
    await w.find('[data-test="weekly-surge-confirm"]').trigger('click'); await flushPromises()
    expect(puts()[0].opts.body).toEqual({ accept_surge: true, accept_surge_count: 13 })
    await w.find('[data-test="weekly-act-unparsed_advice"]').trigger('click')
    await w.find('[data-test="weekly-unparsed-confirm"]').trigger('click'); await flushPromises()
    expect(puts()[1].opts.body).toEqual({ accept_unparsed_fingerprint: UNP.fingerprint })
  })
  it('非管理員：看得到事項，沒有按鈕、沒有設定連結', async () => {
    admin = false
    query = { from: 'schedule' }
    handler = () => weekly({ state: '待設定', todo: [{ kind: 'range_missing', text: '每週範圍是空白', action: 'settings' }] })
    const w = mount(WeeklyCollectTodo, { global: { stubs } })
    await flushPromises()
    expect(w.text()).toContain('每週範圍是空白')
    expect(w.findAll('button').length).toBe(0)
    expect(w.html()).not.toContain('/v2/settings')
  })
  it('F4：最近一次真正跑完的時間；沒有就寫還沒跑完過', async () => {
    let w = mount(WeeklyCollectTodo, { global: { stubs } })
    await flushPromises()
    expect(w.find('[data-test="weekly-todo-last"]').text()).toContain('還沒跑完過')
    w.unmount()
    handler = () => weekly({ last_success: { started_at: '2026-12-12 22:00:00', finished_at: '2026-12-12 23:10:00', target_count: 2 } })
    w = mount(WeeklyCollectTodo, { global: { stubs } })
    await flushPromises()
    expect(w.find('[data-test="weekly-todo-last"]').text()).toContain('2026-12-12 23:10:00')
  })
  it('延後：寫「延後」，不算要你處理', async () => {
    handler = () => weekly({ deferred: true })
    const w = mount(WeeklyCollectTodo, { global: { stubs } })
    await flushPromises()
    expect(w.text()).toContain('延後，等靜默時段結束補跑')
    expect(w.find('[data-test="weekly-todo-list"]').exists()).toBe(false)
  })
  it('讀取失敗要講出來', async () => {
    handler = () => { throw { data: { detail: '壞了' } } }
    const w = mount(WeeklyCollectTodo, { global: { stubs } })
    await flushPromises()
    expect(w.text()).toContain('每週收集狀態讀取失敗：壞了')
  })
})
