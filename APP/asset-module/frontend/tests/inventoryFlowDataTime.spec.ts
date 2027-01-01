// U206①：盤點流程按「開始盤點」之前看得到資料時間；確認句照實講凍結的是各台最後一次收到的資料。
import { enableAutoUnmount, flushPromises, mount } from '@vue/test-utils'
import { computed, defineComponent, h, onMounted, reactive, ref, Suspense, watch } from 'vue'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { sortRows, useSort } from '../composables/useSort'
import Table from '../components/v2/Table.vue'

enableAutoUnmount(afterEach)
afterEach(() => vi.unstubAllGlobals())
const pass = defineComponent({ setup(_, { slots }) { return () => h('span', slots.default?.()) } })
const PageStub = defineComponent({ props: ['modelValue', 'tabs'], setup(_p, { slots }) { return () => h('main', [slots.title?.(), slots.conclusion?.(), slots.actions?.(), slots.default?.(), slots.tab?.()]) } })

async function mountFlow() {
  for (const [k, v] of Object.entries({ ref, computed, watch, onMounted, reactive, useSort, sortRows })) vi.stubGlobal(k, v)
  const route = reactive({ query: { tab: 'tasks' } as Record<string, any> })
  vi.stubGlobal('useRoute', () => route)
  vi.stubGlobal('useRouter', () => ({ replace: (o: any) => { route.query = { ...o.query } } }))
  vi.stubGlobal('useRuntimeConfig', () => ({ public: { apiBase: '' } }))
  vi.stubGlobal('useApi', () => ({ apiFetch: async (url: string) => (url.endsWith('/tasks')
    ? { items: [{ id: 1, title: 't', created_at: '2026-12-18 08:00', scope: '4 台主機', size: 6, diff_open: 0 }], can_edit: true, data_time: { oldest: '2026-12-01 08:00', newest: '2026-12-29 23:10' } }
    : {}) }))
  const guardedFetch = vi.fn()
  vi.stubGlobal('useGuardedFetch', () => ({ guardedFetch }))
  vi.stubGlobal('useToast', () => ({ showToast: () => {} }))
  vi.stubGlobal('useNavVisibility', () => ({ canSee: () => true }))
  vi.stubGlobal('useAuth', () => ({ isViewer: ref(false), isAdmin: ref(true) }))
  vi.stubGlobal('useTableExport', () => ({ exportTable: () => {}, busy: ref(false) }))
  vi.stubGlobal('useV2ExportName', () => () => 'x')
  const Flow = (await import('../components/v2/InventoryFlow.vue')).default
  const w = mount(defineComponent({ setup: () => () => h(Suspense, null, { default: () => h(Flow, { kind: 'account', no: '7.2', title: '帳號盤點', itemLabel: '帳號' }) }) }),
    { global: { components: { V2Table: Table, V2Page: PageStub, NuxtLink: pass, SortTh: pass }, stubs: { InfoNote: true, ClientOnly: pass, V2CoverageGate: true, CoverageGate: true } } })
  await flushPromises(); await flushPromises()
  return { w, guardedFetch }
}

describe('U206① 開始盤點前的資料時間', () => {
  it('畫面先列最舊與最新；確認句不再說「今天的結果」，按取消不送出', async () => {
    const confirm = vi.fn(() => false)
    const { w, guardedFetch } = await mountFlow()
    window.confirm = confirm
    expect(w.find('[data-testid="flow-data-time"]').text()).toContain('2026-12-01 08:00')
    expect(w.find('[data-testid="flow-data-time"]').text()).toContain('2026-12-29 23:10')
    await w.findAll('button').find(b => b.text() === '開始盤點')!.trigger('click'); await flushPromises()
    const said = String((confirm.mock.calls[0] as any)[0])
    expect(said).toContain('各台最後一次收到的帳號資料')
    expect(said).toContain('最舊 2026-12-01 08:00，最新 2026-12-29 23:10')
    expect(said).not.toContain('今天的結果')
    expect(guardedFetch).not.toHaveBeenCalled()
  })
})
