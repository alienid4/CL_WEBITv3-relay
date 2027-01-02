// W-PICK（2.128.3）：會連主機／設備的清單，送出的只能是畫面上看得到而且勾了的列。
// 全部掛真的 V2Table（含滿 20 列自動出現的搜尋框），釘住「搜尋／篩選後，實際交給送出動作的位址」。假資料。
import { enableAutoUnmount, flushPromises, mount } from '@vue/test-utils'
import { computed, defineComponent, h, nextTick, onBeforeUnmount, onMounted, reactive, ref, Suspense, watch } from 'vue'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import Table from '../components/v2/Table.vue'
import FileTransfer from '../components/v2/FileTransfer.vue'
import FtHosts from '../components/v2/FileTransferHosts.vue'
import FtCmd from '../components/v2/FileTransferCmd.vue'
import FtFiles from '../components/v2/FileTransferFiles.vue'
import Funnel from '../components/v2/Funnel.vue'
import AdoptManaged from '../components/v2/AdoptManaged.vue'
import HostUnregistered from '../components/v2/HostUnregistered.vue'
import Flash from '../components/v2/Flash.vue'
import Hmc from '../components/v2/Hmc.vue'
import San from '../components/v2/San.vue'
import Vios from '../components/v2/Vios.vue'
import Risk from '../pages/v2/risk.vue'
import Hosts from '../pages/v2/hosts.vue'
import BatchAuto from '../components/v2/BatchAuto.vue'
import AdoptCollect from '../components/v2/AdoptCollect.vue'
import Connections from '../components/v2/Connections.vue'
import RowActions from '../components/RowActions.vue'
import { sortRows, useSort } from '../composables/useSort'
import { useLatest } from '../composables/useLatest'
import { pickRiskTab, riskTabKeys } from '../utils/riskTabs'
import { candRows } from '../utils/hkCandidates'

enableAutoUnmount(afterEach)
let calls: { url: string; opts: any }[] = []
let asked: string[] = []
let confirmAns = true
let answer: (url: string, opts: any) => any = () => ({})
const route = reactive<{ path: string; query: Record<string, any> }>({ path: '/v2/x', query: {} })

beforeEach(() => {
  calls = []; asked = []; confirmAns = true; route.query = {}
  const g: Record<string, any> = { ref, reactive, computed, watch, onMounted, onBeforeUnmount, nextTick, useSort, sortRows, useLatest, pickRiskTab, riskTabKeys, candRows }
  for (const [k, v] of Object.entries(g)) vi.stubGlobal(k, v)
  vi.stubGlobal('definePageMeta', () => {})
  vi.stubGlobal('useRoute', () => route)
  vi.stubGlobal('useRouter', () => ({ replace: (x: any) => { route.query = Object.fromEntries(Object.entries(x.query || {}).filter(([, v]) => v !== undefined)) } }))
  vi.stubGlobal('useRuntimeConfig', () => ({ public: { apiBase: '' } }))
  vi.stubGlobal('useToast', () => ({ showToast: () => {} }))
  vi.stubGlobal('useAuth', () => ({ isAdmin: ref(true), canWrite: ref(true), isViewer: ref(false) }))
  vi.stubGlobal('useTableExport', () => ({ exportTable: () => {}, busy: ref(false) }))
  vi.stubGlobal('useV2ExportName', () => (s: string) => s)
  vi.stubGlobal('useNavVisibility', () => ({ canSee: () => true }))
  const api = async (url: string, opts: any = {}) => { calls.push({ url, opts }); return answer(url, opts) }
  vi.stubGlobal('useApi', () => ({ apiFetch: api }))
  vi.stubGlobal('useGuardedFetch', () => ({ guardedFetch: api }))
  const ask = (m: string) => { asked.push(m); return confirmAns }
  vi.stubGlobal('confirm', ask)
  window.confirm = ask as any
})
afterEach(() => vi.unstubAllGlobals())

const slotStub = defineComponent({ setup(_p, { slots }) { return () => h('span', slots.default?.()) } })
const none = defineComponent({ setup() { return () => h('i') } })
const stubs = { V2Table: Table, InfoNote: slotStub, NuxtLink: slotStub, ClientOnly: slotStub, SortTh: { template: '<th><slot /></th>' } }
const N = 25                                                  // ≥20 列：表格自帶搜尋框會出現
const ip = (i: number) => `10.99.1.${i}`
const nums = Array.from({ length: N }, (_, i) => i + 1)
const nameOf = (i: number) => (i <= 3 ? `alpha${i}` : `beta${i}`)
const post = (url: string) => calls.filter(c => c.url === url && c.opts?.method === 'POST')
const settle = async () => { await flushPromises(); await nextTick(); await flushPromises() }
const table = (w: any) => w.findComponent(Table)
/** 表頭全選（只勾本頁＝25 列內全部，max 預設夠大時）*/
const pickAllHead = async (w: any) => { await table(w).find('th.cb input').setValue(true); await settle() }
/** 在表格自帶的搜尋框打字 */
const tableSearch = async (w: any, q: string) => { await table(w).find('input[type=search]').setValue(q); await settle() }
const btn = (w: any, t: string) => w.findAll('button').find((b: any) => b.text().includes(t))
const checkedCount = (w: any) => table(w).findAll('td.cb input').filter((i: any) => i.element.checked).length

describe('V2Table prune-hidden', () => {
  const rows = nums.map(i => ({ key: `k${i}`, name: nameOf(i) }))
  const all = Object.fromEntries(rows.map(r => [r.key, true]))
  function mnt(extra: Record<string, unknown>) {
    const sel = ref<Record<string, boolean>>({ ...all })
    const emitted: Record<string, boolean>[] = []
    const Wrap = defineComponent({ setup() { return () => h(Table, { rows, cols: [{ k: 'name', label: '名稱' }], selectable: true, max: 100, selected: sel.value, ...extra,
      'onUpdate:selected': (v: Record<string, boolean>) => { emitted.push(v); sel.value = v } }) } })
    return { w: mount(Wrap, { global: { stubs } }), sel, emitted }
  }
  it('預設（沒開）：表格搜尋篩掉列，勾選一個都不動、不發事件', async () => {
    const { w, sel, emitted } = mnt({})
    await tableSearch(w, 'alpha')
    expect(Object.keys(sel.value).length).toBe(N)
    expect(emitted).toEqual([])
  })
  it('開了：篩掉的列取消勾選；清掉搜尋字不復活', async () => {
    const { w, sel } = mnt({ pruneHidden: true })
    await tableSearch(w, 'alpha')
    expect(Object.keys(sel.value).sort()).toEqual(['k1', 'k2', 'k3'])
    await tableSearch(w, '')
    expect(Object.keys(sel.value).sort()).toEqual(['k1', 'k2', 'k3'])
    expect(checkedCount(w)).toBe(3)
  })
})

describe('傳檔／下指令（名單式：換篩選可累加，名單明講）', () => {
  const host = (i: number, box: string) => ({ ip: box === 'windows' ? ip(i) : `10.99.2.${i}`, box, hostname: box === 'windows' ? nameOf(i) : `lx${i}`, os_label: box === 'windows' ? 'Windows' : 'Linux',
    os_ver: '1', biz: '示範', biz_level: 'L3', env: i % 2 ? '正式區' : '測試區', room: 'A' })
  const hosts = [...nums.map(i => host(i, 'windows')), host(1, 'linux'), host(2, 'linux')]
  const comps = { V2FileTransferHosts: FtHosts, V2FileTransferCmd: FtCmd, V2FileTransferFiles: FtFiles, V2FileTransferQueue: none, V2FileTransferLog: none }
  async function mnt() {
    answer = (u, o) => (u === '/api/transfer/hosts' ? { hosts, excluded: {} } : u === '/api/transfer/jobs' ? (o?.method === 'POST' ? { id: 1, status: 'queued' } : { jobs: [] })
      : u === '/api/transfer/commands' ? { log_id: 1, hosts: o.body.ips.length }
      : u === '/api/transfer/library' ? { files: [{ id: 7, __no: 1, name: 'demo.txt', size: 1, now_ok: true, why: '' }], info: null }
      : u === '/api/transfer/status' ? { folders: { windows: ['D:\\Temp'], linux: ['/tmp'] } }
      : u === '/api/transfer/host-files' ? { files: [] }
      : u === '/api/transfer/preflight' ? { file: { id: 7, name: 'demo.txt', size: 1 }, box: 'windows', folder: 'D', hosts: o.body.ips.length, checked: true, problems: [], verdict: { ok: true, why: '' },
        estimate: { total_bytes: 1, rooms: 1, waves: 1, throughput_mbps: 1, minutes: 1, needs_second_confirm: false, concurrency: 1, rate_mbps: 5 } }
      : { id: 1, done: 99, host_count: 1, results: [] })
    const w = mount(FileTransfer, { global: { stubs, components: comps } })
    await settle()
    return w
  }
  const goTab = async (w: any, t: string) => { await w.findAll('.tab').find((b: any) => b.text().includes(t)).trigger('click'); await settle() }
  const box = async (w: any, t: string) => { await w.findAll('.bx').find((b: any) => b.text().includes(t)).trigger('click'); await settle() }
  const kw = async (w: any, v: string) => { await w.find('input[aria-label="搜尋主機"]').setValue(v); await settle() }
  const pickShown = async (w: any) => { await btn(w, '勾選目前篩選的').trigger('click'); await settle() }
  const only = async (w: any, v: boolean) => { await w.find('[data-test="pick-only"]').setValue(v); await settle() }
  const outside = (w: any) => (w.find('[data-test="pick-outside"]').exists() ? w.find('[data-test="pick-outside"]').text() : '')
  const listed = (w: any) => w.findAll('[data-test="ft-target"]').map((r: any) => r.find('.mono').text()).sort()
  const tableIps = () => (w0: any) => (table(w0).props('rows') as any[]).map(r => r.ip).sort()
  const rowsOf = tableIps()
  async function run(w: any) {
    await goTab(w, '④ 指令')
    await w.find('input.cmdin').setValue('dir')
    await btn(w, '執行').trigger('click')
    await settle()
    return (post('/api/transfer/commands').at(-1)!.opts.body.ips as string[]).slice().sort()
  }
  const sorted = (a: string[]) => a.slice().sort()
  it('換篩選累加勾選：舊勾選留在名單、仍會送出；警示的 M 算得對，M=0 不顯示', async () => {
    const w = await mnt()
    await kw(w, 'alpha1'); await pickShown(w)
    expect(outside(w)).toBe('')
    await kw(w, 'alpha2'); await pickShown(w)
    expect(outside(w)).toBe('已勾 2 台，其中 1 台不在目前篩選內')
    await kw(w, 'beta9')
    expect(outside(w)).toBe('已勾 2 台，其中 2 台不在目前篩選內')
    await kw(w, '')
    expect(outside(w)).toBe('')
    await kw(w, 'alpha1')
    expect(await run(w)).toEqual(sorted([ip(1), ip(2)]))
  })
  it('「只看已勾」列出的＝實際會送出的；④ 的台數、展開名單＝送出的位址', async () => {
    const w = await mnt()
    await kw(w, 'alpha'); await pickShown(w)
    await kw(w, 'beta9'); await only(w, true)
    const seen = rowsOf(w)
    expect(seen).toEqual(sorted([ip(1), ip(2), ip(3)]))
    await goTab(w, '④ 指令')
    expect(btn(w, '執行').text()).toContain('在 3 台')
    expect(w.find('[data-test="ft-targets"]').attributes('open')).toBeUndefined()          // 預設收合
    expect(w.find('[data-test="ft-targets"] summary').text()).toBe('目標清單（3 台）')
    expect(w.find('[data-test="ft-target"]').text()).toContain('alpha1')
    expect(listed(w)).toEqual(seen)
    expect(await run(w)).toEqual(seen)
  })
  it('② 傳檔：確認窗的台數、展開名單＝預檢與送出的位址', async () => {
    const w = await mnt()
    await kw(w, 'alpha'); await pickShown(w); await kw(w, 'beta9')
    await goTab(w, '② 傳檔')
    await w.find('.fr').trigger('click')
    await w.find('button[title="送到右邊"]').trigger('click'); await settle()
    const want = sorted([ip(1), ip(2), ip(3)])
    expect(listed(w)).toEqual(want)
    expect((post('/api/transfer/preflight').at(-1)!.opts.body.ips as string[]).slice().sort()).toEqual(want)
    expect(w.find('[data-test="ft-targets"] summary').text()).toBe('目標清單（3 台）')
    await w.find('input[aria-label="輸入台數"]').setValue('3')
    await btn(w, '確認送出').trigger('click'); await settle()
    expect((post('/api/transfer/jobs').at(-1)!.opts.body.ips as string[]).slice().sort()).toEqual(want)
  })
  it('兩個箱子互不影響；「全部取消」只清本箱', async () => {
    const w = await mnt()
    await pickShown(w)
    await box(w, 'Linux'); await pickShown(w)
    const cb = () => table(w).findAll('td.cb input')[0]              // 在表格上逐台勾／取消，也不能動到另一箱
    await cb().setValue(false); await settle(); await cb().setValue(true); await settle()
    await kw(w, 'lx1')
    expect(await run(w)).toEqual(['10.99.2.1', '10.99.2.2'])
    await goTab(w, '① 主機')
    await w.find('[data-test="pick-clear"]').trigger('click'); await settle()
    await only(w, true)
    expect(rowsOf(w)).toEqual([])
    await only(w, false); await pickShown(w)
    await kw(w, 'lx1')                                                // 篩選開著只看得到一台時按「全部取消」
    await w.find('[data-test="pick-clear"]').trigger('click'); await settle()
    await kw(w, ''); await only(w, true)
    expect(rowsOf(w)).toEqual([])
    await box(w, 'Windows')
    expect((await run(w)).length).toBe(N)
  })
})

describe('納管漏斗', () => {
  const rows = nums.map(i => ({ ip: ip(i), hostname: nameOf(i), asset_serial: `S${i}`, os_type: 'Linux', collect_ok: null, onboard_block: null, onboard_exempt: false,
    stage: 'todo', stage_label: '待納管', stage_index: 1, tone: 'warn', next_action: '', action: '', last_check: null, error: null }))
  let level = 'L3'
  const Modal = defineComponent({ props: ['ips'], setup(p) { return () => h('div', { class: 'bom' }, JSON.stringify(p.ips)) } })
  async function mnt() {
    level = 'L3'
    answer = (u, o) => (u === '/api/pipeline' ? { items: rows, stages: [], todo_stages: ['todo'], reconcile: { ok: true }, key_numbers: { items: [] } }
      : u === '/api/v2/onboard/host-info' ? Object.fromEntries(o.body.ips.map((x: string) => [x, { biz: '示範系統', biz_level: level }])) : {})
    const Wrap = defineComponent({ setup() { return () => h(Suspense, null, { default: () => h(Funnel) }) } })
    const w = mount(Wrap, { global: { stubs: { ...stubs, BatchOnboardModal: Modal, RowActions: none }, components: {} } })
    await settle()
    return w
  }
  const openBatch = async (w: any) => { await btn(w, '依序納管這些').trigger('click'); await settle() }
  it('沒有表格自帶搜尋框；頁面搜尋後只送看得到的勾選', async () => {
    const w = await mnt()
    expect(table(w).find('input[type=search]').exists()).toBe(false)
    await pickAllHead(w)
    route.query = { fq: 'alpha' }; await settle()
    await openBatch(w)
    expect(JSON.parse(w.find('.bom').text())).toEqual([ip(1), ip(2), ip(3)])
    expect(asked).toEqual([])
  })
  it('含 L1：要確認，取消就不開視窗', async () => {
    const w = await mnt(); level = 'L1'; confirmAns = false
    await pickAllHead(w)
    await openBatch(w)
    expect(asked[0]).toContain(`含 L1 主機 ${N} 台`)
    expect(asked[0]).toContain('確定要繼續納管？')
    expect(w.find('.bom').exists()).toBe(false)
    confirmAns = true
    await openBatch(w)
    expect(w.find('.bom').exists()).toBe(true)
  })
  it('查等級的時候勾選變了：不開視窗', async () => {
    const w = await mnt()
    await pickAllHead(w)
    const base = answer
    let done: (v: any) => void = () => {}
    answer = (u, o) => (u === '/api/v2/onboard/host-info' ? new Promise((r) => { done = r }) : base(u, o))
    await openBatch(w)
    route.query = { fq: 'alpha' }; await settle()
    done({}); await settle()
    expect(w.find('.bom').exists()).toBe(false)
  })
  it('等級讀不到：一樣要確認', async () => {
    const w = await mnt(); confirmAns = false
    const base = answer
    answer = (u, o) => { if (u === '/api/v2/onboard/host-info') throw new Error('x'); return base(u, o) }
    await pickAllHead(w)
    await openBatch(w)
    expect(asked[0]).toContain('等級讀不到')
    expect(w.find('.bom').exists()).toBe(false)
  })
})

describe('6.1 已納管', () => {
  const rows = nums.map(i => ({ key: `k${i}`, name: nameOf(i), ip: ip(i), serial: `S${i}`, type: 'Linux' }))
  async function mnt() {
    answer = (u, o) => (u === '/api/manage-state' ? { items: [] } : u === '/api/onboard/post-collect-queue' ? { running: false, total: 0, pending: 0 }
      : u === '/api/onboard/windows/state' ? { items: {} } : u === '/api/asset-tags/by-serial' ? { by_serial: {} } : u === '/api/onboard/audit/latest-by-ip' ? {}
      : u === '/api/v2/onboard/host-info' ? {} : u === '/api/onboard/post-collect-batch' ? { added: o.body.asset_serials.length, total: 1, already: 0 } : {})
    const w = mount(AdoptManaged, { props: { rows }, global: { stubs: { ...stubs, V2AdoptMove: none, TagBatchModal: none } } })
    await settle()
    return w
  }
  it('表格搜尋後重新納管只送看得到的勾選', async () => {
    const w = await mnt()
    await pickAllHead(w)
    await tableSearch(w, 'alpha')
    await w.find('[data-test="managed-batch-reonboard"]').trigger('click'); await settle()
    const sent = w.emitted('batch-onboard')!.at(-1)![0] as any
    expect(JSON.stringify(sent)).toContain(ip(3))
    expect(JSON.stringify(sent)).not.toContain(ip(4))
  })
})

describe('掃到未登記', () => {
  const hosts = nums.map(i => ({ ip: ip(i), hostname: nameOf(i), segment: '10.99.1.0/24', mac: null, is_vm: 0, os_guess: 'Linux' }))
  it('表格搜尋後批次納管只送看得到的勾選，清掉搜尋不復活', async () => {
    answer = u => (u === '/api/scan/unregistered' ? hosts : u === '/api/collect/dispatch/latest' ? { results: [] } : {})
    const Modal = defineComponent({ props: ['ips'], setup(p) { return () => h('div', { class: 'bom' }, JSON.stringify(p.ips)) } })
    const w = mount(HostUnregistered, { global: { stubs: { ...stubs, BatchOnboardModal: Modal, OnboardModal: none, PasteOnboardModal: none, V2AdoptRegister: none } } })
    await settle()
    await pickAllHead(w)
    await tableSearch(w, ip(3))        // 這張表的欄位不含主機名，用 IP 搜
    await tableSearch(w, '')
    await w.find('[data-test="unreg-batch-onboard"]').trigger('click'); await settle()
    expect(JSON.parse(w.find('.bom').text()).sort()).toEqual([ip(3)])
  })
})

describe.each([
  ['Flash', Flash, '/api/flash/systems'],
  ['Hmc', Hmc, '/api/hmc/consoles'],
  ['San', San, '/api/san/switches'],
  ['Vios', Vios, '/api/vios/hosts'],
] as const)('6.2 %s', (_name, Comp, listUrl) => {
  const items = nums.map(i => ({ ip: ip(i), hostname: nameOf(i), name: nameOf(i), asset_serial: `S${i}`, environment: '測試區', collected: false, reach_status: i === 1 ? 'ok' : undefined }))
  async function mnt() {
    answer = u => (u === listUrl ? { items, total: N, collected: 0, connect_timeout_s: 10, port: 22 } : u === '/api/credentials' ? [] : { ok: true, items: [] })
    const w = mount(Comp as any, { global: { stubs: { ...stubs, CollectLog: defineComponent({ setup(_p, { expose }) { expose({ reload: () => {} }); return () => h('i') } }), OfflineMarkModal: none, AliveCheck: none, CollectAccount: none, DeviceScopeBar: none, DeviceScopeBatch: none } } })
    await settle()
    return w
  }
  const reach = async (w: any) => {
    await w.find('[data-test="reach-test"]').trigger('click'); await settle()
    return (post('/api/device-reach/test').at(-1)!.opts.body.ips as string[]).slice().sort()
  }
  const three = [ip(1), ip(2), ip(3)].sort()
  it('勾全部後表格搜尋：測連線只送看得到的勾選', async () => {
    const w = await mnt()
    await pickAllHead(w)
    await tableSearch(w, 'alpha')
    expect(await reach(w)).toEqual(three)
  })
  if (_name === 'San') {
    it('勾全部後表格搜尋：收集選取只送看得到的勾選', async () => {
      const w = await mnt()
      await pickAllHead(w)
      await tableSearch(w, 'alpha')
      expect(btn(w, '收集選取').text()).toContain('（3）')
      await btn(w, '收集選取').trigger('click'); await settle()
      await w.find('input[type=password]').setValue('x')
      await w.find('input[autocomplete=off]').setValue('u')
      await btn(w, '開始收集').trigger('click'); await settle()
      expect(post('/api/san/collect').map(c => c.opts.body.ip).sort()).toEqual(three)
    })
  }
  it('沒勾時：測連線只送表格搜尋後看得到的列', async () => {
    const w = await mnt()
    await tableSearch(w, 'alpha')
    expect(await reach(w)).toEqual(three)
  })
  it('網址篩選 rc= 之後：勾選跟著剪掉', async () => {
    const w = await mnt()
    await pickAllHead(w)
    route.query = { rc: 'ok' }; await settle()
    route.query = {}; await settle()
    expect(await reach(w)).toEqual([ip(1)])
  })
})

describe('1.3 目錄清理主機掃描', () => {
  const hosts = nums.map(i => ({ serial: `S${i}`, hostname: nameOf(i), ip: ip(i), platform: 'linux' }))
  it('表格搜尋後開始掃描只送看得到的勾選', async () => {
    route.query = { tab: 'hk' }
    const risk = { uptime_enabled: true, settings: { uptime_days: 400 }, data_stale_days: 8, uptime: { count: 0, rows: [], collected: 0, with_uptime: 0, unreadable_count: 0, unreadable: [] },
      hardware: { rows: [], coverage: [] }, spof: { count: 0, rows: [], undetermined: [], undetermined_count: 0, decidable_count: 0, systems_with_prod: 0 }, contract: { has_data: false, total: 0, counts: {}, rows: [] } }
    answer = u => (u === '/api/risk' ? risk : u === '/api/housekeeping/overview' ? { hosts, can_edit: true, running: false, window: { blocked: false } } : { items: {} })
    const Page = defineComponent({ setup(_p, { slots }) { return () => h('main', [slots.default?.(), slots.tab?.()]) } })
    const Wrap = defineComponent({ setup() { return () => h(Suspense, null, { default: () => h(Risk) }) } })
    const w = mount(Wrap, { global: { stubs: { ...stubs, V2Page: Page, V2Coverage: none } } })
    await settle()
    await pickAllHead(w)
    await tableSearch(w, 'alpha')
    expect(btn(w, '開始掃描').text()).toContain('已選 3 台')
    await btn(w, '開始掃描').trigger('click'); await settle()
    expect((post('/api/housekeeping/scan')[0].opts.body.serials as string[]).slice().sort()).toEqual(['S1', 'S2', 'S3'])
    expect(asked[0]).toContain('對 3 台')
  })
})

const AliveStub = defineComponent({ props: ['serials'], setup(p: any) { return () => h('div', { 'data-test': 'alive-stub', 'data-serials': (p.serials ?? []).join(',') }) } })
const allSlots = defineComponent({ setup(_p, { slots }) { return () => h('div', Object.values(slots).map(f => f?.())) } })
const Bom = defineComponent({ props: ['ips'], emits: ['done', 'close'], setup(p, { emit }) { return () => h('div', { class: 'bom', onClick: () => emit('done') }, JSON.stringify(p.ips)) } })
const sentBy = (w: any) => (w.find('.bom').exists() ? (JSON.parse(w.find('.bom').text()) as string[]).slice().sort() : [])

describe('2.1 主機清單：批次納管只送本頁看得到的勾選', () => {
  const row = (i: number) => ({ uid: `u${i}`, no: i, key: `k${i}`, name: nameOf(i), ip: ip(i), serial: `S${i}`, type: 'Linux', system: '示範', where: 'A', room: null, rack: null, status_label: '運作中', onboarded: false, has_cia: true, records: 1 })
  let shown: number[] = []
  let level = 'L3'
  async function mnt() {
    shown = [1, 2, 3]; level = 'L3'
    answer = (u, o) => (u === '/api/v2/hosts' ? { tabs: [{ key: 'all', label: '全部', count: 4 }], tab: 'all', rows: shown.map(row), total: 4, page: 1, size: 3, per_record: false,
      bridge_tab: false, not_in_bridge_tabs: [], bridge_rows: 0, bridge_machines: 0 }
      : u === '/api/v2/onboard/host-info' ? Object.fromEntries(o.body.ips.map((x: string) => [x, { biz: '示範系統', biz_level: level }])) : {})
    const Wrap = defineComponent({ setup() { return () => h(Suspense, null, { default: () => h(Hosts) }) } })
    vi.stubGlobal('useAuth', () => ({ isAdmin: ref(true), canWrite: ref(true), isViewer: ref(false) }))
    const w = mount(Wrap, { global: { stubs: { ...stubs, V2Page: allSlots, BatchOnboardModal: Bom, V2HostAlive: AliveStub, OfflineMarkModal: none, V2OcpTag: none } } })
    await settle()
    return w
  }
  const batch = async (w: any) => { await btn(w, '批次納管').trigger('click'); await settle() }
  const page = async (p: string, rows: number[]) => { shown = rows; route.query = { page: p }; await settle() }
  it('換頁後，別頁的勾選不送（送 0 台、按不下去）', async () => {
    const w = await mnt()
    await pickAllHead(w)
    await page('2', [4])
    expect(btn(w, '批次納管').attributes('disabled')).toBeDefined()
    await batch(w)
    expect(sentBy(w)).toEqual([])
    await pickAllHead(w)
    await batch(w)
    expect(sentBy(w)).toEqual([ip(4)])
  })
  it('同一組條件重讀後不在的列：剪掉，之後再出現也不復活', async () => {
    const w = await mnt()
    await pickAllHead(w)
    await batch(w)
    expect(sentBy(w)).toEqual([ip(1), ip(2), ip(3)])
    shown = [1, 2]
    await w.find('.bom').trigger('click'); await settle()            // 做完 → 清單重讀
    await batch(w)
    expect(sentBy(w)).toEqual([ip(1), ip(2)])
    shown = [1, 2, 3]
    await w.find('.bom').trigger('click'); await settle()
    expect(w.text()).toContain('已選 2 台')
    await batch(w)
    expect(sentBy(w)).toEqual([ip(1), ip(2)])
  })
  it('查等級的時候勾選變了：不開視窗', async () => {
    const w = await mnt()
    await pickAllHead(w)
    const base = answer
    let done: (v: any) => void = () => {}
    answer = (u, o) => (u === '/api/v2/onboard/host-info' ? new Promise((r) => { done = r }) : base(u, o))
    await batch(w)
    await table(w).findAll('td.cb input')[0]!.setValue(false); await settle()
    done({}); await settle()
    expect(w.find('.bom').exists()).toBe(false)
  })
  it('批次偵測存活：只帶目前清單上已勾的；重讀後不在的不帶', async () => {
    const w = await mnt()
    await pickAllHead(w)
    await batch(w)
    shown = [1, 2]
    await w.find('.bom').trigger('click'); await settle()
    await btn(w, '批次偵測存活').trigger('click'); await settle()
    expect(w.find('[data-test="alive-stub"]').attributes('data-serials')).toBe('S1,S2')
  })
  it('含 L1：要確認，取消就不開視窗', async () => {
    const w = await mnt(); level = 'L1'; confirmAns = false
    await pickAllHead(w)
    await batch(w)
    expect(asked[0]).toContain('含 L1 主機 3 台')
    expect(sentBy(w)).toEqual([])
    confirmAns = true
    await batch(w)
    expect(sentBy(w).length).toBe(3)
  })
})

describe('批次自動納管「未登記」的勾選', () => {
  const unk = (n: number) => Array.from({ length: n }, (_, i) => ({ ip: `10.99.${3 + Math.floor(i / 200)}.${(i % 200) + 1}`, reason: i < 3 ? 'alpha' : 'beta', environment: '' }))
  async function mnt(n: number) {
    const list = unk(n)
    answer = u => (u === '/api/onboard/batch-auto/preview' ? { run: [], windows: [], blocked_production: [], unknown: list, other: [], excluded: [] }
      : u === '/api/onboard/batch-auto/status' ? { running: false, run: null } : {})
    const w = mount(BatchAuto, { global: { stubs: { ...stubs, V2OcpTag: none } } })
    await settle()
    await w.find('textarea').setValue('10.99.3.0/24')
    await w.findAll('input[type=password]')[0]!.setValue('x')
    await btn(w, '先預覽範圍').trigger('click'); await settle()
    return { w, list }
  }
  const check = async (w: any, addr: string) => { await w.find(`input[aria-label="確認 ${addr} 是測試機"]`).setValue(true); await settle() }
  const start = async (w: any) => {
    await btn(w, '開始自動納管').trigger('click'); await settle()
    return post('/api/onboard/batch-auto').at(-1)!.opts.body.include_ips as string[]
  }
  it('表格搜尋後看不到的勾選不送，清掉搜尋不復活', async () => {
    const { w, list } = await mnt(25)
    await check(w, list[0]!.ip); await check(w, list[10]!.ip)
    await tableSearch(w, 'alpha')
    await tableSearch(w, '')
    expect(await start(w)).toEqual([list[0]!.ip])
  })
  it('只勾看不到的：送 0 台', async () => {
    const { w, list } = await mnt(25)
    await check(w, list[10]!.ip)
    await tableSearch(w, 'alpha')
    expect(await start(w)).toEqual([])
  })
  it('勾了但不在這一頁的，畫面明講幾台', async () => {
    const { w, list } = await mnt(150)
    await check(w, list[0]!.ip)
    expect(w.find('[data-test="ba-offpage"]').exists()).toBe(false)
    await btn(w, '下一頁').trigger('click'); await settle()
    expect(w.find('[data-test="ba-offpage"]').text()).toContain('1 台不在這一頁')
  })
})

describe('網段勾選：看不到的不加入範圍／不建立', () => {
  const seg = (net: number, i: number) => ({ cidr: `10.99.${net}${i}.0/24`, label: `10.99.${net}${i}.0/24 ${i < 3 ? 'alpha' : 'beta'}`, scan_excluded: false, scan_note: '' })
  const list = (net: number) => Array.from({ length: 25 }, (_, i) => seg(net, i))
  async function collect() {
    answer = u => (u === '/api/segments/tree' ? { tree: [{ location: 'A', environments: [{ environment: '測試', segments: list(1) }, { environment: '正式', segments: list(2) }] }] }
      : u === '/api/collect/dispatch/coverage' ? { segments: [], summary: { segments: 0, never: 0, partial: 0, full: 0 } }
      : u === '/api/collect/dispatch/progress' ? { run: null } : u === '/api/onboard/audit' ? [] : {})
    const w = mount(AdoptCollect, { global: { stubs: { ...stubs, CollectLog: none } } })
    await settle()
    return w
  }
  const addBtn = (w: any) => btn(w, '加入範圍')
  it('換環境後：看不到的 0 段、按不下去', async () => {
    const w = await collect()
    await pickAllHead(w)
    expect(addBtn(w).text()).toContain('25 段')
    await btn(w, '正式').trigger('click'); await settle()
    expect(addBtn(w).text()).toContain('0 段')
    expect(addBtn(w).attributes('disabled')).toBeDefined()
  })
  it('表格搜尋後只算看得到的', async () => {
    const w = await collect()
    await pickAllHead(w)
    await tableSearch(w, 'alpha')
    await tableSearch(w, '')
    expect(addBtn(w).text()).toContain('3 段')
  })
  it('連線設定：搜尋後只建立看得到的網段', async () => {
    const segments = list(1).map((s, i) => ({ cidr: s.cidr, hosts: 1, already: false, mixed: false, main_location: i < 3 ? 'alpha' : 'beta', locations: {}, suggest_name: `n${i}` }))
    answer = u => (u === '/api/connections/suggest-segments' ? { segments, bad_ip_count: 0, existing_count: 0 } : u === '/api/connections/batch-segments' ? { created: [], skipped: [] } : u === '/api/connections' ? [] : {})
    const w = mount(Connections, { global: { stubs } })
    await settle()
    await w.find('[data-test="toggle-seg"]').trigger('click'); await settle()
    await btn(w, '從資產推導掃描網段').trigger('click'); await settle()
    const t = w.findAllComponents(Table).find((x: any) => x.props('prefix') === 'G')!
    await t.find('input[type=search]').setValue('alpha'); await settle()
    await btn(w, '建立選取的').trigger('click'); await settle()
    expect((post('/api/connections/batch-segments').at(-1)!.opts.body.cidrs as string[]).length).toBe(3)
  })
})

describe('單台納管的 L1 確認', () => {
  const Om = defineComponent({ props: ['ip'], setup(p) { return () => h('div', { class: 'om' }, String(p.ip)) } })
  async function mnt(level: string) {
    answer = (u, o) => (u === '/api/v2/onboard/host-info' ? Object.fromEntries(o.body.ips.map((x: string) => [x, { biz: '示範系統', biz_level: level }])) : {})
    const w = mount(RowActions, { props: { row: { ip: ip(1), hostname: 'alpha1' } }, global: { stubs: { ...stubs, AliveCheck: none, OnboardModal: Om } } })
    await settle()
    await btn(w, '納管').trigger('click'); await settle()
    return w
  }
  it('L1 取消就不開視窗；確認才開', async () => {
    confirmAns = false
    const w = await mnt('L1')
    expect(asked[0]).toContain('含 L1 主機 1 台')
    expect(w.find('.om').exists()).toBe(false)
    confirmAns = true
    await btn(w, '納管').trigger('click'); await settle()
    expect(w.find('.om').text()).toBe(ip(1))
  })
  it('L3 不問', async () => {
    const w = await mnt('L3')
    expect(asked).toEqual([])
    expect(w.find('.om').exists()).toBe(true)
  })
})
