// 2.116.0（U89）OCP 叢集層盤點的畫面實掛：
//   · 3-7 OCP 分頁「經叢集 API 盤點」：每座叢集的卡片數字＝點下去的列數；沒讀到時顯示狀態字（只收到一半／待設定），不顯示 0
//   · 3.2 OCP 叢集頁：已裝 Operator 表、EOS 一行（沒登記＝待設定）
//   · 6.1 漏斗 API 掌握篩選（utils/funnel 純函式）
//   · 設定頁：kubeadmin 移除證明與 OCP 版本 EOS 會送進儲存內容
// Nuxt 自動匯入以 stubGlobal 提供；V2Table／InfoNote 為簡化替身；API 全假、無網路；示範資料只用 demo-*、10.99.x。
import { enableAutoUnmount, flushPromises, mount } from '@vue/test-utils'
import { computed, defineComponent, h, nextTick, onBeforeUnmount, onMounted, reactive, ref, watch } from 'vue'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { useLatest } from '../composables/useLatest'
import { OS_LABEL } from '../composables/accountCells'
import { filterFunnel, type FunnelFilter, type FunnelRow } from '../utils/funnel'

enableAutoUnmount(afterEach)
const route = reactive<{ path: string; query: Record<string, string>; params: Record<string, string> }>({ path: '/', query: {}, params: {} })
let handler: (u: string, o?: any) => any = () => ({})
const calls: { url: string; opts: any }[] = []
const Note = defineComponent({ setup(_p, { slots }) { return () => h('i', { class: 'note' }, slots.default?.()) } })
const V2Table = defineComponent({ props: ['rows', 'cols', 'prefix'], setup(p) {
  return () => h('div', { class: 'tbl', 'data-prefix': p.prefix }, (p.rows ?? []).map((r: any) => h('div', { class: 'row' },
    (p.cols ?? []).map((c: any) => h('span', { class: `c-${c.k}` }, String(c.text ? c.text(r) : r[c.k] ?? ''))))))
} })
const pass = defineComponent({ setup(_p, { slots }) { return () => h('span', slots.default?.()) } })
const stubs = { V2Table, InfoNote: Note, NuxtLink: pass, ClientOnly: pass, V2AccountDashboard: pass }

beforeEach(() => {
  route.query = {}; calls.length = 0; handler = () => ({})
  for (const [k, v] of Object.entries({ ref, reactive, computed, watch, onMounted, onBeforeUnmount, nextTick, useLatest })) vi.stubGlobal(k, v)
  vi.stubGlobal('useRoute', () => route)
  vi.stubGlobal('useRouter', () => ({ replace: (o: any) => { route.query = o.query ?? {} }, push: (o: any) => { route.query = o.query ?? {} }, resolve: () => ({ fullPath: '' }) }))
  vi.stubGlobal('useAuth', () => ({ canWrite: ref(true), isViewer: ref(false), isAdmin: ref(true) }))
  vi.stubGlobal('useToast', () => ({ showToast: () => {} }))
  vi.stubGlobal('useRuntimeConfig', () => ({ public: { apiBase: '' } }))
  vi.stubGlobal('httpReason', async () => '')
  vi.stubGlobal('navigateTo', () => {})
  vi.stubGlobal('useTableExport', () => ({ exportTable: () => {}, busy: ref(false) }))
  vi.stubGlobal('useFeatureFlags', () => ({ flags: ref([]), ensureLoaded: () => {}, isEnabled: () => true }))
  const api = async (u: string, o: any = {}) => { calls.push({ url: u, opts: o }); return handler(u, o) }
  vi.stubGlobal('useApi', () => ({ apiFetch: api }))
  vi.stubGlobal('useGuardedFetch', () => ({ guardedFetch: api }))
  localStorage.clear()
})
afterEach(() => vi.unstubAllGlobals())

// ───────────────────────── 3-7 OCP 分頁
const card = (rows: any[]) => ({ n: rows.length, rows, why: '' })
const strip = (c: any) => { const o: any = {}; for (const [k, v] of Object.entries(c)) o[k] = v && typeof v === 'object' && 'rows' in (v as any) ? (({ rows, ...x }: any) => x)(v) : v; return o }
const CLUSTERS = () => ({ enabled: true, clusters: [
  { name: 'demo-ocp-a', cia_name: 'demo-ocp-a', status: '正常', message: '', collected_at: '2026-12-15 18:30:05', inventory_at: '2026-12-15 18:30:05', missing: [],
    humans: card([{ __no: 1, name: 'demo-alice', full_name: 'Alice', sources: 'demo-ldap（LDAP）', groups: 'demo-devs', high: true }]),
    holders: { ...card([{ __no: 1, kind: '使用者', name: 'demo-alice', via_text: 'cluster-admin（demo-admins-alice）', via: ['x'], builtin: false, note: '' },
      { __no: 2, kind: '使用者', name: 'demo-dave', via_text: 'cluster-admin 經群組 demo-ocp-admins', via: ['x'], builtin: false, note: '' }]), builtin_n: 0 },
    priv_sa: card([{ __no: 1, namespace: 'demo-app', name: 'legacy-sa', via_text: 'SCC privileged（特權容器）', via: ['x'], builtin: false }]),
    ns_high: card([]), kubeadmin: { state: '待確認', why: '有其他登入來源', tone: 'warn' } },
  { name: 'demo-ocp-b', cia_name: 'demo-ocp-b', status: '只收到一半', message: '', collected_at: '2026-12-15 18:30:05', inventory_at: '2026-12-15 18:30:05',
    missing: [{ part: 'users', label: '使用者（users）', affects: '人員帳號清單', why: '唯讀角色沒有這一項的權限' }],
    humans: { n: null, rows: [], why: '缺使用者（users）' }, holders: { ...card([]), builtin_n: 0 }, priv_sa: card([]), ns_high: card([]),
    kubeadmin: { state: '疑似仍在', why: '沒有其他登入來源', tone: 'bad' } },
  { name: 'demo-ocp-c', cia_name: '', status: '待設定', message: '', collected_at: null, inventory_at: null, missing: [],
    humans: { n: null, rows: [], why: '待設定' }, holders: { n: null, rows: [], why: '待設定' }, priv_sa: { n: null, rows: [], why: '待設定' },
    ns_high: { n: null, rows: [], why: '待設定' }, kubeadmin: { state: '待確認', why: '', tone: 'warn' } }] })

async function mountDash(canDetail = true) {
  localStorage.setItem('acctDash.osTab', 'ocp')
  handler = (u, o) => {
    if (u === '/api/accounts') return { items: [] }
    if (u === '/api/accounts/inventoried-hosts') return { items: [], os_counts: { linux: 1 } }
    if (u === '/api/accounts/ocp-nodes') return { items: [{ ip: '10.99.80.1', hostname: 'demo-ocp-a-master-0', cluster: 'demo-ocp-a', role: 'Master' }] }
    if (u === '/api/accounts/ocp-clusters') { const d = CLUSTERS(); return { ...d, clusters: d.clusters.map(strip), can_detail: canDetail } }
    if (u === '/api/accounts/ocp-clusters/detail') {
      const c: any = CLUSTERS().clusters.find(x => x.name === o?.query?.cluster)
      return { cluster: c.name, card: o.query.card, n: c[o.query.card].n, rows: c[o.query.card].rows }
    }
    return { items: [] }
  }
  const { default: Dash } = await import('../components/v2/AccountDashboard.vue')
  const w = mount(Dash, { global: { stubs, components: stubs } })
  await flushPromises(); await flushPromises()
  return w
}

describe('3-7 OCP 分頁：經叢集 API 盤點', () => {
  it('分頁名稱寫明經叢集 API 盤點', () => {
    expect(OS_LABEL.ocp).toBe('OCP（經叢集 API 盤點）')
  })
  it('卡片數字＝點下去的列數；經群組取得的列寫怎麼拿到的', async () => {
    const w = await mountDash()
    const c = w.find('[data-test="ocp-card-demo-ocp-a-holders"]')
    expect(c.find('.tn').text()).toBe('2')
    expect(calls.some(x => x.url === '/api/accounts/ocp-clusters/detail')).toBe(false)   // 摘要不帶名單，點了才要
    await c.trigger('click'); await flushPromises()
    const d = calls.find(x => x.url === '/api/accounts/ocp-clusters/detail')
    expect(d?.opts.query).toEqual({ cluster: 'demo-ocp-a', card: 'holders' })
    const rows = w.find('[data-test="ocp-drill"]').findAll('.row')
    expect(rows.length).toBe(2)
    expect(w.find('[data-test="ocp-drill"]').text()).toContain('經群組 demo-ocp-admins')
  })
  it('一般登入者：看得到數字，卡片點不開、不會去要名單', async () => {
    const w = await mountDash(false)
    const c = w.find('[data-test="ocp-card-demo-ocp-a-holders"]')
    expect(c.find('.tn').text()).toBe('2')
    expect(c.attributes('disabled')).toBeDefined()
    await c.trigger('click'); await flushPromises()
    expect(calls.some(x => x.url === '/api/accounts/ocp-clusters/detail')).toBe(false)
    expect(w.find('[data-test="ocp-drill"]').exists()).toBe(false)
    expect(w.find('[data-test="ocp-clusters"] .note').text()).toContain('名單限管理員')
  })
  it('名單載入失敗要講出來，不顯示成沒有', async () => {
    const w = await mountDash()
    const base = handler
    handler = (u, o) => { if (u === '/api/accounts/ocp-clusters/detail') throw Object.assign(new Error('x'), { data: { detail: '存取紀錄寫入失敗，暫不提供名單' } }); return base(u, o) }
    await w.find('[data-test="ocp-card-demo-ocp-a-humans"]').trigger('click'); await flushPromises()
    expect(w.find('[data-test="ocp-drill-err"]').text()).toContain('存取紀錄寫入失敗')
    expect(w.find('[data-test="ocp-drill"]').exists()).toBe(false)
  })
  it('沒讀到的是狀態字不是 0；待設定整座顯示待設定；缺哪項收在註裡', async () => {
    const w = await mountDash()
    expect(w.find('[data-test="ocp-card-demo-ocp-b-humans"] .tn').text()).toBe('只收到一半')
    expect(w.find('[data-test="ocp-card-demo-ocp-c-holders"] .tn').text()).toBe('待設定')
    expect(w.find('[data-test="ocp-acc-demo-ocp-b"] [data-test="ocp-missing"]').text()).toContain('影響人員帳號清單')
    expect(w.find('[data-test="ocp-acc-demo-ocp-b"] [data-test="ocp-kubeadmin"]').text()).toContain('疑似仍在')
    expect(w.find('[data-test="ocp-card-demo-ocp-c-holders"]').attributes('disabled')).toBeDefined()
  })
  it('節點層只留一句 core 的說明，收在註裡', async () => {
    const w = await mountDash()
    const nodes = w.find('[data-test="ocp-nodes"]')
    expect(nodes.find('.note').text()).toContain('core')
  })
})

// ───────────────────────── 3.2 OCP 叢集頁：Operator、EOS
describe('3.2 OCP 叢集頁：已裝 Operator 與 EOS', () => {
  const OCP = (eos: any, operators: any) => {
    const m = { name: 'demo-ocp-a', cia_cluster: 'demo-ocp-a', status: '正常', message: '', collected_at: '2026-12-15 18:30:05', ok_at: '2026-12-15 18:30:05', version: '4.16.21',
      upgrading: false, cv_state: 'Completed', degraded_operators: [], degraded_count: 0, nodes_total: 1, nodes_ready: 1, nodes_ok: true,
      nodes_at: '2026-12-15 18:30:05', nodes_fresh: true, missing: [], token_warn: '', eos, operators, mcp: [] }
    return { clusters: [{ cluster: 'demo-ocp-a', basis: '主機名', node_count: 1, by_role: {}, by_stage: {}, versions: {}, locations: {}, environments: {}, primary_location: '', primary_env: '', spans: [], risks: [], vips: [],
      role_tiers: {}, measured: m, nodes: [] }], totals: { clusters: 1, nodes: 1, ungrouped: 0 }, cluster_names: ['demo-ocp-a'], note: '',
      api: { enabled: true, clusters: [m], unmatched_clusters: [], cia_without_api: [], pending_by_kind: {}, pending: [] } }
  }
  async function mnt(d: any) {
    route.query = { cluster: 'demo-ocp-a' }
    handler = (u) => (u === '/api/arch/ocp' ? d : {})
    const { default: OcpDetail } = await import('../components/v2/OcpDetail.vue')
    const w = mount(OcpDetail, { global: { stubs } })
    await flushPromises()
    return w
  }
  const ops = { n: 2, why: '', rows: [
    { __no: 1, name: 'elasticsearch-operator', channel: 'stable-5.8', version: '5.8.1', csv: 'elasticsearch-operator.v5.8.1', catalog: 'redhat-operators', catalog_ns: 'openshift-marketplace', namespace: 'openshift-operators-redhat', installed: true, state: 'AtLatestKnown' },
    { __no: 2, name: 'openshift-gitops-operator', channel: 'latest', version: '1.12.3', csv: '', catalog: 'redhat-operators', catalog_ns: '', namespace: 'openshift-gitops-operator', installed: true, state: '' }] }
  it('Operator 表列數＝標題數字；版本、頻道、來源目錄都在', async () => {
    const w = await mnt(OCP({ minor: '4.16', date: '', source: '', status: '待設定', days: null }, ops))
    const t = w.find('[data-testid="ocp-operators"]')
    expect(t.findAll('.row').length).toBe(2)
    expect(t.text()).toContain('5.8.1')
    expect(t.text()).toContain('stable-5.8')
    expect(t.text()).toContain('redhat-operators')
    expect(w.find('[data-testid="ocp-eos"]').text()).toContain('4.16 待設定')
  })
  it('有登記 EOS：顯示日期與狀態；Operator 沒讀到顯示只收到一半，不是 0', async () => {
    const w = await mnt(OCP({ minor: '4.16', date: '2027-06-27', source: 'demo', status: '一年內到期', days: 194 }, { n: null, rows: [], why: '缺 Operator 訂閱（subscriptions）' }))
    expect(w.find('[data-testid="ocp-eos"]').text()).toContain('4.16・2027-06-27（一年內到期）')
    expect(w.find('[data-testid="ocp-operators"]').exists()).toBe(false)
    expect(w.text()).toContain('只收到一半')
  })
})

// ───────────────────────── 6.1 漏斗 API 掌握
describe('6.1 漏斗 API 掌握篩選', () => {
  const row = (ip: string, api: boolean | null): FunnelRow => ({ ip, hostname: `h-${ip}`, asset_serial: `S-${ip}`, environment: '正式', env_group: 'prod', physical_location: '甲',
    os: 'CoreOS 4.16', os_type: 'OpenShift 節點', stage: 'exempt', stage_label: '不納管', collect_ok: null, onboard_block: null, onboard_exempt: true, api_seen: api })
  const items = [row('10.99.80.1', true), row('10.99.80.2', false), row('10.99.80.3', null)]
  const base: FunnelFilter = { todoStages: [], onlyTodo: false, stage: '', stageSet: [], env: [], loc: [], os: [], kw: '' }
  it('api=1 只留掌握到的、api=0 只留沒有的、不帶不篩', () => {
    expect(filterFunnel(items, { ...base, api: '1' }).map(r => r.ip)).toEqual(['10.99.80.1'])
    expect(filterFunnel(items, { ...base, api: '0' }).map(r => r.ip)).toEqual(['10.99.80.2'])
    expect(filterFunnel(items, base).length).toBe(3)
  })
  it('api=stale 只留「所屬叢集節點清單過期」的', () => {
    const its = [...items, { ...row('10.99.80.4', false), api_stale: true }]
    expect(filterFunnel(its, { ...base, api: 'stale' }).map(r => r.ip)).toEqual(['10.99.80.4'])
    expect(filterFunnel(its, { ...base, api: '0' }).map(r => r.ip)).toEqual(['10.99.80.2', '10.99.80.4'])
  })
})

// ───────────────────────── 設定頁
describe('OCP 設定頁：kubeadmin 證明與版本 EOS', () => {
  const view = () => ({ enabled: false, run_at: '18:30', counts: {}, last_run: null, runs: [], config_audit: [], latest: { clusters: [] },
    clusters: [{ name: 'demo-ocp-a', api_url: 'https://api.demo-ocp-a.example.local:6443', cia_name: '', ca_pem: '', ca_set: false, enabled: true, has_token: true,
      token_expires: '', token_set_at: '', token_warn: '', updated_at: '', updated_by: 'admin', kubeadmin_removed_on: '', kubeadmin_note: '' }],
    eos: [{ version: '4.16', date: '', source: '', in_use: true, ref_date: '', ref_source: '' }] })
  it('填了 kubeadmin 日期、EOS 日期與出處會送進儲存內容', async () => {
    handler = (u) => (u === '/api/integrations/ocp' ? view() : {})
    const { default: Comp } = await import('../components/v2/IntegrationOcp.vue')
    const w = mount(Comp, { global: { stubs } })
    await flushPromises()
    await w.find('input[aria-label="kubeadmin 移除證明日期"]').setValue('2026-12-01')
    await w.find('input[aria-label="kubeadmin 證明說明"]').setValue('demo-文件-001')
    await w.find('input[aria-label="EOS 日期"]').setValue('2027-06-27')
    await w.find('input[aria-label="EOS 出處"]').setValue('demo-生命週期頁')
    await w.findAll('button').find(b => b.text() === '儲存設定')!.trigger('click'); await flushPromises()
    const put = calls.find(c => c.url === '/api/integrations/ocp' && c.opts.method === 'PUT')!
    expect(put.opts.body.clusters[0]).toMatchObject({ kubeadmin_removed_on: '2026-12-01', kubeadmin_note: 'demo-文件-001' })
    expect(put.opts.body.eos).toEqual([{ version: '4.16', date: '2027-06-27', source: 'demo-生命週期頁' }])
  })
})
