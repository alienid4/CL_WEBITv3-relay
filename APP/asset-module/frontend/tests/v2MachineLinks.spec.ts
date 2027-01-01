/**
 * X18（12-30）：主機頁 /v2/machine/<key> 的「補登」要帶這台的系統代號、「6.1 納管作業」要帶這台的 IP。
 * 實掛整頁（子元件替身、API 全假、10.99.x）。只驗連結，納管入口本身不動。
 */
import { enableAutoUnmount, flushPromises, mount } from '@vue/test-utils'
import { computed, defineComponent, h, nextTick, onBeforeUnmount, onMounted, onUnmounted, reactive, ref, Suspense, watch, watchEffect } from 'vue'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

enableAutoUnmount(afterEach)
const route = reactive({ params: { key: 'C-1' } as Record<string, any>, query: {} as Record<string, any>, hash: '' })
let systems: any[] = []
let ips: string[] = []
let impactTotal: any = { known: false }
const machine = () => ({
  mode: 'machine', key: 'C-1', name: 'host-1', conclusion: '', vmware: false, vmware_legacy: false, core: null,
  badge: { code: 'LNX', label: 'Linux', vm: false, os_class: null, note: null, version_label: null },
  status: { level: 'ok', label: '運作中' },
  who_is: { hostname: 'host-1', ips, serials: ['C-1'], model: null, os: null, environment: '測試', is_vm: false,
    asset_status: '使用中', hw_serial: null, hw_serial_note: null, exist_label: null, retired: false },
  systems, same_system: [],
  people: { owner: '', custodian: '', ap_user: '', usage_unit: '', ap_owner: '', ap_department: '', contacts: [] },
  where: { room: null, rack: null, u_start: null, u_end: null, rack_raw: null, esxi: [], rack_info: null },
  alive: { status: { level: 'ok', label: '運作中' }, last_seen_any: null, exist_label: null, exist_score: null, onboarded: false, collect: null },
  impact: { ok: false, reason: '', link: '', systems_all: [], at_least: 0, deps_note: null },
  lpar_host: null, roles: {}, ocp: null,
})
const Onb = defineComponent({ emits: ['plan'], setup(_p, { emit }) {
  onMounted(() => emit('plan', { phase: 'ready', mgmt: '未納管', collectText: '', reason: '' }))
  return () => h('div', { class: 'onb-action' })
} })
const Page = defineComponent({ props: ['modelValue', 'tabs', 'width'], setup(_, { slots }) { return () => h('div', [slots.title?.(), slots.conclusion?.(), slots.actions?.(), slots.default?.(), slots.tab?.()]) } })
const Link = defineComponent({ props: ['to'], setup(p, { slots, attrs }) { return () => h('a', { ...attrs, href: typeof p.to === 'string' ? p.to : JSON.stringify(p.to) }, slots.default?.()) } })

beforeEach(() => {
  route.query = {}; route.params = { key: 'C-1' }; impactTotal = { known: false }
  systems = [{ api_id: 'N-001', name: '示範系統' }, { api_id: 'N-002', name: '另一個' }]; ips = ['10.99.63.7', '10.99.63.8']
  for (const [k, v] of Object.entries({ ref, reactive, computed, onMounted, onBeforeUnmount, onUnmounted, watch, watchEffect, nextTick })) vi.stubGlobal(k, v)
  vi.stubGlobal('definePageMeta', () => {})
  vi.stubGlobal('useToast', () => ({ showToast: () => {} }))
  vi.stubGlobal('useAuth', () => ({ isAdmin: ref(true), isViewer: ref(false) }))
  vi.stubGlobal('useRoute', () => route)
  vi.stubGlobal('useRouter', () => ({ replace: async (x: any) => { route.query = x.query ?? route.query } }))
  vi.stubGlobal('useRuntimeConfig', () => ({ public: { apiBase: '' } }))
  vi.stubGlobal('useFeatureFlags', () => ({ flags: ref([]), ensureLoaded: async () => {} }))
  vi.stubGlobal('navigateTo', async () => {})
  vi.stubGlobal('useApi', () => ({ apiFetch: async (url: string) => {
    if (url === '/api/v2/machine') return machine()
    if (url === '/api/v2/machine/summary') return { sections: [], impact_total: impactTotal }
    if (url === '/api/v2/routine') return { windows: [], items: [] }
    if (url === '/api/v2/machine/ops') return { events: [], items: [] }
    if (url === '/api/v2/machine/profile') return { pending: [], eos: null }
    if (url === '/api/contacts/card') return { oncall: [] }
    return {}
  } }))
})
afterEach(() => vi.unstubAllGlobals())

async function mountMachine() {
  const P = (await import('../pages/v2/machine/[key].vue')).default
  const w = mount(defineComponent({ setup: () => () => h(Suspense, null, { default: () => h(P) }) }), {
    shallow: true,
    global: { stubs: { V2Page: Page, NuxtLink: Link, V2HostOnboardAction: Onb, Suspense: false, '[key]': false } },
  })
  for (let i = 0; i < 4; i++) await flushPromises()
  return w
}
const hrefs = (w: any) => w.findAll('a').map((a: any) => a.attributes('href') || '')

describe('主機頁連到別頁要帶定位（X18）', () => {
  it('「補登」帶系統代號、到值班分頁；「6.1 納管作業」帶這台第一個 IP', async () => {
    const w = await mountMachine()
    expect(hrefs(w)).toContain('/v2/settings?st=contacts&tab=oncall&api=N-001')
    expect(w.findAll('a').find((a: any) => a.text() === '6.1 納管作業')!.attributes('href')).toBe('/v2/onboard?tab=pending&ip=10.99.63.7')
  })
  it('沒有系統、沒有 IP：連結仍可用，不帶空參數', async () => {
    systems = []; ips = []
    const w = await mountMachine()
    expect(hrefs(w)).toContain('/v2/settings?st=contacts&tab=oncall')
    expect(w.findAll('a').find((a: any) => a.text() === '6.1 納管作業')!.attributes('href')).toBe('/v2/onboard?tab=pending')
  })
})

describe('主機頁標示（X07／X23）', () => {
  it('「影響範圍」頁籤數字帶單位「台」', async () => {
    impactTotal = { known: true, hosts: 12 }
    const w = await mountMachine()
    const tabs = w.findComponent(Page).props('tabs') as { k: string; label: string }[]
    expect(tabs.find(t => t.k === 'impact')!.label).toBe('影響範圍 12 台')
  })
  it('實體機：H4 虛擬化寫「不適用」，I2 類型照舊寫「實體機」', async () => {
    const w = await mountMachine()
    const h4 = w.findAll('dt').find((d: any) => d.text() === 'H4虛擬化')!
    expect(h4.element.nextElementSibling!.textContent!.trim()).toBe('不適用')
    expect(w.findAll('.strip .f').find((f: any) => f.text().startsWith('I2 類型'))!.find('b').text()).toBe('實體機')
  })
})
