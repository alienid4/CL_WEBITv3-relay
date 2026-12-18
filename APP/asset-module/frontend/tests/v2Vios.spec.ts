/**
 * 2026-12-11 獨立審查第 2、10 點：6.2 設備收集「VIOS」頁籤
 *   - 某段這次沒收到、以前收過：狀態寫「只收到一半（NPIV 對應沿用上次（時間））」，數字是保留下來的列數
 *   - 從沒收過的段落：寫「沒有資料」
 *   - 最近一次線上收集失敗：狀態寫「失敗（原因種類）」；明細上方標最近一次失敗與資料是哪一次的
 */
import { enableAutoUnmount, flushPromises, mount } from '@vue/test-utils'
import { computed, defineComponent, h, onMounted, reactive, ref, watch } from 'vue'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { useLatest } from '../composables/useLatest'
import Vios from '../components/v2/Vios.vue'

let pending: { url: string; opts: any; resolve: (v: any) => void; reject: (e: any) => void }[] = []
const route = reactive<{ query: Record<string, string> }>({ query: {} })
beforeEach(() => {
  pending = []; route.query = {}
  for (const [k, v] of Object.entries({ ref, reactive, computed, watch, onMounted, useLatest })) vi.stubGlobal(k, v)
  vi.stubGlobal('useRoute', () => route)
  vi.stubGlobal('useToast', () => ({ showToast: () => {} }))
  vi.stubGlobal('useAuth', () => ({ isAdmin: ref(false), canWrite: ref(true), isViewer: ref(false) }))
  vi.stubGlobal('useApi', () => ({ apiFetch: (url: string, opts: any) => new Promise((resolve, reject) => pending.push({ url, opts, resolve, reject })) }))
})
afterEach(() => vi.unstubAllGlobals())
enableAutoUnmount(afterEach)

const V2Table = defineComponent({ props: ['rows', 'cols', 'prefix'], setup(p, { slots }) {
  return () => h('div', { 'data-prefix': p.prefix }, (p.rows ?? []).map((r: any) => h('div', { class: 'row', 'data-ip': r.ip },
    (p.cols ?? []).map((c: any) => h('span', { class: `c-${c.k}` }, slots[`cell-${c.k}`] ? slots[`cell-${c.k}`]!({ row: r }) : String(r[c.k] ?? ''))))))
} })
const pass = defineComponent({ setup(_p, { slots }) { return () => h('span', slots.default?.()) } })
const opts = { global: { components: { V2Table, InfoNote: pass, NuxtLink: pass } } }
const flush = async (fn: (p: any) => any) => { await flushPromises(); for (const p of pending.splice(0)) p.resolve(fn(p)); await flushPromises() }

const NOW = new Date().toISOString().slice(0, 19).replace('T', ' ')
const LIST = { total: 3, collected: 2, items: [
  { ip: '10.99.3.1', name: 'DEMO-VIOS1', collected: true, collected_at: NOW, npiv_count: 3, vscsi_count: 2, port_count: 2,
    missing: ['lsmap_npiv'], carried: { lsmap_npiv: '2026-12-10 10:00:00' }, last_kind: 'partial', last_failed: false },
  { ip: '10.99.3.2', name: 'DEMO-VIOS2', collected: true, collected_at: NOW, npiv_count: null, vscsi_count: 1, port_count: 2,
    missing: ['lsmap_npiv'], carried: {}, last_kind: 'partial', last_failed: false },
  { ip: '10.99.3.3', name: 'DEMO-VIOS3', collected: false, collected_at: null, last_kind: 'auth', kind_label: '認證失敗', last_failed: true },
] }

describe('VIOS 頁籤（審查第 2、10 點）', () => {
  it('沒收到的段落：以前收過標沿用上次時間、從沒收過標沒有資料；最近失敗標失敗種類', async () => {
    const w = mount(Vios, opts)
    await flush(() => LIST)
    const st = (ip: string) => w.find(`[data-ip="${ip}"] .c-st`).text()
    expect(st('10.99.3.1')).toBe('只收到一半（NPIV 對應沿用上次（2026-12-10 10:00））')
    expect(w.find('[data-ip="10.99.3.1"] .c-npiv_count').text()).toBe('3')
    expect(st('10.99.3.2')).toBe('只收到一半（NPIV 對應沒有資料）')
    expect(st('10.99.3.3')).toContain('失敗：帳號或密碼不對')        // U121：四頁籤同一套失敗字樣
  })
  it('明細：標沿用上次時間與最近一次失敗', async () => {
    route.query = { tab: 'vios', vd: '10.99.3.1' }
    const w = mount(Vios, opts)
    await flush(p => (p.url === '/api/vios/hosts' ? LIST : {
      ip: '10.99.3.1', collected_at: '2026-12-10 10:00:00', last_kind: 'connect', last_attempt_at: '2026-12-11 07:00:00',
      last_message: '連不上：Connection refused', npiv: [], vscsi: [], ports: [], unmapped_vhosts: [],
      data: { missing: ['lsmap_npiv'], carried: { lsmap_npiv: '2026-12-09 18:00:00' }, failed: {} } }))
    expect(w.find('[data-test="vios-partial"]').text()).toBe('只收到一半：NPIV 對應沿用上次（2026-12-09 18:00）')
    expect(w.find('[data-test="vios-last-fail"]').text()).toContain('連不上：Connection refused')
  })
})
