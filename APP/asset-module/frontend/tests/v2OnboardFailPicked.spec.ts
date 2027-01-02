// 6.1 納管失敗與掃描缺口的勾選：重新納管（在主機上建帳號）與標註（寫資料）實際送出的，只能是目前清單上、而且已勾的列。
// 掛整頁＋真的 V2Table，納管視窗用替身接住位址清單；假資料（10.99.x）、無網路。
import { enableAutoUnmount, flushPromises, mount } from '@vue/test-utils'
import { computed, defineAsyncComponent, defineComponent, h, onBeforeUnmount, onMounted, reactive, ref, Suspense, watch } from 'vue'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import * as ipf from '../utils/ipFilter'
import SortTh from '../components/SortTh.vue'
import { useSort, sortRows } from '../composables/useSort'
import Table from '../components/v2/Table.vue'

enableAutoUnmount(afterEach)
const row = (n: number, platform: string, reason: string, level = 'L3') => ({ ip: `10.99.1.${n}`, hostname: `f${n}`, platform, reason, level,
  os_class: platform === 'windows' ? 'Windows' : 'Linux', physical_location: 'R1', message: '', next_step: '', fail_count: 1, last_tried_at: '2026-01-01 00:00' })
const ALL = [row(1, 'linux', '帳密不對', 'L1'), row(2, 'linux', '連不上'), row(3, 'windows', '帳密不對'), row(4, 'windows', '連不上'), row(12, 'linux', '帳密不對')]
const GAPS = [1, 2, 3].map(n => ({ cidr: `10.99.${n}.0/24`, is_gap: true, location: n === 2 ? 'R2' : 'R1', environment: '正式', kind: '從沒掃過', advice: '', addresses: 254, registered_machines: n, level3_machines: n === 2 ? 0 : 1 }))
let items = ALL
let bizFails = false
let levels: Record<string, string> = {}
let confirms: string[] = []
let answer = true
let puts: string[] = []
const route = reactive({ query: {} as Record<string, any>, hash: '', path: '/v2/onboard' })
let pending: any[] = []
/** 給「讀取中／分批」那幾個測試接手 host-info：回傳自己控制什麼時候回來的 promise */
let hostInfoHook: ((ips: string[]) => Promise<any>) | null = null
const clean = (o: any) => Object.fromEntries(Object.entries(o ?? {}).filter(([, v]) => v !== undefined))

const Batch = defineComponent({ props: ['ips'], emits: ['done', 'close'], setup(p, { emit }) {
  return () => h('div', { 'data-test': 'modal-batch', 'data-ips': (p.ips ?? []).join(',') }, [h('button', { 'data-test': 'batch-done', onClick: () => { emit('done'); emit('close') } }, 'done'),
    // 真的視窗在「自動貼失敗標籤」途中被按關閉：只有 close，done 之後送不出來
    h('button', { 'data-test': 'batch-close', onClick: () => emit('close') }, 'close')]) } })
const Win = defineComponent({ props: ['rows'], emits: ['done', 'close'], setup(p, { emit }) {
  return () => h('div', { 'data-test': 'modal-win', 'data-ips': (p.rows ?? []).map((r: any) => r.ip).join(','), onClick: () => emit('close') }, [h('button', { 'data-test': 'win-done', onClick: () => emit('done') }, 'done')]) } })

beforeEach(() => {
  route.query = { tab: 'failed' }; route.hash = ''; route.path = '/v2/onboard'
  pending = []; hostInfoHook = null
  items = ALL; bizFails = false; levels = {}; confirms = []; answer = true; puts = []
  for (const [k, v] of Object.entries({ ...ipf, ref, reactive, computed, onMounted, onBeforeUnmount, watch, defineAsyncComponent, useSort, sortRows })) vi.stubGlobal(k, v)
  window.confirm = (m?: string) => { confirms.push(String(m)); return answer }
  vi.stubGlobal('definePageMeta', () => {})
  vi.stubGlobal('useToast', () => ({ showToast: () => {} }))
  vi.stubGlobal('useAuth', () => ({ isAdmin: ref(true), isViewer: ref(false) }))
  vi.stubGlobal('useRoute', () => route)
  vi.stubGlobal('useRouter', () => ({ replace: (x: any) => { if (x.query) route.query = clean(x.query) } }))
  vi.stubGlobal('navigateTo', async (x: any) => { route.query = clean(x.query) })
  vi.stubGlobal('useRuntimeConfig', () => ({ public: { apiBase: '' } }))
  vi.stubGlobal('useV2ExportName', () => () => '納管失敗')
  vi.stubGlobal('useTableExport', () => ({ exportTable: () => {}, busy: ref(false) }))
  vi.stubGlobal('useGuardedFetch', () => ({ guardedFetch: async (url: string, opts: any) => { if (url === '/api/reports/scan-gaps/note') puts.push(opts.body.cidr); return {} } }))
  vi.stubGlobal('useApi', () => ({
    apiFetch: async (url: string, opts: any) => {
      if (url === '/api/onboard/failures') return { summary: { total: items.length, by_reason: { 帳密不對: 1, 連不上: 1 } }, items: JSON.parse(JSON.stringify(items)) }
      if (url === '/api/v2/onboard/host-info') {
        if (hostInfoHook) return hostInfoHook(opts.body.ips)
        if (bizFails) throw new Error('鎖庫')
        return Object.fromEntries(opts.body.ips.map((ip: string) => [ip, { biz: '示範系統', biz_level: levels[ip] ?? ALL.find(r => r.ip === ip)?.level }]))
      }
      if (url === '/api/reports/scan-gaps') return { rows: GAPS, summary: { gap_segments: 3, firewall_first: 0, gap_registered_machines: 6, level3_gap_segments: 2 }, latest_scan: '' }
      if (url === '/api/v2/onboard/pending') return { results: JSON.parse(JSON.stringify(pending)), actionable_tabs: ['ssh', 'winrm'], pending_tabs: ['ssh', 'winrm'], tab_label: {} }
      return {}
    },
  }))
})

const Pass = defineComponent({ setup(_, { slots }) { return () => h('div', slots.default?.()) } })
const Page = defineComponent({ props: ['modelValue', 'tabs', 'width'], setup(_, { slots }) { return () => h('div', [slots.title?.(), slots.conclusion?.(), slots.tab?.()]) } })
const Link = defineComponent({ props: ['to'], setup(p, { slots, attrs }) { return () => h('a', { ...attrs, href: typeof p.to === 'string' ? p.to : JSON.stringify(p.to) }, slots.default?.()) } })

async function settle() { await flushPromises(); await flushPromises() }
const Move = defineComponent({ props: ['rows'], emits: ['done', 'close'], setup(p, { emit }) {
  return () => h('button', { 'data-test': 'move-done', 'data-ips': (p.rows ?? []).map((r: any) => r.ip).join(','), onClick: () => emit('done') }, 'done') } })
/** 在那一台按「改分類」並完成 */
async function moveDone(w: any, x: string) {
  const at = w.findComponent(Table).props('rows').findIndex((r: any) => r.ip === x)
  await w.findAll('[data-test="fail-move"]')[at].trigger('click')
  expect(w.find('[data-test="move-done"]').attributes('data-ips')).toBe(x)
  await w.find('[data-test="move-done"]').trigger('click'); await settle()
}
async function open(components: Record<string, any> = {}) {
  const Onboard = (await import('../pages/v2/onboard.vue')).default
  const w = mount(defineComponent({ setup: () => () => h(Suspense, null, { default: () => h(Onboard) }) }),
    { global: { components: { V2Table: Table, SortTh, V2Page: Page, NuxtLink: Link, BatchOnboardModal: Batch, WinOnboardModal: Win, V2AdoptMove: Move, ...components }, stubs: { ClientOnly: Pass, InfoNote: true, V2BizLinks: true, V2OcpTag: true } } })
  await settle()
  return w
}
const head = (w: any) => w.find('thead input[type="checkbox"]')
const search = (w: any, label = '搜尋失敗清單') => w.find(`input[aria-label="${label}"]`)
const tool = (w: any) => w.find('[data-test="fail-picked"]')
const go = async (query: Record<string, any>) => { route.query = query; await settle() }
const tickAll = async (w: any) => { await head(w).setValue(true); await settle() }
/** 按下兩顆重新納管鈕（停用的不按），回傳實際交給視窗的位址 */
async function sent(w: any) {
  const out: Record<string, string[]> = { ssh: [], win: [] }
  for (const [key, b, m] of [['ssh', 'fail-retry-ssh', 'modal-batch'], ['win', 'fail-retry-win', 'modal-win']]) {
    const x = w.find(`[data-test="${b}"]`)
    if (x.attributes('disabled') !== undefined) continue
    await x.trigger('click')
    const modal = w.find(`[data-test="${m}"]`)
    if (modal.exists()) out[key] = modal.attributes('data-ips').split(',')
  }
  return out
}
const ip = (...n: number[]) => n.map(x => `10.99.1.${x}`)
const EVERY = { ssh: ip(1, 2, 12), win: ip(3, 4) }

describe('6.1 納管失敗：實際送出的位址', () => {
  it('全勾全送；表格沒有自帶搜尋框；提示字與台數', async () => {
    const w = await open()
    expect(w.find('input.qbox').exists()).toBe(false)
    expect(head(w).attributes('title')).toBe('勾選＝本頁全部；取消＝清掉全部勾選（含其他頁）')
    await tickAll(w)
    expect(tool(w).text()).toBe('已勾 5 台')
    expect(await sent(w)).toEqual(EVERY)
    await w.find('[data-test="fail-picked-clear"]').trigger('click')
    expect(tool(w).exists()).toBe(false)
  })

  it('搜尋後只送清單上的；清掉搜尋不復活', async () => {
    const w = await open()
    await tickAll(w)
    await search(w).setValue('f1'); await settle()      // f1、f12
    expect(await sent(w)).toEqual({ ssh: ip(1, 12), win: [] })
    await search(w).setValue(''); await settle()
    expect(tool(w).text()).toBe('已勾 2 台')
  })

  it('換失敗原因只送清單上的；清掉原因不復活', async () => {
    const w = await open()
    await tickAll(w)
    await go({ tab: 'failed', reason: '連不上' })
    expect(await sent(w)).toEqual({ ssh: ip(2), win: ip(4) })
    await go({ tab: 'failed' })
    expect(w.find('[data-test="fail-retry-ssh"]').text()).toBe('重新納管（1）')
    expect(w.find('[data-test="fail-retry-win"]').text()).toBe('Windows 重新納管（1）')
  })

  it('清單外的位址就算進了勾選狀態也不送出（送出集合以目前清單為準）', async () => {
    const w = await open()
    await go({ tab: 'failed', reason: '連不上' })
    w.findComponent(Table).vm.$emit('update:selected', Object.fromEntries(ALL.map(r => [r.ip, true])))
    await settle()
    expect(await sent(w)).toEqual({ ssh: ip(2), win: ip(4) })
  })

  it('切主頁籤再回來：全部清掉', async () => {
    const w = await open()
    await tickAll(w)
    await go({ tab: 'pending' })
    await go({ tab: 'failed' })
    expect(tool(w).exists()).toBe(false)
    expect(await sent(w)).toEqual({ ssh: [], win: [] })
  })

  it.each([['SSH', 'fail-retry-ssh', 'batch-done'], ['Windows', 'fail-retry-win', 'win-done']])('%s 重新納管完成後：清單重載、勾選整批清掉（仍失敗的也不留）', async (_n, button, done) => {
    const w = await open()
    await tickAll(w)
    await w.find(`[data-test="${button}"]`).trigger('click')
    items = ALL.filter(r => r.hostname !== 'f2')
    await w.find(`[data-test="${done}"]`).trigger('click'); await settle()
    expect(w.findComponent(Table).props('rows').length).toBe(4)     // 清單真的重載了
    expect(tool(w).exists()).toBe(false)
    expect(await sent(w)).toEqual({ ssh: [], win: [] })
  })

  it('含 L1 要確認；按取消不送出；不含 L1 不問', async () => {
    const w = await open()
    await tickAll(w)
    answer = false
    await w.find('[data-test="fail-retry-ssh"]').trigger('click')
    expect(w.find('[data-test="modal-batch"]').exists()).toBe(false)
    expect(confirms.length).toBe(1)
    expect(confirms[0]).toContain('含 L1 主機 1 台')
    expect(confirms[0]).toContain('f1（10.99.1.1・示範系統）')
    await w.find('[data-test="fail-retry-win"]').trigger('click')     // Windows 那批沒有 L1
    expect(w.find('[data-test="modal-win"]').exists()).toBe(true)
    expect(confirms.length).toBe(1)
  })

  it('Windows 那批含 L1 也要確認；按取消不送出', async () => {
    levels = { '10.99.1.3': 'L1' }
    const w = await open()
    await tickAll(w)
    answer = false
    await w.find('[data-test="fail-retry-win"]').trigger('click')
    expect(w.find('[data-test="modal-win"]').exists()).toBe(false)
    expect(confirms[0]).toContain('f3（10.99.1.3・示範系統）')
  })

  it('系統等級讀不到：兩顆不給按，重新查詢成功才能按', async () => {
    bizFails = true
    const w = await open()
    await tickAll(w)
    expect(await sent(w)).toEqual({ ssh: [], win: [] })
    expect(w.find('[data-test="fail-biz-err"]').text()).toContain('系統等級讀取失敗')
    bizFails = false
    await w.find('[data-test="fail-biz-retry"]').trigger('click'); await settle()
    expect(await sent(w)).toEqual(EVERY)
  })
})

describe('6.1 掃描缺口：標註實際寫入的網段', () => {
  const save = async (w: any) => {
    puts = []
    const form = w.find('form.gapnote')
    if (form.exists()) await form.trigger('submit')
    await settle()
    return puts
  }
  const cidr = (...n: number[]) => n.map(x => `10.99.${x}.0/24`)

  it('搜尋後只寫清單上的；清掉搜尋不復活', async () => {
    route.query = { tab: 'gaps' }
    const w = await open()
    expect(w.find('input.qbox').exists()).toBe(false)
    await tickAll(w)
    await search(w, '搜尋掃描缺口').setValue('R2'); await settle()
    await search(w, '搜尋掃描缺口').setValue(''); await settle()
    expect(await save(w)).toEqual(cidr(2))
  })

  it('切「只看 Level 3」只寫清單上的', async () => {
    route.query = { tab: 'gaps' }
    const w = await open()
    await tickAll(w)
    await go({ tab: 'gaps', l3: '1' })
    await go({ tab: 'gaps' })
    expect(await save(w)).toEqual(cidr(1, 3))
  })

  it('清單外的網段就算進了勾選狀態也不寫', async () => {
    route.query = { tab: 'gaps' }
    const w = await open()
    await search(w, '搜尋掃描缺口').setValue('R1'); await settle()
    w.findComponent(Table).vm.$emit('update:selected', Object.fromEntries(GAPS.map(r => [r.cidr, true])))
    await settle()
    expect(await save(w)).toEqual(cidr(1, 3))
  })

  it('切主頁籤再回來：全部清掉', async () => {
    route.query = { tab: 'gaps' }
    const w = await open()
    await tickAll(w)
    await go({ tab: 'failed' })
    await go({ tab: 'gaps' })
    expect(await save(w)).toEqual([])
  })
})

describe('6.1 納管失敗：搜尋多個字', () => {
  const at = (n: number, room: string, reason: string) => ({ ...row(n, 'linux', reason), physical_location: room })
  const found = async (w: any, text: string) => {
    await search(w).setValue(text); await settle()
    return w.findComponent(Table).props('rows').map((r: any) => r.ip)
  }
  const four = () => { items = [at(1, 'R1', '帳密不對'), at(2, 'R1', '連不上'), at(3, 'R2', '帳密不對'), at(4, 'R2', '連不上')] }

  it('多個位址／網段：任一符合', async () => {
    four()
    const w = await open()
    expect(await found(w, '10.99.1.1 10.99.1.4')).toEqual(ip(1, 4))
    expect(await found(w, '10.99.1.2-3, 10.99.1.4')).toEqual(ip(2, 3, 4))
  })

  it('位址＋原因字：只命中交集', async () => {
    four()
    const w = await open()
    expect(await found(w, '10.99.1.1 10.99.1.2 帳密')).toEqual(ip(1))
  })

  it('兩個不是位址的字：只命中同時含兩字的列', async () => {
    four()
    const w = await open()
    expect(await found(w, 'R1 連不上')).toEqual(ip(2))
  })
})

describe('6.1 納管失敗：系統等級讀取中與分批', () => {
  // 一萬多列不真的畫出來：這裡只看按鈕、提示字與請求
  const Stub = defineComponent({ props: ['rows'], emits: ['update:selected'], setup: () => () => h('div') })
  const many = (n: number) => Array.from({ length: n }, (_, i) => ({ ...row(1, 'linux', '帳密不對'), ip: `10.99.${Math.floor(i / 250)}.${(i % 250) + 1}`, hostname: `m${i}` }))
  const calls: { ips: string[]; ok: (lv?: string) => void; fail: () => void }[] = []
  const hook = () => {
    calls.length = 0
    hostInfoHook = ips => new Promise((res, rej) => calls.push({ ips,
      ok: lv => res(Object.fromEntries(ips.map(x => [x, { biz: '示範系統', biz_level: lv ?? 'L3' }]))), fail: () => rej(new Error('逾時')) }))
  }
  const pickOne = async (w: any, x: string) => { w.findComponent(Stub).vm.$emit('update:selected', { [x]: true }); await settle() }
  const loading = (w: any) => w.find('[data-test="fail-biz-loading"]')
  const disabled = (w: any) => w.find('[data-test="fail-retry-ssh"]').attributes('disabled') !== undefined

  it('讀取中看得到提示字、按鈕停用；回來後提示消失', async () => {
    hook()
    const w = await open({ V2Table: Stub })
    await pickOne(w, '10.99.1.1')
    expect(loading(w).text()).toBe('系統等級讀取中…')
    expect(disabled(w)).toBe(true)
    calls[0].ok(); await settle()
    expect(loading(w).exists()).toBe(false)
    expect(disabled(w)).toBe(false)
  })

  it('12,000 個位址分 3 批；三批都回來才解除停用，第一批與最後一批的 L1 都要確認', async () => {
    items = many(12000); hook()
    const w = await open({ V2Table: Stub })
    const last = items[11999].ip
    w.findComponent(Stub).vm.$emit('update:selected', { [items[0].ip]: true, [last]: true }); await settle()
    for (const i of [0, 1]) {
      expect(calls.length).toBe(i + 1)
      calls[i].ok(i === 0 ? 'L1' : 'L3'); await settle()
      expect(disabled(w)).toBe(true)
      expect(loading(w).exists()).toBe(true)
    }
    calls[2].ok('L1'); await settle()
    expect(calls.map(c => c.ips.length)).toEqual([5000, 5000, 2000])
    expect(new Set(calls.flatMap(c => c.ips)).size).toBe(12000)
    expect(disabled(w)).toBe(false)
    expect(loading(w).exists()).toBe(false)
    answer = false
    await w.find('[data-test="fail-retry-ssh"]').trigger('click')
    expect(confirms[0]).toContain('含 L1 主機 2 台')       // 勾的兩台分別在第 1 批與第 3 批，兩批的等級都有併進去
  })

  it('讀取中清單重載：舊的那批回來仍停用，新的回來才解除，用的是新的等級', async () => {
    hook()
    const w = await open()
    await tickAll(w)
    expect(calls.length).toBe(1)
    await moveDone(w, '10.99.1.2')       // 改分類完成＝清單重載
    expect(calls.length).toBe(2)
    calls[0].ok('L1'); await settle()
    expect(disabled(w)).toBe(true)
    expect(loading(w).exists()).toBe(true)
    calls[1].ok(); await settle()
    expect(disabled(w)).toBe(false)
    await w.find('[data-test="fail-retry-ssh"]').trigger('click')
    expect(confirms).toEqual([])          // 舊的 L1 沒有蓋進來
  })

  it('其中一批失敗：走失敗處理（講出來、不給按），不再送下一批', async () => {
    items = many(12000); hook()
    const w = await open({ V2Table: Stub })
    await pickOne(w, items[0].ip)
    calls[0].ok(); await settle()
    calls[1].fail(); await settle()
    expect(calls.length).toBe(2)
    expect(w.find('[data-test="fail-biz-err"]').text()).toContain('系統等級讀取失敗')
    expect(loading(w).exists()).toBe(false)
    expect(disabled(w)).toBe(true)
  })
})

describe('6.1 帶位址與網址條件', () => {
  const win = (n: number, environment: string, room: string) => ({ ip: `10.99.1.${n}`, hostname: `w${n}`, tab: 'winrm', route: 'winrm', status: 'win_pending', environment, room, open_ports: '5985' })
  const two = () => { pending = [win(1, '正式', 'R1'), win(2, '測試', 'R2')] }

  it('不在 /v2/onboard 時，清無效條件那支不動網址', async () => {
    two(); route.query = { tab: 'pending' }
    await open()
    route.path = '/v2/hosts'; route.query = { env: '沒有這種' }; await settle()
    expect(route.query).toEqual({ env: '沒有這種' })
  })

  it('Windows 權限面板點位址：擋住那台的舊條件清掉、看得到那台；沒擋到的照留', async () => {
    two(); route.query = { tab: 'pending', route: 'winrm' }
    const Panel = defineComponent({ emits: ['pick-ip'], setup: (_, { emit }) => () => h('button', { 'data-test': 'winperm-pick', onClick: () => emit('pick-ip', '10.99.1.2') }, 'pick') })
    const w = await open({ WinPermPanel: Panel, V2Embed: Pass })
    await w.findAll('button.chip').find((b: any) => b.text().startsWith('正式'))!.trigger('click'); await settle()
    await search(w, 'IP／網段／名稱').setValue('w1'); await settle()
    await w.find('select[aria-label="開放埠"]').setValue('5985'); await settle()
    await w.find('[data-test="winperm-pick"]').trigger('click'); await settle()
    expect(w.findComponent(Table).props('rows').map((r: any) => r.ip)).toEqual(ip(2))
    expect((search(w, 'IP／網段／名稱').element as HTMLInputElement).value).toBe('')
    expect(route.query).toEqual({ tab: 'pending', route: 'winrm', ip: '10.99.1.2', port: '5985' })
  })
})

describe('6.1 納管失敗：系統等級查詢「有回來但缺資料」＝不給重新納管', () => {
  const full = (ips: string[]) => Object.fromEntries(ips.map(x => [x, { biz: '示範系統', biz_level: ALL.find(r => r.ip === x)?.level }]))
  const disabled = (w: any, b: string) => w.find(`[data-test="${b}"]`).attributes('disabled') !== undefined

  it.each<[string, (ips: string[]) => any, number]>([
    ['回應少一台（那台是 L1）', ips => { const r = full(ips); delete r['10.99.1.1']; return r }, 1],
    ['那一台有資料但沒有等級欄位', ips => ({ ...full(ips), '10.99.1.1': { biz: '示範系統' } }), 1],
    ['回空物件', () => ({}), 5],
    ['回 null', () => null, 5],
  ])('%s：0 台交給納管視窗、講幾台查不到；重新查詢齊了才能按', async (_n, reply, n) => {
    hostInfoHook = async ips => reply(ips)
    const w = await open()
    await tickAll(w)
    expect(disabled(w, 'fail-retry-ssh')).toBe(true)
    expect(disabled(w, 'fail-retry-win')).toBe(true)
    expect(await sent(w)).toEqual({ ssh: [], win: [] })
    expect(confirms).toEqual([])
    expect(w.find('[data-test="fail-biz-err"]').text()).toContain(`有 ${n} 台查不到系統等級`)
    expect(w.find('[data-test="fail-biz-loading"]').exists()).toBe(false)
    hostInfoHook = async ips => full(ips)
    await w.find('[data-test="fail-biz-retry"]').trigger('click'); await settle()
    expect(await sent(w)).toEqual(EVERY)
  })

  it('送出前再守一次：要送的列裡有一台沒有等級＝不跳確認框、不送', async () => {
    let got: Record<string, any> = {}
    hostInfoHook = async ips => (got = full(ips))
    const w = await open()
    await tickAll(w)
    delete got['10.99.1.2'].biz_level       // 按鈕已經能按之後資料才缺：只剩送出前那一道
    delete got['10.99.1.4'].biz_level
    expect(await sent(w)).toEqual({ ssh: [], win: [] })
    expect(confirms).toEqual([])
  })
})

describe('6.1 納管失敗：批次視窗沒回報完成就關掉', () => {
  it('關閉也要重載清單、清掉勾選（跑完在貼標籤途中按關閉，完成事件送不出來）', async () => {
    const w = await open()
    await tickAll(w)
    await w.find('[data-test="fail-retry-ssh"]').trigger('click')
    items = ALL.filter(r => r.hostname !== 'f2')     // f2 其實納管成功了
    await w.find('[data-test="batch-close"]').trigger('click'); await settle()
    expect(w.find('[data-test="modal-batch"]').exists()).toBe(false)
    expect(w.findComponent(Table).props('rows').length).toBe(4)
    expect(tool(w).exists()).toBe(false)
    expect(await sent(w)).toEqual({ ssh: [], win: [] })
  })
})

describe('6.1 納管失敗：改一台分類', () => {
  it('只拿掉那一台的勾選，其他保留；清單重載', async () => {
    const w = await open()
    await tickAll(w)
    items = ALL.filter(r => r.hostname !== 'f2')
    await moveDone(w, '10.99.1.2')
    expect(w.findComponent(Table).props('rows').length).toBe(4)
    expect(tool(w).text()).toBe('已勾 4 台')
    expect(await sent(w)).toEqual({ ssh: ip(1, 12), win: ip(3, 4) })
  })

  it('那一台改完還留在清單上（沒搬成）：也只拿掉它的勾選', async () => {
    const w = await open()
    await tickAll(w)
    await moveDone(w, '10.99.1.2')
    expect(tool(w).text()).toBe('已勾 4 台')
    expect(await sent(w)).toEqual({ ssh: ip(1, 12), win: ip(3, 4) })
  })

  it('重新載入後不在清單上的勾選拿掉，之後又出現也不復活', async () => {
    const w = await open()
    await tickAll(w)
    items = ALL.filter(r => r.hostname !== 'f3')
    await moveDone(w, '10.99.1.2')
    expect(tool(w).text()).toBe('已勾 3 台')
    items = ALL
    await moveDone(w, '10.99.1.2')
    expect(w.findComponent(Table).props('rows').length).toBe(5)
    expect(tool(w).text()).toBe('已勾 3 台')
    expect(await sent(w)).toEqual({ ssh: ip(1, 12), win: ip(4) })
  })
})
