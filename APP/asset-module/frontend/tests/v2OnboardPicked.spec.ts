// 6.1 待納管的勾選（納管＝批次在主機上建帳號）：實際交給納管視窗的位址，只能是目前條件下清單裡、而且已勾的。
// 掛整頁＋真的 V2Table，納管視窗用替身接住位址清單；假資料（10.99.x）、無網路。
import { enableAutoUnmount, flushPromises, mount } from '@vue/test-utils'
import { computed, defineAsyncComponent, defineComponent, h, onBeforeUnmount, onMounted, reactive, ref, Suspense, watch } from 'vue'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import * as ipf from '../utils/ipFilter'
import SortTh from '../components/SortTh.vue'
import { useSort, sortRows } from '../composables/useSort'
import Table from '../components/v2/Table.vue'

enableAutoUnmount(afterEach)
const N = 250
const RESULTS = Array.from({ length: N }, (_, i) => {
  const tab = i % 7 === 3 ? 'winrm' : 'ssh'
  return {
    ip: `10.99.${Math.floor(i / 200)}.${(i % 200) + 1}`, hostname: `h${String(i + 1).padStart(3, '0')}`, tab, route: tab, status: 'needs_credential',
    environment: i % 2 ? '測試' : '正式', room: i % 5 ? 'R1' : 'R2', biz_level: i % 10 ? 'L3' : 'L2', open_ports: i % 4 ? '22' : '22,3389',
    os_group: i % 6 ? 'RHEL 8' : 'Ubuntu', os_text: i % 6 ? 'RHEL 8.10' : 'Ubuntu 22.04', os_source: 'CIA',
  }
})
type R = (typeof RESULTS)[number]
const PENDING = { actionable_tabs: ['ssh', 'winrm'], pending_tabs: ['ssh', 'winrm'], tab_label: { ssh: 'SSH 收集', winrm: 'WinRM 收集' }, results: RESULTS }
const PROGRESS = { server: { pct: 0, onboarded: 0, online: 0, gap_to_target: 0 }, target_pct: 90, observed: { observed_count: 0, days: 30, total: 0, by_family: [], cumulative_days: 0, month_end_crossed: true }, server_families: [], onboarded_total: 0, rows: [] }
const route = reactive({ query: {} as Record<string, any>, hash: '', path: '/v2/onboard' })
const clean = (o: any) => Object.fromEntries(Object.entries(o ?? {}).filter(([, v]) => v !== undefined))

const Single = defineComponent({ props: ['ip'], setup(p) { return () => h('div', { 'data-test': 'modal-single', 'data-ips': p.ip }) } })
const Batch = defineComponent({ props: ['ips'], setup(p) { return () => h('div', { 'data-test': 'modal-batch', 'data-ips': (p.ips ?? []).join(',') }) } })
const Win = defineComponent({ props: ['rows'], setup(p) { return () => h('div', { 'data-test': 'modal-win', 'data-ips': (p.rows ?? []).map((r: any) => r.ip).join(',') }) } })

beforeEach(() => {
  route.query = { tab: 'pending' }; route.hash = ''
  for (const [k, v] of Object.entries({ ...ipf, ref, reactive, computed, onMounted, onBeforeUnmount, watch, defineAsyncComponent, useSort, sortRows })) vi.stubGlobal(k, v)
  vi.stubGlobal('definePageMeta', () => {})
  vi.stubGlobal('useToast', () => ({ showToast: () => {} }))
  vi.stubGlobal('useAuth', () => ({ isAdmin: ref(true), isViewer: ref(false) }))
  vi.stubGlobal('useRoute', () => route)
  vi.stubGlobal('useRouter', () => ({ replace: (x: any) => { if (x.query) route.query = clean(x.query) } }))
  vi.stubGlobal('useRuntimeConfig', () => ({ public: { apiBase: '' } }))
  vi.stubGlobal('useV2ExportName', () => () => '待納管')
  vi.stubGlobal('useTableExport', () => ({ exportTable: () => {}, busy: ref(false) }))
  vi.stubGlobal('useGuardedFetch', () => ({
    guardedFetch: async (url: string, opts: any) => {
      if (url !== '/api/tools/alive-check/batch') return {}
      const ips: string[] = opts.body.ips
      return { summary: { total: ips.length, alive: ips.length, no_response: 0, unknown: 0 }, items: ips.map(ip => ({ ip, result: 'alive' })) }
    },
  }))
  vi.stubGlobal('useApi', () => ({
    apiFetch: async (url: string) => {
      if (url === '/api/v2/onboard/pending') return JSON.parse(JSON.stringify(PENDING))
      if (url === '/api/onboard/failures') return { summary: { total: 0, by_reason: {} }, items: [] }
      if (url === '/api/v2/onboard/progress') return PROGRESS
      return {}
    },
  }))
})

const Pass = defineComponent({ setup(_, { slots }) { return () => h('div', slots.default?.()) } })
const Page = defineComponent({ props: ['modelValue', 'tabs', 'width'], setup(_, { slots }) { return () => h('div', [slots.title?.(), slots.conclusion?.(), slots.tab?.()]) } })
const Link = defineComponent({ props: ['to'], setup(p, { slots, attrs }) { return () => h('a', { ...attrs, href: typeof p.to === 'string' ? p.to : JSON.stringify(p.to) }, slots.default?.()) } })

async function open() {
  const Onboard = (await import('../pages/v2/onboard.vue')).default
  const w = mount(defineComponent({ setup: () => () => h(Suspense, null, { default: () => h(Onboard) }) }),
    { global: { components: { V2Table: Table, SortTh, V2Page: Page, NuxtLink: Link, OnboardModal: Single, BatchOnboardModal: Batch, WinOnboardModal: Win }, stubs: { ClientOnly: Pass, InfoNote: true, V2BizLinks: true, V2OcpTag: true } } })
  await flushPromises(); await flushPromises()
  return w
}
const rows = (w: any) => w.findAll('tbody tr[data-r]')
const head = (w: any) => w.find('thead input[type="checkbox"]')
const chip = (w: any, t: string) => w.findAll('button.chip').find((b: any) => b.text().startsWith(t))!
const btn = (w: any, t: string) => w.findAll('button').find((b: any) => b.text().startsWith(t))!
const search = (w: any) => w.find('input[aria-label="IP／網段／名稱"]')
const sel = (w: any, label: string) => w.find(`select[aria-label="${label}"]`)
const tool = (w: any) => w.find('[data-test="pend-picked"]')
const tick = async (w: any, i: number) => { await rows(w)[i].find('input[type="checkbox"]').setValue(true) }
/** 按下兩顆納管鈕（停用的不按），回傳實際交給視窗的位址 */
async function sent(w: any) {
  const ssh = w.find('[data-test="pend-ssh"]')
  if (ssh.attributes('disabled') === undefined) await ssh.trigger('click')
  const win = btn(w, 'Windows 納管')
  if (win.attributes('disabled') === undefined) await win.trigger('click')
  const of = (names: string[]) => names.flatMap(n => (w.find(`[data-test="${n}"]`).exists() ? w.find(`[data-test="${n}"]`).attributes('data-ips').split(',') : []))
  return { ssh: of(['modal-single', 'modal-batch']), win: of(['modal-win']) }
}
const PAGE1 = RESULTS.slice(0, 100)
const want = (keep: (r: R) => boolean) => ({
  ssh: PAGE1.filter(r => r.tab === 'ssh' && keep(r)).map(r => r.ip),
  win: PAGE1.filter(r => r.tab === 'winrm' && keep(r)).map(r => r.ip),
})

const CONDITIONS: [string, (w: any) => Promise<unknown>, (w: any) => Promise<unknown>, (r: R) => boolean][] = [
  ['搜尋字', w => search(w).setValue('h00'), w => search(w).setValue(''), r => r.hostname.startsWith('h00')],
  ['環境', w => chip(w, '正式').trigger('click'), w => chip(w, '全部').trigger('click'), r => r.environment === '正式'],
  ['開放埠', w => sel(w, '開放埠').setValue('3389'), w => sel(w, '開放埠').setValue(''), r => r.open_ports.includes('3389')],
  ['機房', w => sel(w, '機房').setValue('R2'), w => sel(w, '機房').setValue(''), r => r.room === 'R2'],
  ['等級', w => sel(w, '等級').setValue('L2'), w => sel(w, '等級').setValue(''), r => r.biz_level === 'L2'],
  ['作業系統', w => w.find('[data-test="pend-os-Ubuntu"]').trigger('click'), w => w.find('[data-test="pend-os-all"]').trigger('click'), r => r.os_group === 'Ubuntu'],
  ['收集方式', async () => { route.query = { tab: 'pending', route: 'winrm' } }, async () => { route.query = { tab: 'pending' } }, r => r.tab === 'winrm'],
  ['網址帶位址', async () => { route.query = { tab: 'pending', ip: '10.99.0.4' } }, async () => { route.query = { tab: 'pending' } }, r => r.ip === '10.99.0.4'],
]

describe('6.1 待納管：實際送出的位址', () => {
  it('表頭勾選只勾本頁（精確台數），取消清掉全部；提示字講清楚', async () => {
    const w = await open()
    expect(head(w).attributes('title')).toBe('勾選＝本頁全部；取消＝清掉全部勾選（含其他頁）')
    await head(w).setValue(true)
    expect(await sent(w)).toEqual(want(() => true))
    await btn(w, '»').trigger('click')
    await head(w).setValue(true)
    expect(tool(w).text()).toBe('已勾 150 台，其中 100 台不在這一頁')     // » 是最後一頁（50 列）
    await head(w).setValue(false)
    expect(tool(w).exists()).toBe(false)
  })

  it.each(CONDITIONS)('套「%s」：只送清單上已勾的；清掉條件不復活', async (_name, apply, undo, keep) => {
    const w = await open()
    await head(w).setValue(true)
    await apply(w); await flushPromises()
    const expected = want(keep)
    expect(expected.ssh.length + expected.win.length).toBeGreaterThan(0)
    expect(expected.ssh.length + expected.win.length).toBeLessThan(100)
    expect(await sent(w)).toEqual(expected)
    await undo(w); await flushPromises()
    const w2n = expected.ssh.length + expected.win.length
    expect(tool(w).text().startsWith(`已勾 ${w2n} 台`)).toBe(true)
    expect(w.find('[data-test="pend-ssh"]').text()).toBe(`納管 SSH（${expected.ssh.length}）`)
    expect(btn(w, 'Windows 納管').text()).toBe(`Windows 納管（${expected.win.length}）`)
  })

  it('清單外的位址就算進了勾選狀態也不送出（送出集合以目前清單為準）', async () => {
    const w = await open()
    await chip(w, '正式').trigger('click'); await flushPromises()
    w.findComponent(Table).vm.$emit('update:selected', { '10.99.0.1': true, '10.99.0.2': true, '10.99.0.3': true })
    await flushPromises()
    expect(await sent(w)).toEqual({ ssh: ['10.99.0.1', '10.99.0.3'], win: [] })
  })

  it('切到別的上方頁籤就清掉，切回來不復活', async () => {
    const w = await open()
    await tick(w, 0)
    route.query = { tab: 'failed' }; await flushPromises(); await flushPromises()
    route.query = { tab: 'pending' }; await flushPromises(); await flushPromises()
    expect(tool(w).exists()).toBe(false)
    expect(await sent(w)).toEqual({ ssh: [], win: [] })
  })

  it('不在本頁的勾選用警示色講出來；全在本頁就只寫台數', async () => {
    const w = await open()
    await tick(w, 0)
    expect(tool(w).text()).toBe('已勾 1 台')
    expect(tool(w).classes()).toContain('muted')
    await btn(w, '»').trigger('click')
    expect(tool(w).text()).toBe('已勾 1 台，其中 1 台不在這一頁')
    expect(tool(w).classes()).toContain('offpage')
  })

  it('重新偵測存活後留在原來那一頁；改篩選才回第 1 頁', async () => {
    const w = await open()
    await btn(w, '»').trigger('click')
    expect(w.find('.pager').text()).toContain('第 3／3 頁')
    await tick(w, 0)
    await btn(w, '重新偵測存活').trigger('click'); await flushPromises(); await flushPromises()
    expect(w.find('.pager').text()).toContain('第 3／3 頁')
    expect(rows(w)[0].text()).toContain('h201')
    expect(tool(w).text()).toBe('已勾 1 台')
    await chip(w, '正式').trigger('click'); await flushPromises()
    expect(w.find('.pager').text()).toContain('第 1／2 頁')
  })

  it('網址帶了選項裡沒有的值：清掉，清單不是空的', async () => {
    route.query = { tab: 'pending', env: '不存在', port: '9999', room: 'R9', level: 'L9' }
    const w = await open()
    expect(route.query).toEqual({ tab: 'pending' })
    expect(rows(w).length).toBe(100)
  })

  it('網址帶的是選項裡有的值：資料載完仍留著', async () => {
    route.query = { tab: 'pending', env: '測試', room: 'R2' }
    const w = await open()
    expect(route.query).toMatchObject({ env: '測試', room: 'R2' })
    expect(rows(w).length).toBe(RESULTS.filter(r => r.environment === '測試' && r.room === 'R2').length)
  })

  it('帶位址跳進來：擋住那台的舊條件（下拉與搜尋字）清掉', async () => {
    const w = await open()
    await chip(w, '正式').trigger('click')
    await sel(w, '機房').setValue('R2')
    await search(w).setValue('h001')
    route.query = { tab: 'newdev' }; await flushPromises()
    route.query = { tab: 'pending', ip: '10.99.0.2' }; await flushPromises(); await flushPromises()
    expect(rows(w).length).toBe(1)
    expect(rows(w)[0].text()).toContain('h002')
    expect(route.query).toEqual({ tab: 'pending', ip: '10.99.0.2' })
    expect((search(w).element as HTMLInputElement).value).toBe('')
  })

  it('納管進度頁「更多」連到 4.1 影響範圍查詢的正式頁', async () => {
    route.query = { tab: 'progress' }
    const w = await open()
    expect(w.find('[data-test="prog-impact"]').attributes('href')).toBe('/v2/incident?tab=impact')
  })
})

describe('共用表格的兩個開關：沒給就跟原本一樣', () => {
  const list = (n: number) => Array.from({ length: n }, (_, i) => ({ key: String(i) }))
  const table = (extra: Record<string, unknown> = {}) => mount(Table, { props: { rows: list(250), cols: [{ k: 'key', label: '鍵' }], selectable: true, ...extra } })
  const pager = (w: any) => w.find('.pager').text()

  it('沒給 pageResetKey：列一換就回第 1 頁；表頭提示字是「全選本頁」', async () => {
    const w = table()
    await btn(w, '»').trigger('click')
    await w.setProps({ rows: list(250) })
    expect(pager(w)).toContain('第 1／3 頁')
    expect(head(w).attributes('title')).toBe('全選本頁')
  })

  it('有給 pageResetKey：列重算留在原頁、頁數變少退到最後一頁、依據變了回第 1 頁', async () => {
    const w = table({ pageResetKey: 'a' })
    await btn(w, '»').trigger('click')
    await w.setProps({ rows: list(250) })
    expect(pager(w)).toContain('第 3／3 頁')
    await w.setProps({ rows: list(150) })
    expect(pager(w)).toContain('第 2／2 頁')
    await w.setProps({ pageResetKey: 'b' })
    expect(pager(w)).toContain('第 1／2 頁')
  })
})
