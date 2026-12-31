/**
 * U204 連不到（W-U204-R1）：儀表板狀態篩選與籌碼的筆數、合規矩陣「稽核發現」的收集狀態欄與單台依據。
 * 掛載真元件、API 全假、無網路；示範資料只用 10.99.x。
 */
import { enableAutoUnmount, flushPromises, mount } from '@vue/test-utils'
import { computed, defineComponent, h, nextTick, onBeforeUnmount, onMounted, reactive, ref, watch } from 'vue'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { useLatest } from '../composables/useLatest'
import { useSort } from '../composables/useSort'
import AccountDashboard from '../components/v2/AccountDashboard.vue'
import AccountMatrix from '../components/v2/AccountMatrix.vue'
import AccountOps from '../components/v2/AccountOps.vue'
import AccountPage from '../pages/v2/inventory/account.vue'

const route = reactive<{ path: string; query: Record<string, string> }>({ path: '/v2/inventory/matrix', query: {} })
const host = (n: number, state: string, onboarded: boolean) => ({
  ip: `10.99.1.${n}`, hostname: `h${n}`, asset_serial: null, os_bucket: 'linux', accounts: 1, human: 0, sudoers: 0, never_login: 0,
  findings: 0, findings_high: 0, onboarded, collect_state: state,
})
const HOSTS = [host(1, '正常', true), host(2, '正常', true), host(3, '連不到', false), host(4, '正常', false)]
const FIND = { id: 7, rule_id: 'R1', label: 'x', severity: 'high', verdict: 'fail', law: '規範', username: 'a', ip: '10.99.1.3', hostname: 'h3',
  asset_serial: null, detail: 'x', gecos: null, note: null, status: 'open', exempt_until: null, decided_by: null, decided_at: null,
  contradiction: false, os_bucket: 'linux', collect_state: '連不到' }
const UNREACH = [{ ips: '10.99.1.3', last_ok_at: '2026-12-28 01:00:00', last_fail_at: '2026-12-29 03:00:00', reason: 'Connection timed out' }]
const api = async (url: string) => {
  if (url === '/api/accounts/inventoried-hosts') return { items: HOSTS, os_counts: { linux: 4, windows: 0, aix: 0, ocp: 0, unknown: 0 }, finding_buckets: ['linux'] }
  if (url === '/api/accounts/findings') return { items: [FIND], summary: { has_data: true, fail_high: 1, fail_medium: 0, unknown: 0, accounts: 4, privileged: 0, humans: 0 }, unreachable: UNREACH }
  if (url === '/api/accounts') return { items: HOSTS.map(x => ({ ip: x.ip, username: 'root', uid: 0, os_bucket: 'linux' })), hidden_builtin: 0 }
  if (url === '/api/accounts/ocp-clusters') return { enabled: false, clusters: [] }
  return { items: [] }
}
const V2Table = defineComponent({ props: ['rows', 'cols', 'exportCols', 'prefix'], setup(p, { slots }) {
  return () => h('div', { 'data-prefix': p.prefix, 'data-cols': (p.cols ?? []).map((c: any) => c.label).join('|') }, (p.rows ?? []).map((r: any) => h('div', { class: 'row' },
    (p.cols ?? []).map((c: any) => h('span', { class: `c-${c.k}` }, slots[`cell-${c.k}`] ? slots[`cell-${c.k}`]!({ row: r }) : String(c.text ? c.text(r) : r[c.k] ?? ''))))))
} })
const V2Page = defineComponent({ props: ['tabs'], setup(_p, { slots }) { return () => h('div', [slots.title?.(), slots.conclusion?.(), slots.default?.(), slots.tab?.()]) } })
const pass = defineComponent({ setup(_p, { slots }) { return () => h('span', slots.default?.()) } })
const tbl = { V2Table, V2Page, InfoNote: pass, NuxtLink: pass, SortTh: pass, V2AccountDashboard: pass }

beforeEach(() => {
  route.query = {}
  for (const [k, v] of Object.entries({ ref, reactive, computed, watch, onMounted, onBeforeUnmount, useLatest, useSort })) vi.stubGlobal(k, v)
  vi.stubGlobal('useRoute', () => route)
  vi.stubGlobal('useRouter', () => ({ replace: () => {}, push: () => {}, resolve: (o: any) => ({ fullPath: o.path }) }))
  vi.stubGlobal('useAuth', () => ({ canWrite: ref(true), isViewer: ref(false), isAdmin: ref(true) }))
  vi.stubGlobal('useToast', () => ({ showToast: () => {} }))
  vi.stubGlobal('useRuntimeConfig', () => ({ public: { apiBase: '' } }))
  vi.stubGlobal('httpReason', async () => '')
  vi.stubGlobal('useApi', () => ({ apiFetch: api }))
})
afterEach(() => vi.unstubAllGlobals())
enableAutoUnmount(afterEach)

async function settle() { for (let i = 0; i < 6; i++) { await flushPromises(); await nextTick() } }

describe('儀表板主機表：狀態篩選與籌碼', () => {
  async function open() {
    const w = mount(AccountDashboard, { global: { components: tbl, stubs: { InfoNote: pass, NuxtLink: pass } } })
    await settle()
    await w.find('[data-test="hosts-toggle"]').trigger('click')
    return w
  }
  const rows = (w: any) => w.find('[data-prefix="H"]').findAll('.row').length

  it('先選狀態再點籌碼：畫面列數＝籌碼數字', async () => {
    const w = await open()
    await w.find('[data-test="hosts-state"]').setValue('連不到')
    expect(rows(w)).toBe(1)
    const chip = w.find('[data-test="hosts-onboarded"]')
    await chip.trigger('click')
    expect(rows(w)).toBe(Number(chip.find('b').text()))
    expect((w.find('[data-test="hosts-state"]').element as HTMLSelectElement).value).toBe('')
  })

  it('先點籌碼再選狀態：列數＝狀態選項上的數字', async () => {
    const w = await open()
    await w.find('[data-test="hosts-onboarded"]').trigger('click')
    await w.find('[data-test="hosts-state"]').setValue('連不到')
    expect(rows(w)).toBe(1)
  })
})

describe('合規矩陣稽核發現', () => {
  const opts = { global: { components: tbl } }

  it('有「收集狀態」欄，值是連不到', async () => {
    route.query = { tab: 'findings' }
    const w = mount(AccountMatrix, opts)
    await settle()
    const table = w.find('[data-prefix="F"]')
    expect(table.attributes('data-cols')).toContain('收集狀態')
    expect(table.find('.c-collect_state').text()).toBe('連不到')
  })

  it('單台依據列出最後成功收集與最後失敗時間', async () => {
    route.query = { tab: 'findings', ip: '10.99.1.3' }
    const w = mount(AccountMatrix, opts)
    await settle()
    const basis = w.find('[data-test="unreach-basis"]').text()
    expect(basis).toContain('2026-12-28 01:00:00')
    expect(basis).toContain('2026-12-29 03:00:00')
  })
})

describe('管理排除清單：排除前的確認', () => {
  const HOSTS_EX = [
    { asset_serial: 'A-1', hostname: 'h1', ip: '10.99.1.1', excluded: false, state: null },
    { asset_serial: 'A-3', hostname: 'h3', ip: '10.99.1.3', excluded: false, state: '連不到' },
  ]
  let puts: any[] = []
  async function open(answer: boolean) {
    puts = []
    route.query = { tab: 'identity', ax: '1' }
    const confirm = vi.fn(() => answer)
    vi.stubGlobal('confirm', confirm)
    window.confirm = confirm
    vi.stubGlobal('useClipboard', () => ({ copy: async () => {} }))
    vi.stubGlobal('useApi', () => ({ apiFetch: async (url: string, o: any = {}) => {
      if (url === '/api/accounts/exclude') { puts.push(o.body); return {} }
      if (url === '/api/accounts/hosts') return { hosts: [HOSTS_EX[0]], manage: HOSTS_EX }
      return { items: [], summary: { has_data: true }, thresholds: {} }
    } }))
    const w = mount(AccountOps, { global: { components: tbl } })
    await settle()
    return { confirm, button: (i: number) => w.find('[data-prefix="X"]').findAll('.row')[i]!.find('button') }
  }

  it('連不到那一列：確認文字講明會清資料、要等收成功才有；按取消就不送', async () => {
    const { confirm, button } = await open(false)
    await button(1).trigger('click')
    await settle()
    const text = String((confirm.mock.calls as any[])[0]?.[0])
    expect(text).toContain('會清掉這台已收到的帳號與稽核資料')
    expect(text).toContain('收集成功')
    expect(puts).toEqual([])
  })

  it('按確定才送出；一般列照舊不問', async () => {
    const { confirm, button } = await open(true)
    await button(1).trigger('click')
    await settle()
    expect(confirm).toHaveBeenCalledTimes(1)
    expect(puts).toEqual([{ asset_serial: 'A-3', exclude: true }])
    confirm.mockClear()
    await button(0).trigger('click')
    await settle()
    expect(confirm).not.toHaveBeenCalled()
    expect(puts.length).toBe(2)
  })
})

describe('彙總數字的註', () => {
  it('講明帳號數、特權、真人含舊資料', async () => {
    const w = mount(AccountDashboard, { global: { components: tbl, stubs: { InfoNote: pass, NuxtLink: pass } } })
    await settle()
    expect(w.text()).toContain('帳號數、特權、真人含上次沒收到與連不到主機上一次成功收到的資料')
  })
})

describe('7.2 頁首分隔字', () => {
  async function header(unreachable: number) {
    const Flow = defineComponent({ setup(_p, { slots }) { return () => h('div', slots.aside?.()) } })
    for (const [k, v] of Object.entries({
      definePageMeta: () => {}, useNavVisibility: () => ({ canSee: () => true }), navigateTo: () => {},
      useGuardedFetch: () => ({ guardedFetch: async () => ({}) }),
      useApi: () => ({ apiFetch: async () => ({ items: [], summary: { has_data: true, covered_machines: 1, target_machines: 2, unreachable_machines: unreachable } }) }),
    })) vi.stubGlobal(k, v)
    const w = mount(AccountPage, { global: { components: { ...tbl, V2InventoryFlow: Flow } } })
    await settle()
    return w.find('[data-testid="collect-state"]').text().replace(/\s+/g, '')
  }

  it('連不到 0 台：不會出現兩個連在一起的分隔字', async () => {
    const text = await header(0)
    expect(text).toContain('上次收集')
    expect(text).not.toContain('・｜')
  })

  it('有連不到：排在涵蓋之後、上次收集之前', async () => {
    expect(await header(1)).toContain('・連不到1台｜上次收集')
  })
})
