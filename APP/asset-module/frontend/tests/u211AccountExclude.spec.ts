/**
 * U211：排除／納回遇到資料庫忙碌（503）要把那句話顯示給使用者；操作紀錄的排除／納回有中文名、篩得到。
 * 掛載真元件、API 全假、無網路；示範資料只用 10.99.x。
 */
import { enableAutoUnmount, flushPromises, mount } from '@vue/test-utils'
import { computed, defineComponent, h, nextTick, onBeforeUnmount, onMounted, reactive, ref, watch } from 'vue'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { useLatest } from '../composables/useLatest'
import AccountOps from '../components/v2/AccountOps.vue'
import Activity from '../components/v2/Activity.vue'

const route = reactive<{ query: Record<string, string> }>({ query: {} })
const toasts: [string, string][] = []
const V2Table = defineComponent({ props: ['rows', 'cols', 'prefix'], setup(p, { slots }) {
  return () => h('div', { 'data-prefix': p.prefix }, (p.rows ?? []).map((r: any) => h('div', { class: 'row' },
    (p.cols ?? []).map((c: any) => h('span', { class: `c-${c.k}` }, slots[`cell-${c.k}`] ? slots[`cell-${c.k}`]!({ row: r }) : String(c.text ? c.text(r) : r[c.k] ?? ''))))))
} })
const pass = defineComponent({ setup(_p, { slots }) { return () => h('span', slots.default?.()) } })
const opts = { global: { components: { V2Table, InfoNote: pass, NuxtLink: pass } } }
async function settle() { for (let i = 0; i < 6; i++) { await flushPromises(); await nextTick() } }

beforeEach(() => {
  route.query = {}
  toasts.length = 0
  for (const [k, v] of Object.entries({ ref, reactive, computed, watch, onMounted, onBeforeUnmount, useLatest })) vi.stubGlobal(k, v)
  vi.stubGlobal('useRoute', () => route)
  vi.stubGlobal('useRouter', () => ({ replace: (o: any) => { route.query = Object.fromEntries(Object.entries(o.query || {}).filter(([, v]) => v)) as any } }))
  vi.stubGlobal('useAuth', () => ({ canWrite: ref(true), isViewer: ref(false), isAdmin: ref(true) }))
  vi.stubGlobal('useToast', () => ({ showToast: (m: string, k: string) => { toasts.push([m, k]) } }))
  vi.stubGlobal('useClipboard', () => ({ copy: async () => true }))
})
afterEach(() => vi.unstubAllGlobals())
enableAutoUnmount(afterEach)

describe('排除／納回：資料庫忙碌', () => {
  for (const [name, excluded] of [['排除', false], ['納回', true]] as const) {
    it(`${name}收到 503：顯示「資料庫忙碌，請稍後重試」`, async () => {
      route.query = { tab: 'identity', ax: '1' }
      const host = { asset_serial: 'A-1', hostname: 'h1', ip: '10.99.1.1', excluded, state: null }
      vi.stubGlobal('useApi', () => ({ apiFetch: async (url: string) => {
        if (url === '/api/accounts/exclude') throw Object.assign(new Error('[PUT] 503 Service Unavailable'), { statusCode: 503, data: { detail: '資料庫忙碌，請稍後重試' } })
        if (url === '/api/accounts/hosts') return { hosts: [host], manage: [host] }
        return { summary: { has_data: true }, thresholds: {} }
      } }))
      const w = mount(AccountOps, opts)
      await settle()
      const button = w.find('[data-prefix="X"] button')
      expect(button.text()).toBe(name)
      await button.trigger('click')
      await settle()
      expect(toasts).toEqual([['操作失敗：資料庫忙碌，請稍後重試', 'error']])
    })
  }
})

describe('操作紀錄：排除主機／納回主機', () => {
  it('清單顯示中文、篩選鈕帶對的動作代碼', async () => {
    const urls: string[] = []
    const row = (id: number, action: string) => ({ id, at: '2026-12-30 10:00:00', username: 'u', ip: '10.99.1.9', method: 'PUT', path: 'p', status: 200, duration_ms: null, action })
    vi.stubGlobal('useApi', () => ({ apiFetch: async (url: string) => {
      urls.push(url)
      return url.startsWith('/api/activity/summary')
        ? { days: 7, by_user: [], login_failed: 0, total: 2 }
        : { total: 2, limit: 200, offset: 0, rows: [row(1, 'account_exclude'), row(2, 'account_include')], retain_days: 180 }
    } }))
    const w = mount(Activity, opts)
    await settle()
    expect(w.findAll('.c-act').map(c => c.text())).toEqual(['排除主機', '納回主機'])
    for (const [label, code] of [['排除主機', 'account_exclude'], ['納回主機', 'account_include']]) {
      await w.findAll('button.chip').find(b => b.text() === label)!.trigger('click')
      await settle()
      expect(urls.filter(u => u.startsWith('/api/activity?')).at(-1)).toContain(`action=${code}`)
    }
  })
})
