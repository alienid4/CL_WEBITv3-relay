// U95（2.117.0）(h)＋U95-R1 M-3：主機頁 /v2/machine/<key> 遇到 OpenShift 節點（後端 machine.ocp，非 VMware）——
// 標題旁全站 V2OcpTag（帶叢集名）＋看叢集；整頁不畫任何納管元件、沒有［納管］按鈕；「要你處理」不列「尚未納管」；
// B3 寫固定短語「不納管（經叢集 API）」、不連 6.1；標題旁不掛「已納管／未納管」標籤。
// 實掛整頁（子元件替身、API 全假、10.99.x、demo-sit），再加一條結構守門：納管入口只准出現在 H6 既有的 v-else 分支。
import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { enableAutoUnmount, flushPromises, mount } from '@vue/test-utils'
import { computed, defineComponent, h, nextTick, onBeforeUnmount, onMounted, onUnmounted, reactive, ref, Suspense, watch, watchEffect } from 'vue'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

enableAutoUnmount(afterEach)
const src = readFileSync(resolve(process.cwd(), 'pages/v2/machine/[key].vue'), 'utf-8')

const route = reactive({ params: { key: 'C-1' } as Record<string, any>, query: {} as Record<string, any>, hash: '' })
const machine = (over: Record<string, any> = {}) => ({
  mode: 'machine', key: 'C-1', name: 'node-c1', conclusion: '', vmware: false, vmware_legacy: false, core: null,
  badge: { code: 'OCP', label: 'OpenShift', vm: false, os_class: null, note: null, version_label: null },
  status: { level: 'ok', label: '運作中' },
  who_is: { hostname: 'node-c1', ips: ['10.99.63.1'], serials: ['C-1'], model: null, os: 'CoreOS 4.12', environment: '測試', is_vm: false,
    asset_status: '使用中', hw_serial: null, hw_serial_note: null, exist_label: null, retired: false },
  systems: [], same_system: [],
  people: { owner: '', custodian: '', ap_user: '', usage_unit: '', ap_owner: '', ap_department: '', contacts: [] },
  where: { room: null, rack: null, u_start: null, u_end: null, rack_raw: null, esxi: [], rack_info: null },
  alive: { status: { level: 'ok', label: '運作中' }, last_seen_any: null, exist_label: null, exist_score: null, onboarded: false, collect: null },
  impact: { ok: false, reason: '', link: '', systems_all: [], at_least: 0, deps_note: null },
  lpar_host: null, roles: {},
  ocp: { cluster: 'demo-sit' },
  ...over,
})
let RES: any = machine()

const Spy = (cls: string) => defineComponent({ props: ['ips'], setup() { return () => h('div', { class: cls }) } })
const OcpTag = defineComponent({ props: ['cluster', 'to'], setup(p, { attrs }) { return () => h('b', { ...attrs, class: 'ocp-tag', 'data-to': p.to ?? '' }, p.cluster ? `OCP 節點｜${p.cluster}` : 'OCP 節點') } })
const Page = defineComponent({ props: ['modelValue', 'tabs', 'width'], setup(_, { slots }) { return () => h('div', [slots.title?.(), slots.conclusion?.(), slots.actions?.(), slots.default?.(), slots.tab?.()]) } })
const Link = defineComponent({ props: ['to'], setup(p, { slots, attrs }) { return () => h('a', { ...attrs, href: typeof p.to === 'string' ? p.to : JSON.stringify(p.to) }, slots.default?.()) } })

beforeEach(() => {
  RES = machine(); route.query = {}; route.params = { key: 'C-1' }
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
    if (url === '/api/v2/machine') return JSON.parse(JSON.stringify(RES))
    if (url === '/api/v2/machine/summary') return { sections: [], impact_total: { known: false } }
    if (url === '/api/v2/routine') return { windows: [], items: [] }
    if (url === '/api/v2/machine/ops') return { events: [], items: [] }
    if (url === '/api/v2/machine/profile') return { pending: [], eos: null }
    return {}
  } }))
})
afterEach(() => vi.unstubAllGlobals())

async function mountMachine() {
  const P = (await import('../pages/v2/machine/[key].vue')).default
  const w = mount(defineComponent({ setup: () => () => h(Suspense, null, { default: () => h(P) }) }), {
    shallow: true,
    global: { stubs: { V2Page: Page, NuxtLink: Link, V2OcpTag: OcpTag, V2HostOnboardAction: Spy('onb-action'), OnboardModal: Spy('onb-modal'), Suspense: false, '[key]': false } },
  })
  await flushPromises(); await flushPromises(); await flushPromises()
  return w
}

describe('主機頁 OCP 節點（U95 h／R1 M-3，實掛）', () => {
  it('OCP 節點：有 OcpTag（帶叢集、連叢集）與看叢集；整頁沒有納管元件、沒有［納管］按鈕；B3 固定短語；不掛納管狀態標籤', async () => {
    const w = await mountMachine()
    expect(w.find('h1').text()).toBe('node-c1')
    const tag = w.find('[data-test="m-ocp-tag"]')
    expect(tag.text()).toBe('OCP 節點｜demo-sit')
    expect(tag.attributes('data-to')).toBe('/v2/arch?tab=ocpdetail&cluster=demo-sit')
    expect(w.find('[data-test="m-ocp-cluster"]').attributes('href')).toBe('/v2/arch?tab=ocpdetail&cluster=demo-sit')
    expect(w.find('[data-test="m-ocp-h6"]').text()).toBe('不納管・經叢集 API')
    expect(w.find('[data-test="m-ocp-b3"]').text()).toBe('不納管（經叢集 API）')
    expect(w.findAll('.onb-action').length).toBe(0)
    expect(w.findAll('.onb-modal').length).toBe(0)
    expect(w.findAll('button').filter((b: any) => /納管/.test(b.text())).length).toBe(0)
    expect(w.findAll('a').filter((a: any) => (a.attributes('href') || '').includes('/v2/onboard')).length).toBe(0)
    expect(w.find('[data-test="onb-tag"]').exists()).toBe(false)
    expect(w.text()).not.toContain('尚未納管')
  })
  it('對照組：一般 Linux（ocp 為 null）照舊有納管元件、沒有 OCP 標籤', async () => {
    RES = machine({ ocp: null, badge: { code: 'LNX', label: 'Linux', vm: false, os_class: null, note: null, version_label: null } })
    const w = await mountMachine()
    expect(w.findAll('.onb-action').length).toBe(1)
    expect(w.find('[data-test="m-ocp-tag"]').exists()).toBe(false)
  })
  it('VMware 優先：vmware 為真時就算後端給了 ocp 也不標 OCP、不給納管', async () => {
    RES = machine({ vmware: true })
    const w = await mountMachine()
    expect(w.find('[data-test="m-ocp-tag"]').exists()).toBe(false)
    expect(w.findAll('.onb-action').length).toBe(0)
  })
})

describe('結構守門：納管入口只准在 H6 既有的 v-else 分支', () => {
  it('V2HostOnboardAction／OnboardModal／openOnboard／/api/onboard 在模板裡只出現在 H6 的 v-else（前面先判 VMware、再判 OCP）', () => {
    const tpl = src.slice(src.indexOf('<template>'))
    const occ = (re: RegExp) => [...tpl.matchAll(re)].map(x => x.index!)
    const acts = occ(/<V2HostOnboardAction\b/g)
    expect(acts.length).toBe(1)
    const h6 = tpl.indexOf('<span class="ix">H6</span>')
    const h6End = tpl.indexOf('</dd>', h6)
    expect(acts[0]).toBeGreaterThan(h6)
    expect(acts[0]).toBeLessThan(h6End)
    expect(tpl.slice(acts[0], acts[0] + 40)).toContain('<V2HostOnboardAction v-else')
    const seg = tpl.slice(h6, acts[0])
    expect(seg.indexOf('v-if="m.vmware"')).toBeGreaterThan(-1)
    expect(seg.indexOf('v-else-if="ocpNode"')).toBeGreaterThan(seg.indexOf('v-if="m.vmware"'))
    for (const re of [/<OnboardModal\b/g, /\/api\/onboard\b/g, /openOnboard/g]) {
      for (const i of occ(re)) expect(i > h6 && i < h6End, `${re} 出現在 H6 以外（位置 ${i}）`).toBe(true)
    }
    // script 裡也不准自己打納管端點
    expect(src.slice(0, src.indexOf('<template>'))).not.toMatch(/\/api\/onboard\b/)
  })
  it('要你處理：OCP 節點不列「尚未納管」（條件含 !ocpNode）', () => {
    expect(src).toContain("if (!retired && !mm.vmware && !ocpNode.value && pl && (pl.phase === 'not_onboarded' || pl.phase === 'failed'))")
  })
})
