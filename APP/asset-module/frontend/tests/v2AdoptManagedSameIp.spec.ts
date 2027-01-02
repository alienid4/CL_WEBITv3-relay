// U229②：同一個位址有兩筆資產時，序號對不到不可以拿另一台的分類；分類是實測來的要標出來。假資料。
import { enableAutoUnmount, flushPromises, mount } from '@vue/test-utils'
import { computed, defineComponent, h, onBeforeUnmount, onMounted, reactive, ref, watch } from 'vue'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { joinExportRows, managedAmbiguous, managedInfoOf, uniqueByIp } from '../utils/adoptCollect'

enableAutoUnmount(afterEach)
const LINUX_B = { asset_serial: 'S2', ip: '10.99.0.9', hostname: 'linuxb', os_type: 'Linux', os_override: null, os_measured: false }
let ms: any[] = []
let query: Record<string, string> = {}
const Table = defineComponent({ props: ['rows', 'cols', 'selected', 'selectable', 'prefix', 'rowKey', 'empty', 'max', 'exportCols', 'exportAll'], setup(p, { slots }) {
  return () => h('div', {}, (p.rows ?? []).map((r: any) => h('div', { class: 'row' }, [h('span', { class: 'os' }, r.os_text), h('span', { class: 'state' }, r.state_text), h('span', { class: 'op' }, slots['cell-op']?.({ row: r }))])))
} })

beforeEach(() => {
  for (const [k, v] of Object.entries({ ref, reactive, computed, onMounted, onBeforeUnmount, watch })) vi.stubGlobal(k, v)
  vi.stubGlobal('useToast', () => ({ showToast: () => {} }))
  vi.stubGlobal('useAuth', () => ({ isAdmin: ref(true), canWrite: ref(true) }))
  query = reactive({ tab: 'onboarded' })
  vi.stubGlobal('useRoute', () => ({ query }))
  vi.stubGlobal('useRuntimeConfig', () => ({ public: { apiBase: '' } }))
  vi.stubGlobal('useRouter', () => ({ replace: () => {} }))
  vi.stubGlobal('useApi', () => ({ apiFetch: async (url: string, opts: any = {}) => {
    if (url === '/api/manage-state') return { items: opts.params.state === '已納管' ? ms : [] }
    if (url === '/api/onboard/post-collect-queue') return { running: false }
    if (url === '/api/onboard/windows/state') return { items: {} }
    if (url === '/api/asset-tags/by-serial') return { by_serial: {} }
    return {}
  } }))
})
afterEach(() => vi.unstubAllGlobals())

async function mountIt(rows: any[]) {
  const C = (await import('../components/v2/AdoptManaged.vue')).default
  const w = mount(C, { props: { rows }, global: { stubs: { InfoNote: true, V2Table: Table, NuxtLink: true, V2AdoptMove: true, TagBatchModal: true } } })
  await flushPromises()
  return w
}
async function table(rows: any[]) {
  const w = await mountIt(rows)
  return { os: w.findAll('.os').map(x => x.text()), state: w.findAll('.state').map(x => x.text()) }
}
const winA = { key: 'kA', name: 'wina', ip: '10.99.0.9', serial: 'S1', type: 'Windows Server 2022', stale: false }
const linB = { key: 'kB', name: 'linuxb', ip: '10.99.0.9', serial: 'S2', type: 'RHEL 8', stale: false }

describe('U229② 同一位址兩筆資產', () => {
  it('清單上同位址兩列、查詢只回另一台：不借它的分類，寫待確認', async () => {
    ms = [LINUX_B]
    expect((await table([winA, linB])).os).toEqual(['待確認', 'Linux'])
  })
  it('查詢回同位址兩筆、這一列序號都對不上：待確認（不拿其中一筆）；失聯狀態照清單', async () => {
    ms = [{ ...LINUX_B, asset_serial: 'S8' }, { ...LINUX_B, asset_serial: 'S9', os_type: 'Windows' }]
    expect(await table([{ ...winA, stale: true }])).toEqual({ os: ['待確認'], state: ['已納管但失聯'] })
  })
  it('位址只有一筆：序號對不到照舊用位址；沒序號的列也是', async () => {
    ms = [LINUX_B]
    expect((await table([winA])).os).toEqual(['Linux'])
    expect((await table([{ ...winA, serial: null }])).os).toEqual(['Linux'])
  })
  it('分類來源：實測與人工指定各有短標籤', async () => {
    ms = [{ ...LINUX_B, asset_serial: 'S1', os_measured: true }, { ...LINUX_B, os_override: { by: 'amy' } }]
    expect((await table([winA, linB])).os).toEqual(['Linux（實測）', 'Linux（人工指定）'])
  })
  it('待確認的列不給改分類（改了不會生效），寫明原因；分得出的列照給', async () => {
    ms = [LINUX_B]
    const w = await mountIt([winA, linB])
    const [a, b] = w.findAll('.op')
    expect(a.find('[data-test="managed-move"]').exists()).toBe(false)
    expect(a.find('[data-test="managed-no-move"]').text()).toBe('待確認，不能改分類')
    expect(a.find('[data-test="managed-no-move"]').attributes('title')).toContain('同一個位址')
    expect(b.find('[data-test="managed-move"]').exists()).toBe(true)
  })
  it('OS 晶片：待確認自己一格，加總＝清單筆數；點待確認時不給「完整 Excel」（後端篩不出這一格）', async () => {
    ms = [LINUX_B]
    const rows = [winA, linB, { ...winA, key: 'kC', name: 'none', ip: '10.99.0.7', serial: 'S7' }]
    const w = await mountIt(rows)
    const chips = w.findAll('[data-test^="mos-"]').filter(c => c.attributes('data-test') !== 'mos-all').map(c => c.text())
    process.stdout.write(`晶片：${chips.join('｜')}　清單 ${rows.length} 台
`)
    expect([...chips].sort()).toEqual(['Linux 1', '待確認 1', '未填 1'].sort())
    expect(chips.reduce((n, c) => n + Number(c.split(' ').pop()), 0)).toBe(rows.length)
    expect(w.find('[data-test="managed-excel"]').exists()).toBe(true)
    query.mos = '待確認'
    await flushPromises()
    expect(w.findAll('.os').map(x => x.text())).toEqual(['待確認'])
    expect(w.find('[data-test="managed-excel"]').exists()).toBe(false)
  })
  it('純函式：序號優先；同位址兩筆＝null', () => {
    const byIp = uniqueByIp([{ ip: '10.99.0.9', n: 1 }, { ip: '10.99.0.9', n: 2 }, { ip: '10.99.0.8', n: 3 }], x => x.ip)
    expect(byIp).toEqual({ '10.99.0.9': null, '10.99.0.8': { ip: '10.99.0.8', n: 3 } })
    expect(managedInfoOf({ serial: 'S2', ip: '10.99.0.9' }, { S2: LINUX_B }, { '10.99.0.9': null })).toBe(LINUX_B)
    expect(managedAmbiguous({ serial: 'S2', ip: '10.99.0.9' }, { S2: LINUX_B }, { '10.99.0.9': null })).toBe(false)
  })
  it('匯出也一樣：對不到序號、同位址兩列＝待確認；篩到只剩一列時照全部列判', () => {
    const items = [{ 資產序號: 'S2', IP: '10.99.0.9', 機房: '甲' }]
    expect(joinExportRows([winA], items, [winA, linB])[0]).toMatchObject({ x1: '待確認' })
    expect(joinExportRows([linB], items, [winA, linB])[0]).toMatchObject({ x1: '甲' })
    expect(joinExportRows([winA], items)[0]).toMatchObject({ x1: '甲' })
  })
})
