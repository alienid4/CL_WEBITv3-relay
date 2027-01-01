/**
 * X13（12-30）：6.2「N 台未收集」的「查看」點進去只列那 N 台——四類設備（SAN／FlashSystem／HMC／VIOS）。
 * 守門：按鈕上的數字＝落地頁列數；落地網址帶 un=1、篩選看得見、可一鍵清掉、其他網址參數照留。
 */
import { enableAutoUnmount, flushPromises, mount } from '@vue/test-utils'
import { computed, defineComponent, h, onBeforeUnmount, onMounted, reactive, ref, Suspense, watch } from 'vue'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { useLatest } from '../composables/useLatest'
import { isUncollected } from '../utils/deviceScope'
import Collect from '../pages/v2/collect.vue'
import Flash from '../components/v2/Flash.vue'
import Hmc from '../components/v2/Hmc.vue'
import San from '../components/v2/San.vue'
import Vios from '../components/v2/Vios.vue'

const route = reactive<{ path: string; query: Record<string, string> }>({ path: '/v2/collect', query: {} })
let bodies: Record<string, any> = {}
beforeEach(() => {
  route.query = {}; bodies = {}
  for (const [k, v] of Object.entries({ ref, reactive, computed, watch, onMounted, onBeforeUnmount, useLatest })) vi.stubGlobal(k, v)
  vi.stubGlobal('definePageMeta', () => {})
  vi.stubGlobal('useRoute', () => route)
  vi.stubGlobal('useRouter', () => ({ replace: () => {} }))
  vi.stubGlobal('useToast', () => ({ showToast: () => {} }))
  vi.stubGlobal('useAuth', () => ({ isAdmin: ref(false), canWrite: ref(false), isViewer: ref(true) }))
  vi.stubGlobal('useApi', () => ({ apiFetch: async (url: string) => bodies[url] ?? { items: [], total: 0, collected: 0 } }))
})
afterEach(() => vi.unstubAllGlobals())
enableAutoUnmount(afterEach)

const V2Table = defineComponent({ props: ['rows', 'prefix', 'empty', 'exportName'], setup(p) {
  return () => h('div', { 'data-prefix': p.prefix, 'data-export': p.exportName }, (p.rows ?? []).length
    ? (p.rows as any[]).map((r: any) => h('div', { class: 'row', 'data-no': r.__no }, r.ip)) : p.empty)
} })
const pass = defineComponent({ setup(_p, { slots }) { return () => h('span', slots.default?.()) } })
const Link = defineComponent({ props: ['to'], setup(p, { slots }) { return () => h('a', { 'data-to': JSON.stringify(p.to) }, slots.default?.()) } })
const V2Page = defineComponent({ props: ['modelValue', 'tabs', 'width'], setup(_p, { slots }) { return () => h('div', [slots.title?.(), slots.conclusion?.(), slots.tab?.()]) } })
const comps = { V2Table, V2Page, InfoNote: pass, NuxtLink: Link, ClientOnly: pass, CollectLog: pass, OfflineMarkModal: pass, AliveCheck: pass,
  V2DeviceScopeBar: pass, V2DeviceScopeBatch: pass, V2DeviceScopeHost: pass, V2DeviceScopeCell: pass, V2San: pass, V2SanFabric: pass, V2Flash: pass, V2Vios: pass, V2Hmc: pass }

const KINDS = [
  { k: 'san', url: '/api/san/switches', C: San, prefix: 'S', label: 'SAN 交換器' },
  { k: 'flash', url: '/api/flash/systems', C: Flash, prefix: 'F', label: 'IBM FlashSystem' },
  { k: 'hmc', url: '/api/hmc/consoles', C: Hmc, prefix: 'H', label: 'HMC' },
  { k: 'vios', url: '/api/vios/hosts', C: Vios, prefix: 'V', label: 'VIOS' },
]
/** 開關關：兩台收過、三台沒收過；HMC 另有一列未登記補列（不算台數） */
function plain(kind: string) {
  const items: any[] = [1, 2, 3, 4, 5].map(i => ({ ip: `10.99.1.${i}`, hostname: `d${i}`, collected: i <= 2, environment: '正式' }))
  if (kind === 'hmc') items.push({ ip: '10.99.1.9', hostname: '', collected: false, unlisted: true })
  return { items, total: 5, collected: 2, unlisted: kind === 'hmc' ? 1 : 0 }
}
/** 三層開：待處理 4（收過 1）＋疑似沒在用 2 → 未收集 3 */
function layered(kind: string) {
  const mk = (i: number, layer: string, at: string | null) => ({ ip: `10.99.2.${i}`, hostname: `d${i}`, collected: !!at, layer, scope_key: `k${i}`, basis: { collected_at: at, reason: '' } })
  const items: any[] = [mk(1, 'in_use', '2026-12-20 01:00:00'), mk(2, 'in_use', null), mk(3, 'pending', null), mk(4, 'pending', null), mk(5, 'suspect', null), mk(6, 'suspect', null)]
  if (kind === 'hmc') items.push({ ip: '10.99.2.9', hostname: '', collected: false, unlisted: true })
  const header = { n_active: 6, in_use: 2, pending: 2, suspect: 2, work: 4, work_collected: 1, uncollected: 3, collected: 1 }
  return { items, total: 6, collected: 1, header, layers: true, unlisted: kind === 'hmc' ? 1 : 0 }
}
const settle = async () => { await flushPromises(); await flushPromises() }
const pageWith = async () => {
  const w = mount(defineComponent({ render: () => h(Suspense, null, { default: () => h(Collect) }) }), { global: { components: comps } })
  await settle(); return w
}

describe.each([['三層開', layered, 3], ['三層關', plain, 3]])('6.2 查看未收集（%s）', (_n, body, want) => {
  for (const K of KINDS) {
    it(`${K.label}：按鈕數字＝落地列數`, async () => {
      bodies = { [K.url]: body(K.k) }
      const page = await pageWith()
      const item = page.findAll('[data-testid="collect-todo-item"]').find(x => x.text().includes(`${K.label} ${want} 台未收集`))!
      expect(item, page.text()).toBeTruthy()
      const to = JSON.parse(item.find('a').attributes('data-to')!)
      expect(to.query).toEqual({ tab: K.k, un: '1' })

      route.query = to.query
      const w = mount(K.C, { global: { components: comps } })
      await settle()
      const rows = w.findAll(`[data-prefix="${K.prefix}"] .row`)
      expect(rows.length).toBe(want)
      const noOf = (list: any[]) => Object.fromEntries(list.map(r => [r.text(), r.attributes('data-no')]))
      const narrowed = noOf(rows)      // 只看未收集時的項次
      expect(w.find(`[data-prefix="${K.prefix}"]`).attributes('data-export')).toContain('未收集')
      // 篩選看得見、可一鍵清掉
      const chip = w.find('[data-test="uncollected-only"]')
      expect(chip.text()).toContain('✕')
      expect(JSON.parse(chip.attributes('data-to')!).query).toEqual({ tab: K.k })
      // 清掉之後列回全部
      route.query = { tab: K.k }
      await settle()
      const all = w.findAll(`[data-prefix="${K.prefix}"] .row`)
      expect(all.length).toBeGreaterThan(want)
      for (const [ip, no] of Object.entries(narrowed)) expect(noOf(all)[ip]).toBe(no)     // 篩不篩同一台同一個項次
      expect(w.find('[data-test="uncollected-only"]').text()).not.toContain('✕')
      expect(JSON.parse(w.find('[data-test="uncollected-only"]').attributes('data-to')!).query).toEqual({ tab: K.k, un: '1' })
    })
  }
})

describe('isUncollected', () => {
  it('有 basis 看組的收集時間；沒有看 collected；未登記補列不算', () => {
    expect(isUncollected({ collected: true, basis: { collected_at: null } })).toBe(true)
    expect(isUncollected({ collected: false, basis: { collected_at: '2026-12-01' } })).toBe(false)
    expect(isUncollected({ collected: false })).toBe(true)
    expect(isUncollected({ collected: false, unlisted: true })).toBe(false)
  })
})
