// G6 線 E（2026-12-10）：6.2 設備收集「SAN Fabric」頁籤——四種檢視、Fabric 篩選（網址）、只收到一半可下鑽。全假資料。
import { enableAutoUnmount, flushPromises, mount } from '@vue/test-utils'
import { computed, defineComponent, h, onMounted, reactive, ref } from 'vue'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

enableAutoUnmount(afterEach)
const route = reactive({ query: {} as Record<string, any> })
let tables: any[] = []
let fail = false
const Table = defineComponent({ props: ['rows', 'cols', 'prefix', 'rowKey', 'empty', 'max', 'exportName', 'unit'], setup(p) {
  return () => { tables.push(p); return h('div', { class: 'tbl', 'data-export': p.exportName }, (p.rows ?? []).map((r: any) => h('div', { class: 'row' }, JSON.stringify(r)))) }
} })
const OV = {
  fabrics: [
    { fabric_key: 'wwn:100000051eaa0001', key_basis: 'principal_wwn', fabric_name: null, principal_name: 'FAKE_SW_A1', switch_count: 2, collected_count: 2,
      isl_count: 1, effective_cfg: 'FAKE_CFG_A', effective_state: '有生效設定', zone_count: 2, status: '只收到一半',
      missing: { switches: [{ ip: '10.99.10.12', switch: 'FAKE_SW_A2', parts: ['機箱序號／電源風扇（chassisshow）'] }], not_collected: [] }, collected_at: '2026-12-10 10:05:00' },
    { fabric_key: 'name:FAKE_FAB_B', key_basis: 'fabric_name', fabric_name: 'FAKE_FAB_B', principal_name: 'FAKE_SW_B1', switch_count: 2, collected_count: 1,
      isl_count: null, isl_state: '未收到', effective_cfg: null, effective_state: '沒有生效設定', zone_count: 0, zone_member_count: 0, status: '只收到一半', missing: { switches: [], fabric: ['成員清單不一致：x'], not_collected: ['FAKE_SW_B2'] }, collected_at: '2026-12-10 10:10:00' }],
  switches: [{ ip: '10.99.10.11' }, { ip: '10.99.10.12' }, { ip: '10.99.20.11' }], partial: 1, rebuilt_at: '2026-12-10 10:11:00',
}
const DET = {
  members: [
    { fabric_key: 'wwn:100000051eaa0001', wwn: '100000051eaa0001', name: 'FAKE_SW_A1', collect_status: '正常', switch_role: 'Principal', missing: [] },
    { fabric_key: 'wwn:100000051eaa0001', wwn: '100000051eaa0002', name: 'FAKE_SW_A2', collect_status: '只收到一半', switch_role: 'Subordinate', missing: ['機箱序號／電源風扇（chassisshow）'], chassis_state: '未收到', chassis_reason: 'No chassis permission' },
    { fabric_key: 'name:FAKE_FAB_B', wwn: '1000c4f57cbb0012', name: 'FAKE_SW_B2', collect_status: '沒收到', switch_role: '查不到', missing: [] }],
  isls: [{ id: 1, fabric_key: 'wwn:100000051eaa0001', local_name: 'FAKE_SW_A1', remote_name: 'FAKE_SW_A2' }],
  zones: [{ id: 1, fabric_key: 'wwn:100000051eaa0001', zone_name: 'Z1', member: '10:00:00:00:c9:99:00:01', member_wwpn: '10000000c9990001' }],
}
beforeEach(() => {
  tables = []; fail = false; route.query = { tab: 'fabric' }
  for (const [k, v] of Object.entries({ ref, reactive, computed, onMounted })) vi.stubGlobal(k, v)
  vi.stubGlobal('useRoute', () => route)
  vi.stubGlobal('useApi', () => ({ apiFetch: async (url: string) => {
    if (fail) throw Object.assign(new Error('x'), { data: { detail: '逾時' } })
    if (url === '/api/san/fabrics') return OV
    if (url === '/api/san/fabrics/detail') return DET
    throw new Error(`沒預期的 ${url}`)
  } }))
})
const stubs = { InfoNote: { template: '<i class="note"><slot /></i>' }, V2Table: Table, NuxtLink: { props: ['to'], template: '<a :href="JSON.stringify(to)"><slot /></a>' } }
async function mk() {
  const C = (await import('../components/v2/SanFabric.vue')).default
  const w = mount(C, { global: { stubs } }); await flushPromises(); return w
}

describe('SAN Fabric 頁籤', () => {
  it('預設 Fabric 檢視：一行結論（只收到一半、成員未收集可點）、表格可匯出', async () => {
    const w = await mk()
    expect(w.find('[data-test="fabric-concl"]').text()).toContain('只收到一半 1 台')
    expect(w.find('[data-test="fabric-partial"]').attributes('href')).toContain('"fv":"member"')
    expect(w.find('[data-test="fabric-uncollected"]').text()).toContain('成員未收集 1 台')
    const t = tables.at(-1)
    expect(t.exportName).toBe('SAN_Fabric')
    expect(t.rows.map((r: any) => r.name_text)).toEqual(['主交換器 FAKE_SW_A1', 'FAKE_FAB_B'])
    expect(t.rows[0].miss_text).toContain('FAKE_SW_A2：缺 機箱序號')
    expect(t.rows[1].miss_text).toContain('未收集：FAKE_SW_B2')
    expect(t.rows[1].miss_text).toContain('成員清單不一致')
    expect(t.rows[1].isl_text).toBe('未收到')
    expect(t.cols.find((c: any) => c.k === 'isl_text').link(t.rows[1])).toBeNull()
    expect(t.rows[1].zone_text).toBe(0)
  })
  it('成員檢視＋網址 fab 篩選只看該 Fabric', async () => {
    route.query = { tab: 'fabric', fv: 'member', fab: 'wwn:100000051eaa0001' }
    await mk()
    const t = tables.at(-1)
    expect(t.exportName).toBe('SAN_Fabric_成員')
    expect(t.rows.map((r: any) => r.name)).toEqual(['FAKE_SW_A1', 'FAKE_SW_A2'])
    expect(t.rows[1].miss_text).toContain('chassisshow')
  })
  it('ISL、生效 Zone 檢視各自有表', async () => {
    route.query = { tab: 'fabric', fv: 'zone' }
    await mk()
    expect(tables.at(-1).rows[0].member_wwpn).toBe('10000000c9990001')
    route.query = { tab: 'fabric', fv: 'isl' }
    await flushPromises()
    expect(tables.at(-1).exportName).toBe('SAN_Fabric_ISL')
  })
  it('載入失敗講原因，不當成沒有 Fabric', async () => {
    fail = true
    const w = await mk()
    expect(w.find('[data-test="fabric-err"]').text()).toContain('逾時')
    expect(w.findAll('.tbl').length).toBe(0)
  })
})
