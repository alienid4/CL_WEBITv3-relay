/**
 * U209：同一頁第一次打開，同一支端點只打一次（10.1 月報 preview、8.2 組態檢核清單、3.2 架構圖），畫面內容不變；
 * 之後的重讀（換月、重試、切頁籤回來）照舊重新打，不留快取。
 */
import { enableAutoUnmount, flushPromises, mount } from '@vue/test-utils'
import { computed, defineAsyncComponent, defineComponent, h, nextTick, onBeforeUnmount, onMounted, reactive, ref, Suspense, watch } from 'vue'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { useLatest } from '../composables/useLatest'
import { inflight } from '../utils/inflight'
import AuditPage from '../pages/v2/audit.vue'
import ReportPage from '../pages/v2/report.vue'
import ArchPage from '../pages/v2/arch.vue'
import ConfigAudit from '../components/v2/ConfigAudit.vue'
import MonthlyExport from '../components/v2/MonthlyExport.vue'
import ArchDiagram from '../components/v2/ArchDiagram.vue'

let pending: { url: string; opts: any; resolve: (v: any) => void; reject: (e: any) => void }[] = []
const calls: string[] = []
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
  vi.stubGlobal('useApi', () => ({ apiFetch: (url: string, opts: any) => new Promise((resolve, reject) => { calls.push(url); pending.push({ url, opts, resolve, reject }) }) }))
})
afterEach(() => vi.unstubAllGlobals())
enableAutoUnmount(afterEach)

const pass = defineComponent({ setup(_p, { slots }) { return () => h('span', slots.default?.()) } })
const V2Page = defineComponent({ props: ['modelValue', 'tabs'], setup(_p, { slots }) { return () => h('main', [slots.title?.(), slots.conclusion?.(), slots.tab?.(), slots.default?.()]) } })
const V2Table = defineComponent({ props: ['rows'], setup(p) { return () => h('div', { class: 'tbl' }, `rows=${(p.rows ?? []).length}`) } })
const Link = defineComponent({ props: ['to'], setup(_p, { slots }) { return () => h('a', slots.default?.()) } })
const base = { V2Page, V2Table, V2Coverage: pass, InfoNote: pass, NuxtLink: Link, ClientOnly: pass }
const answer = async (fn: (url: string) => any) => { await flushPromises(); for (const p of pending.splice(0)) { try { p.resolve(fn(p.url)) } catch (e) { p.reject(e) } } await flushPromises() }
const count = (u: string) => calls.filter(c => c === u).length

describe('inflight：只共用還沒回來的那一支', () => {
  it('回來前同一支；回來後（成功或失敗）重新打', async () => {
    let n = 0
    const done: ((ok: boolean) => void)[] = []
    const x = inflight(() => new Promise<number>((res, rej) => { n++; const me = n; done.push(ok => (ok ? res(me) : rej(new Error('x')))) }))
    const a = x(); const b = x()
    expect(a).toBe(b); expect(n).toBe(1)
    done[0](true); await flushPromises()
    const c = x(); c.catch(() => {}); expect(n).toBe(2); expect(c).not.toBe(a)
    done[1](false); await flushPromises()
    x().catch(() => {}); expect(n).toBe(3)
  })
})

describe('10.1 月報', () => {
  const now = new Date()
  const thisYm = `${now.getFullYear()}-${String(now.getMonth() + 1).padStart(2, '0')}`
  const PREVIEW = { year_month: thisYm, generated_at: 'x', sections: [{ name: '甲段', construct: 'c', source: 's', has_data: false, error: '壞了' }], external_source: '', snapshot: null, previous: null }
  const reply = (u: string) => (u === '/api/monthly-report/preview' ? JSON.parse(JSON.stringify(PREVIEW)) : { snapshots: [] })
  const stubs = { ...base, V2MonthlyExport: MonthlyExport }

  it('本月：preview 只打一次，頁首與月報匯出都有內容', async () => {
    route.query = { ym: thisYm }
    const w = mount(ReportPage, { global: { stubs } })
    await flushPromises()
    expect(count('/api/monthly-report/preview')).toBe(1)
    await answer(reply); await answer(reply)
    expect(w.find('[data-report-concl]').text()).toContain('取得失敗 1 段')
    expect(w.find('.tbl').text()).toBe('rows=1')
    expect(count('/api/monthly-report/preview')).toBe(1)
    route.query = { ym: '2020-01' }                                  // 換月照舊自己打
    await flushPromises()
    expect(count('/api/monthly-report/preview')).toBe(2)
  })

  it('看別的月份：兩支各打各的', async () => {
    route.query = { ym: '2020-01' }
    mount(ReportPage, { global: { stubs } })
    await flushPromises()
    expect(count('/api/monthly-report/preview')).toBe(2)
  })
})

describe('8.2 組態檢核', () => {
  const stubs = { ...base, V2ConfigAudit: ConfigAudit }
  const reply = (u: string) => (u === '/api/config-audit' ? { items: [{ id: 1, hostname: 'a', ip: '10.99.0.1', platform: 'AIX', non_compliant: 2, total: 3, compliant: 1, error: 0, not_applicable: 0, trustworthy: true, completeness: '完整', coverage: 100 }], summary: { hosts: 1, untrustworthy: 0, unmatched: 0, no_end_marker: 0, by_platform: [] } }
    : u === '/api/scripts' ? { items: [] } : u === '/api/config-audit/coverage-gap' ? { families: [] } : { drifts: [], checks: [] })

  it('清單只打一次，頁首數字照舊', async () => {
    const w = mount(AuditPage, { global: { stubs } })
    await flushPromises()
    expect(count('/api/config-audit')).toBe(1)
    await answer(reply)
    expect(w.find('[data-testid="audit-concl"]').text()).toContain('1 台不合規')
    expect(w.find('[data-test="ca-load-err"]').exists()).toBe(false)
    expect(count('/api/config-audit')).toBe(1)
  })

  it('那一支失敗：兩邊都照實說失敗；重試重新打', async () => {
    const w = mount(AuditPage, { global: { stubs } })
    await answer(u => { if (u === '/api/config-audit') throw new Error('boom'); return reply(u) })
    expect(w.find('[data-testid="audit-err"]').text()).toContain('組態檢核讀取失敗')
    expect(w.find('[data-test="ca-load-err"]').text()).toContain('檢核結果讀取失敗')
    await w.find('[data-test="ca-load-retry"]').trigger('click')
    expect(count('/api/config-audit')).toBe(2)
  })
})

describe('3.2 架構圖', () => {
  const VC = { clusters: [], totals: { clusters: 7, esxi: 8, vm: 9 } }
  const OCP = { clusters: [], locations: [], environments: [], totals: { ungrouped: 0 } }
  const reply = (u: string) => (u === '/api/arch/vcenter' ? VC : u === '/api/arch/ocp' ? OCP : {})
  const stubs = { ...base, V2ArchDiagram: ArchDiagram, V2OcpDetail: pass, V2OcpApi: pass, V2PowerVm: pass }
  const Host = defineComponent({ setup: () => () => h(Suspense, null, { default: () => h(ArchPage) }) })

  for (const t of ['vcenter', 'ocp']) {
    it(`停在 ${t} 圖進頁面：那一支只打一次；切走再回來重讀`, async () => {
      route.query = { tab: t }
      mount(Host, { global: { stubs } })
      await answer(reply); await answer(reply)
      expect(count(`/api/arch/${t}`)).toBe(1)
      route.query = { tab: 'powervm' }
      await flushPromises()
      route.query = { tab: t }
      await flushPromises()
      expect(count(`/api/arch/${t}`)).toBe(2)
    })
  }

  it('頁首那一支失敗：圖照舊自己讀', async () => {
    mount(Host, { global: { stubs } })
    await answer(u => { if (u === '/api/arch/vcenter') throw new Error('boom'); return reply(u) })
    expect(count('/api/arch/vcenter')).toBe(2)
  })
})
