/**
 * W-U101P（2.120.0）：8.2 組態與上線檢核、8.3 生命週期EOS、9.1 待補資料「一直載入中」。
 *   - 讀取一律有逾時（readOpts：60 秒、不自動重送）；逾時／失敗畫面寫「讀取逾時／讀取失敗」＋重試按鈕，不可以永遠「載入中…」、不可以顯示成 0 筆或空表
 *   - 8.3：作業系統頁籤第一次直接用頁首那一份 /api/eos/summary，不多打一支（公司測試機上這支要算整個機隊）
 *   - 8.2：「資料來源」覆蓋率收合時不讀（它也要算整個機隊），展開才讀
 */
import { enableAutoUnmount, flushPromises, mount } from '@vue/test-utils'
import { computed, defineAsyncComponent, defineComponent, h, nextTick, onBeforeUnmount, onMounted, reactive, ref, Suspense, watch } from 'vue'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { useLatest } from '../composables/useLatest'
import { PAGE_FETCH_TIMEOUT_MS, isTimeout, loadFailText, readOpts } from '../utils/pageFetch'
import AuditPage from '../pages/v2/audit.vue'
import EosPage from '../pages/v2/eos.vue'
import DatafixPage from '../pages/v2/datafix.vue'
import ConfigAudit from '../components/v2/ConfigAudit.vue'
import GoliveList from '../components/v2/GoliveList.vue'
import EosLife from '../components/v2/EosLife.vue'

let pending: { url: string; opts: any; resolve: (v: any) => void; reject: (e: any) => void }[] = []
const calls: { url: string; opts: any }[] = []
const route = reactive<{ path: string; query: Record<string, any> }>({ path: '/v2/x', query: {} })
beforeEach(() => {
  pending = []; calls.length = 0; route.query = {}
  for (const [k, v] of Object.entries({ ref, reactive, computed, watch, onMounted, onBeforeUnmount, nextTick, useLatest, defineAsyncComponent })) vi.stubGlobal(k, v)
  vi.stubGlobal('definePageMeta', () => {})
  vi.stubGlobal('useRoute', () => route)
  vi.stubGlobal('useRouter', () => ({ replace: (to: any) => { route.query = to.query ?? {} } }))
  vi.stubGlobal('useToast', () => ({ showToast: () => {} }))
  vi.stubGlobal('useRuntimeConfig', () => ({ public: { apiBase: '' } }))
  vi.stubGlobal('useAuth', () => ({ isAdmin: ref(true), canWrite: ref(true), isViewer: ref(false) }))
  vi.stubGlobal('useNavVisibility', () => ({ canSee: () => true }))
  vi.stubGlobal('useTableExport', () => ({ exportTable: () => {}, busy: ref(false) }))
  vi.stubGlobal('useV2ExportName', () => (s: string) => s)
  vi.stubGlobal('useFeatureFlags', () => ({ flags: ref([]), ensureLoaded: () => {}, isEnabled: () => true }))
  vi.stubGlobal('useGuardedFetch', () => ({ guardedFetch: () => Promise.resolve({}) }))
  vi.stubGlobal('useApi', () => ({ apiFetch: (url: string, opts: any) => new Promise((resolve, reject) => { calls.push({ url, opts }); pending.push({ url, opts, resolve, reject }) }) }))
})
afterEach(() => vi.unstubAllGlobals())
enableAutoUnmount(afterEach)

const pass = defineComponent({ setup(_p, { slots }) { return () => h('span', slots.default?.()) } })
const V2Page = defineComponent({ props: ['modelValue', 'tabs'], setup(_p, { slots }) { return () => h('main', [slots.title?.(), slots.conclusion?.(), slots.tab?.(), slots.default?.()]) } })
const V2Table = defineComponent({ props: ['rows', 'empty'], setup(p) { return () => h('div', { class: 'tbl' }, [`rows=${(p.rows ?? []).length}`, h('i', { class: 'empty' }, String(p.empty ?? ''))]) } })
let covMounted = 0
const V2Coverage = defineComponent({ props: ['kind'], setup() { onMounted(() => { covMounted++ }); return () => h('div', { class: 'cov' }) } })
const Link = defineComponent({ props: ['to'], setup(p, { slots }) { return () => h('a', { 'data-to': JSON.stringify(p.to) }, slots.default?.()) } })
const stubs = { V2Page, V2Table, V2Coverage, InfoNote: pass, NuxtLink: Link, ClientOnly: pass }
const toErr = (kind: string) => Object.assign(new Error(kind === 'timeout' ? '[GET] "/x": <no response> The operation was aborted due to timeout' : 'boom'), { name: kind === 'timeout' ? 'FetchError' : 'Error', cause: kind === 'timeout' ? { name: 'TimeoutError' } : undefined })
const answer = async (fn: (p: any) => any) => { await flushPromises(); for (const p of pending.splice(0)) { try { p.resolve(fn(p)) } catch (e) { p.reject(e) } } await flushPromises() }
const failAll = async (kind: string) => { await flushPromises(); for (const p of pending.splice(0)) p.reject(toErr(kind)); await flushPromises() }
const btn = (w: any, sel: string) => w.find(sel)

describe('pageFetch 工具', () => {
  it('逾時設定固定 60 秒且不自動重送；每一個頁面讀取都帶它', () => {
    expect(PAGE_FETCH_TIMEOUT_MS).toBe(60000)
    expect(readOpts()).toEqual({ timeout: 60000, retry: 0 })
    expect(readOpts({ query: { a: 1 } })).toEqual({ timeout: 60000, retry: 0, query: { a: 1 } })
  })
  it('逾時與其他失敗分得出來；文字不會是空的', () => {
    expect(isTimeout(toErr('timeout'))).toBe(true)
    expect(isTimeout(new DOMException('x', 'TimeoutError'))).toBe(true)
    expect(isTimeout(toErr('other'))).toBe(false)
    expect(loadFailText('組態檢核', toErr('timeout'))).toMatch(/讀取逾時.*60 秒.*重試/)
    expect(loadFailText('組態檢核', toErr('other'))).toBe('組態檢核讀取失敗：boom')
    expect(loadFailText('組態檢核', { data: { detail: '權限不足' } })).toBe('組態檢核讀取失敗：權限不足')
    expect(loadFailText('x', {})).toContain('未知錯誤')
  })
})

describe('8.2 組態與上線檢核', () => {
  it('頁首三支都帶逾時；全部逾時＝寫「讀取逾時」＋重試，不停在「載入中…」；重試後恢復', async () => {
    const w = mount(AuditPage, { global: { stubs } })
    await flushPromises()
    const head = calls.filter(c => ['/api/config-audit', '/api/drift', '/api/golive'].includes(c.url))
    expect(head).toHaveLength(3)
    for (const c of head) expect(c.opts).toMatchObject({ timeout: 60000, retry: 0 })
    expect(w.text()).toContain('載入中…')
    await failAll('timeout')
    expect(w.text()).not.toContain('載入中…')
    expect(w.find('[data-testid="audit-concl-err"]').exists()).toBe(true)
    expect(w.find('[data-testid="audit-err"]').text()).toContain('讀取逾時')
    expect(w.find('[data-testid="audit-todo"]').exists()).toBe(false)          // 失敗不可以長得像「沒有要處理的事」
    calls.length = 0
    await btn(w, '[data-testid="audit-retry"]').trigger('click')
    expect(calls.filter(c => c.url === '/api/config-audit')).toHaveLength(1)
    await answer(p => (p.url === '/api/config-audit' ? { items: [{ non_compliant: 2 }], summary: { untrustworthy: 0 } } : p.url === '/api/drift' ? { drifts: [] } : { checks: [] }))
    expect(w.find('[data-testid="audit-concl"]').text()).toContain('1 台不合規')
    expect(w.find('[data-testid="audit-err"]').exists()).toBe(false)
  })

  it('只有一支失敗：其他數字照顯示、失敗那項寫原因', async () => {
    const w = mount(AuditPage, { global: { stubs } })
    await answer(p => { if (p.url === '/api/golive') throw toErr('timeout'); return p.url === '/api/config-audit' ? { items: [], summary: {} } : { drifts: [{}] } })
    expect(w.find('[data-testid="audit-concl"]').text()).toContain('1 項偏移待處理')
    expect(w.find('[data-testid="audit-err"]').text()).toContain('上線檢查讀取逾時')
  })

  it('資料來源（覆蓋率）收合時不讀，展開才讀', async () => {
    covMounted = 0
    const w = mount(AuditPage, { global: { stubs } })
    await answer(p => (p.url === '/api/config-audit' ? { items: [], summary: {} } : { drifts: [], checks: [] }))
    expect(covMounted).toBe(0)
    const d = w.find('[data-testid="audit-source"]')
    ;(d.element as HTMLDetailsElement).open = true
    await d.trigger('toggle')
    await flushPromises()
    expect(covMounted).toBe(1)
  })

  it('組態檢核頁籤：檢核結果、已納管對照逾時都有原因＋重試，不是空表；各自重試', async () => {
    const w = mount(ConfigAudit, { global: { stubs } })
    await flushPromises()
    for (const u of ['/api/config-audit', '/api/config-audit/coverage-gap', '/api/scripts']) expect(calls.find(c => c.url === u)?.opts).toMatchObject({ timeout: 60000, retry: 0 })
    expect(w.text()).toContain('載入中…')
    await failAll('timeout')
    expect(w.find('[data-test="ca-load-err"]').text()).toContain('檢核結果讀取逾時')
    expect(w.text()).not.toContain('載入中…')
    calls.length = 0
    await w.find('[data-test="ca-load-retry"]').trigger('click')
    expect(calls.map(c => c.url)).toEqual(['/api/config-audit'])
    await answer(() => ({ items: [], summary: { hosts: 0, untrustworthy: 0, unmatched: 0, no_end_marker: 0, by_platform: [], top_rules: [] } }))
    expect(w.find('[data-test="ca-load-err"]').exists()).toBe(false)
    expect(w.find('[data-test="ca-gap-err"]').text()).toContain('已納管對照讀取逾時')     // 這支還沒重試，仍明講失敗
    calls.length = 0
    await w.find('[data-test="ca-gap-retry"]').trigger('click')
    expect(calls.map(c => c.url)).toEqual(['/api/config-audit/coverage-gap'])
    await answer(() => ({ families: [{ family: 'Linux', onboarded: 3, with_result: 2, missing: 1, missing_rows: [] }] }))
    expect(w.find('[data-test="ca-gap-err"]').exists()).toBe(false)
  })

  it('上線檢查頁籤：逾時寫原因＋重試，成功後清掉', async () => {
    const w = mount(GoliveList, { global: { stubs } })
    await flushPromises()
    expect(calls[0].opts).toMatchObject({ timeout: 60000, retry: 0, query: { status: 'open' } })
    await failAll('timeout')
    expect(w.find('[data-test="golive-err"]').text()).toContain('上線檢查讀取逾時')
    expect(w.find('.tbl').exists()).toBe(false)
    await w.find('[data-test="golive-retry"]').trigger('click')
    await answer(() => ({ checks: [{ asset_serial: 'A', total: 3, done: 1 }] }))
    expect(w.find('[data-test="golive-err"]').exists()).toBe(false)
    expect(w.find('.tbl').text()).toContain('rows=1')
  })
})

describe('8.3 生命週期EOS', () => {
  const SUMMARY = { host_os: { by_status: { expired: 2 }, items: [] }, firmware: { by_status: {}, items: [] }, software: { by_status: {}, items: [] },
    insufficient: { by_status: {}, items: [] }, other: { by_status: {}, items: [] }, hardware: { by_status: { upcoming: 1 }, items: [] } }
  const eosReply = (p: any) => (p.url === '/api/eos/summary' ? SUMMARY : p.url === '/api/eos/follow/overview' ? { tiles: [{ key: 'unreplied', count: 4 }] } : p.url === '/api/inventory/eos/hosts' ? { items: [] } : {})
  const eosStubs = { ...stubs, V2EosLife: EosLife }

  it('頁首與作業系統頁籤共用同一支 /api/eos/summary：第一次只打一支；兩支頁首都帶逾時', async () => {
    route.query = { tab: 'os' }
    const w = mount(EosPage, { global: { stubs: eosStubs } })
    await flushPromises()
    expect(calls.filter(c => c.url === '/api/eos/summary')).toHaveLength(1)
    for (const c of calls.filter(c => c.url !== '/api/inventory/eos/hosts')) expect(c.opts).toMatchObject({ timeout: 60000, retry: 0 })
    await answer(eosReply)
    expect(w.find('[data-testid="eos-concl"]').text()).toContain('已過 EOS 2 台')
    expect(w.find('[data-test="eos-st-expired"]').exists()).toBe(true)              // 作業系統頁籤也畫出來了（用的是頁首那一份）
    expect(calls.filter(c => c.url === '/api/eos/summary')).toHaveLength(1)
  })

  it('頁首逾時：頁首寫原因＋重試；作業系統頁籤也寫「讀取逾時」＋重試，重試會自己再讀一次', async () => {
    route.query = { tab: 'os' }
    const w = mount(EosPage, { global: { stubs: eosStubs } })
    await failAll('timeout')
    expect(w.find('[data-testid="eos-err"]').text()).toContain('讀取逾時')
    expect(w.find('[data-testid="eos-concl-err"]').exists()).toBe(true)
    expect(w.find('[data-test="eos-load-err"]').text()).toContain('EOS 資料讀取逾時')
    calls.length = 0
    await w.find('[data-test="eos-load-retry"]').trigger('click')
    expect(calls.filter(c => c.url === '/api/eos/summary')).toHaveLength(1)           // 重試是自己打一支，不是再拿同一個失敗的結果
    await answer(eosReply)
    expect(w.find('[data-test="eos-load-err"]').exists()).toBe(false)
    expect(w.find('[data-test="eos-st-expired"]').exists()).toBe(true)
  })

  it('單獨掛載（沒有頁首）時作業系統頁籤照舊自己讀', async () => {
    const w = mount(EosLife, { props: { view: 'os' }, global: { stubs } })
    await flushPromises()
    expect(calls.filter(c => c.url === '/api/eos/summary')).toHaveLength(1)
    expect(calls[0].opts).toMatchObject({ timeout: 60000, retry: 0 })
    await answer(eosReply)
    expect(w.find('[data-test="eos-load-err"]').exists()).toBe(false)
  })
})

describe('9.1 待補資料', () => {
  async function mountDatafix() {
    const Wrap = defineComponent({ render: () => h(Suspense, null, { default: () => h(DatafixPage) }) })
    return mount(Wrap, { global: { stubs } })
  }
  it('依單位頁籤：兩支都帶逾時；逾時寫原因＋重試（不是空表）；重試後有資料', async () => {
    const w = await mountDatafix()
    await flushPromises()
    for (const u of ['/api/data-fix', '/api/merge-reviews/auto-matchable']) expect(calls.find(c => c.url === u)?.opts).toMatchObject({ timeout: 60000, retry: 0 })
    await failAll('timeout')
    expect(w.find('[data-testid="datafix-err"]').text()).toContain('讀取逾時')
    expect(w.find('[data-testid="datafix-review-err"]').exists()).toBe(true)         // 待人工審核筆數未取得（原本就有）
    calls.length = 0
    await w.find('[data-testid="datafix-retry"]').trigger('click')
    expect(calls.map(c => c.url)).toEqual(['/api/data-fix'])
    await answer(() => ({ units: [], machines: [], items: [], missing_by_item: {}, missing_machines: 0, score: 100, systems: [], trend: [], machine_count: 0, can_edit: true }))
    expect(w.find('[data-testid="datafix-err"]').exists()).toBe(false)
    expect(w.find('[data-testid="datafix-concl"]').text()).toContain('缺資料 0 台')
  })
})
