<script setup lang="ts">
// 3.2「OCP 逐台明細」頁籤（V40，2.047.3 V2 原生；取代嵌入的舊 pages/ocp.vue）。同一批 API：GET /api/arch/ocp、PUT /api/arch/ocp/role、PUT /api/arch/ocp/cluster。
// 三種看法都在網址上（可分享）：全部叢集（?risk= 只看某種要注意的）｜指定一座（?cluster=，含 VIP／版本／角色／要注意＋逐台節點，可改角色與叢集）｜
// 跨叢集看某種角色（?role=，沒指定叢集時）。改角色／叢集限一般帳號以上（後端另擋），改完重新向後端拿，不在前端自己搬。
interface OcpNode { hostname: string | null; ip: string | null; asset_serial: string | null; role: string; os: string; stage: string; stage_label: string; tone: string
  location: string | null; environment: string | null; api_id: string | null; purpose: string | null; dup_count: number; dup_reason: string
  cluster_basis: string; cluster_by: string | null; cluster_at: string | null; role_basis: string
  measured?: { name: string; ready: boolean | null; os_image: string; kernel: string; kubelet: string; roles: string[]; cluster: string; status: string
    nodes_at: string | null; nodes_fresh: boolean } }
// 2.113.0（U86）叢集 API 實測（模組開著才有）：跟 CIA 人填並列，不互蓋
interface OcpMeasured { name: string; cia_cluster: string | null; status: string; message: string; collected_at: string | null; ok_at: string | null; version: string
  upgrading: boolean; cv_state: string; degraded_operators: { name: string; why: string }[]; degraded_count: number; nodes_total: number; nodes_ready: number
  nodes_ok: boolean; nodes_at: string | null; nodes_fresh: boolean; missing: string[]; token_warn: string
  // 2.116.0（U89）：EOS 用 API 實測版本（日期在設定頁，查不到＝待設定）；已裝 Operator（Subscription）；節點設定組（只看狀態）
  eos?: { minor: string; date: string; source: string; status: string; days: number | null }
  operators?: { n: number | null; rows: OcpOperator[]; why: string }
  mcp?: { name: string; machines: number | null; ready: number | null; updated: boolean | null; updating: boolean | null; degraded: boolean | null; config: string; sources: string[] }[] | null }
interface OcpOperator { __no: number; name: string; channel: string; version: string; csv: string; catalog: string; catalog_ns: string; namespace: string; installed: boolean; state: string }
interface OcpPending { __no: number; kind: string; api_cluster: string; cia_cluster: string | null; hostname: string | null; ip: string | null
  asset_serial: string | null; ready: boolean | null; os_image: string; detail?: string }
interface OcpApi { enabled: boolean; error?: string; clusters?: OcpMeasured[]; unmatched_clusters?: OcpMeasured[]; pending?: OcpPending[]
  pending_by_kind?: Record<string, number>; cia_without_api?: string[] }
interface OcpCluster { cluster: string; basis: string; node_count: number; nodes: OcpNode[]; by_role: Record<string, number>; by_stage: Record<string, number>
  versions: Record<string, number>; locations: Record<string, number>; environments: Record<string, number>; primary_location: string; primary_env: string
  spans: string[]; risks: string[]; vips: string[]; role_tiers: Record<string, { count: number; retired: number; ready: number; worst: string; by_stage: Record<string, number> }>
  measured?: OcpMeasured }
interface OcpData { clusters: OcpCluster[]; totals: { clusters: number; nodes: number; ungrouped: number }; cluster_names: string[]; note: string; api?: OcpApi }
// 可以指定的角色（跟後端 ocp_cluster.ROLES 一致）；「未標示」是判不出來的結果，不是可指定的角色
const ROLES = ['Master', 'Infra', 'Worker', 'Bootstrap']
const RISK_LABEL: Record<string, string> = { mixed: '同叢集混版', dup: '同一節點重複登記', span: '跨機房或跨環境', swap: '疑似汰換', style: '版本寫法不一致' }
const { apiFetch } = useApi()
const { guardedFetch } = useGuardedFetch()
const { showToast } = useToast()
const { isViewer } = useAuth()
const route = useRoute()
const router = useRouter()
const qs = (k: string) => (typeof route.query[k] === 'string' ? String(route.query[k]) : '')
const data = ref<OcpData | null>(null)
const loading = ref(true)
const err = ref('')
const begin = useLatest()
async function load() {
  const isLatest = begin()
  try { const r = await apiFetch<OcpData>('/api/arch/ocp'); if (!isLatest()) return; data.value = r; err.value = '' } catch (e: any) { if (isLatest()) err.value = `叢集資料載入失敗：${e?.data?.detail ?? e?.message ?? '未知錯誤'}` } finally { if (isLatest()) loading.value = false }
}
onMounted(load)
const picked = computed(() => qs('cluster'))
const riskFilter = computed(() => qs('risk'))
const roleFilter = computed(() => qs('role'))
const pendingView = computed(() => qs('pending') === '1')
const api = computed(() => (data.value?.api?.enabled ? data.value.api : null))
// Ready 數一律帶「節點清單是哪個時間的資料」，超過 26 小時沒更新標「舊」（後端 nodes_fresh）
const whenText = (at?: string | null, fresh?: boolean) => (at ? `（${at.slice(5, 16)}${fresh ? '' : ' 舊資料'}）` : '')
const readyText = (m?: OcpMeasured) => (m && m.nodes_total ? `${m.nodes_ready}／${m.nodes_total}${whenText(m.nodes_at, m.nodes_fresh)}` : '—')
const pendTone = (r: any) => (r.kind === 'API 沒有' || r.kind === '未登記' ? 'test' : '')
const pendRows = computed(() => (api.value?.pending ?? []).filter(p => !picked.value || p.cia_cluster === picked.value || p.api_cluster === picked.value)
  .map((p, i) => ({ ...p, __no: i + 1, key: `${p.kind}|${p.api_cluster}|${p.hostname}|${i}`, ready_text: p.ready == null ? '—' : p.ready ? 'Ready' : 'NotReady', cia_text: p.cia_cluster || '（CIA 沒有這座）' })))
const pendCols = [{ k: 'kind', label: '待確認', tone: pendTone }, { k: 'hostname', label: '節點', link: (r: any) => (r.asset_serial ? `/v2/machine/${encodeURIComponent(r.asset_serial)}` : null) },
  { k: 'ip', label: 'IP', mono: true }, { k: 'api_cluster', label: 'API 叢集' }, { k: 'cia_text', label: 'CIA 分群' }, { k: 'ready_text', label: '實測 Ready' },
  { k: 'os_image', label: '實測 RHCOS' }, { k: 'detail', label: '說明' }]
const one = computed(() => data.value?.clusters.find(c => c.cluster === picked.value) ?? null)
// 換看法用 push（上一頁回得去）；換一座叢集時清掉 risk（risk 只用在全部叢集那張表）
const go = (patch: Record<string, string | undefined>) => router.push({ query: { ...route.query, ...patch } })
const pick = (name: string) => go({ cluster: name || undefined, risk: undefined })

function riskHit(c: OcpCluster, kind: string) {
  const all = [...c.risks, ...c.spans]
  if (kind === 'mixed') return all.some(r => r.includes('種版本'))
  if (kind === 'dup') return all.some(r => r.includes('多筆登記'))
  if (kind === 'span') return c.spans.length > 0
  if (kind === 'swap') return all.some(r => r.includes('汰換'))
  if (kind === 'style') return all.some(r => r.includes('寫法不同'))
  return true
}
const sumTier = (c: OcpCluster, k: 'count' | 'retired' | 'ready') => Object.values(c.role_tiers).reduce((s, t) => s + t[k], 0)
const listRows = computed(() => (data.value?.clusters ?? []).filter(c => !riskFilter.value || riskHit(c, riskFilter.value)).map((c, i) => ({
  __no: i + 1, cluster: c.cluster, basis: c.basis, live: sumTier(c, 'count'), retired: sumTier(c, 'retired'), ready: sumTier(c, 'ready'),
  location: c.primary_location, environment: c.primary_env, versions: Object.keys(c.versions).join('、'), vips: c.vips.length, risks: c.risks.length + c.spans.length,
  m_status: c.measured?.status ?? (api.value ? '沒有對應的 API 設定' : ''), m_version: c.measured?.version ?? '', m_ready: readyText(c.measured),
  m_deg: c.measured ? c.measured.degraded_count : null, m_at: c.measured?.collected_at ?? '',
  m_eos: c.measured?.eos ? eosText(c.measured.eos) : '', m_ops: c.measured?.operators ? opsCount(c.measured.operators, c.measured.status) : '',
})))
const listCols = computed(() => [{ k: 'cluster', label: '叢集' }, { k: 'live', label: '現役台數', mono: true }, { k: 'retired', label: '已退役', mono: true }, { k: 'ready', label: '資料齊全', mono: true },
  { k: 'vips', label: '入口 VIP', mono: true }, { k: 'location', label: '主要機房' }, { k: 'environment', label: '環境' }, { k: 'versions', label: '版本（人填）' },
  ...(api.value ? [{ k: 'm_status', label: '實測狀態' }, { k: 'm_version', label: '實測版本', mono: true }, { k: 'm_ready', label: '實測 Ready／節點', mono: true },
    { k: 'm_deg', label: '異常元件', mono: true }, { k: 'm_eos', label: 'EOS（實測版本）' }, { k: 'm_ops', label: 'Operator', mono: true },
    { k: 'm_at', label: '上次收集', mono: true }] : []),
  { k: 'basis', label: '分群依據' }, { k: 'risks', label: '要注意', mono: true }])
// EOS：實測版本的小版 → 設定頁登記的日期；沒登記＝待設定（不猜）。Operator 數：沒讀到時是狀態字，不是 0
const eosText = (e: NonNullable<OcpMeasured['eos']>) => (!e.minor ? e.status : !e.date ? `${e.minor} ${e.status}` : `${e.minor}・${e.date}（${e.status}）`)
const opsCount = (o: NonNullable<OcpMeasured['operators']>, st: string) => (o.n != null ? String(o.n) : st === '正常' || st === '只收到一半' ? '只收到一半' : st)
const opRows = computed(() => (one.value?.measured?.operators?.rows ?? []).map(r => ({ ...r, key: `${r.namespace}/${r.name}`, ver: r.version || r.csv || '—', src: r.catalog + (r.catalog_ns ? `（${r.catalog_ns}）` : '') })))
const opCols = [{ k: 'name', label: 'Operator' }, { k: 'channel', label: '頻道' }, { k: 'ver', label: '版本', mono: true }, { k: 'src', label: '來源目錄' }, { k: 'namespace', label: '命名空間' }]
const mcpRows = computed(() => (one.value?.measured?.mcp ?? []).map((m, i) => ({ ...m, __no: i + 1, key: m.name, ready_t: `${m.ready ?? '—'}／${m.machines ?? '—'}`,
  st: m.degraded ? 'Degraded' : m.updating ? '更新中' : m.updated ? '已更新' : '不明', src_t: m.sources.join('、') })))
const machineLink = (r: any) => (r.asset_serial ? `/v2/machine/${encodeURIComponent(r.asset_serial)}` : null)
const nodeText = (r: any) => (r.hostname || '—') + (r.dup_count > 1 ? `（同台 ${r.dup_count} 筆）` : '')
const crossRows = computed(() => {
  if (one.value || !roleFilter.value) return []
  const out: any[] = []
  for (const c of data.value?.clusters ?? []) for (const n of c.nodes) if (n.role === roleFilter.value) out.push({ ...n, cluster: c.cluster, __no: out.length + 1, key: `${c.cluster}|${n.asset_serial || n.ip || n.hostname}|${out.length}` })
  return out
})
// 指定叢集的節點：現役排前面（跟架構圖上小方塊的順序一致）
const nodeRows = computed(() => {
  const gone = (n: OcpNode) => (n.stage === 'retired' || n.stage === 'exempt' ? 1 : 0)
  return [...(one.value?.nodes ?? []).filter(n => !roleFilter.value || n.role === roleFilter.value)].sort((a, b) => gone(a) - gone(b))
    .map((n, i) => ({ ...n, __no: i + 1, key: `${n.asset_serial || n.ip || n.hostname}|${i}`, role_text: (ROLES.includes(n.role) ? n.role : '未標示') + (n.role_basis === '人工指定' ? ' ✎' : ''),
      m_os: n.measured?.os_image ?? '',
      m_ready: n.measured ? (n.measured.ready == null ? '不明' : n.measured.ready ? 'Ready' : 'NotReady') + (n.measured.nodes_fresh ? '' : '（舊資料）') : '' }))
})
const nq = ref('')
const nodesShown = computed(() => { const q = nq.value.trim().toLowerCase(); return q ? nodeRows.value.filter(n => [n.hostname, n.ip, n.role, n.os, n.stage_label].some(v => (v || '').toString().toLowerCase().includes(q))) : nodeRows.value })
const saving = ref('')
// 三層分離第 4 批（L6）：逐台明細預設唯讀，按該列的「編輯」才出現角色／叢集下拉；改完或取消就收回（API 與請求內容不變）
const editing = ref('')
const toggleEdit = (n: OcpNode) => { editing.value = editing.value === n.asset_serial ? '' : n.asset_serial }
async function put(url: string, n: OcpNode, body: Record<string, string>, what: string) {
  if (!n.asset_serial) return
  saving.value = n.asset_serial
  try { await guardedFetch(url, { method: 'PUT', body: { asset_serial: n.asset_serial, ...body, reason: 'OCP 明細頁人工指定' } }); showToast(`已改${what}：${n.hostname || n.asset_serial}`, 'success'); editing.value = ''; await load() } catch (e: any) { showToast(`改${what}失敗：${e?.data?.detail ?? e?.message ?? '未知錯誤'}`, 'error') } finally { saving.value = '' }
}
const setRole = (n: OcpNode, role: string) => put('/api/arch/ocp/role', n, { role }, '角色')
const moveCluster = (n: OcpNode, cluster: string) => put('/api/arch/ocp/cluster', n, { cluster }, '叢集')
const stageTone = (r: any) => (r.tone === 'bad' ? 'prod' : r.tone === 'warn' ? 'test' : '')
</script>

<template>
  <div>
    <p v-if="err" class="err">{{ err }}</p>
    <p v-else-if="loading" class="muted">載入中…</p>
    <template v-else-if="data">
      <div class="bar">
        <select :value="picked" aria-label="選叢集" @change="pick(($event.target as HTMLSelectElement).value)">
          <option value="">全部叢集（{{ data.totals.clusters }} 座）</option>
          <option v-for="c in data.cluster_names" :key="c" :value="c">{{ c }}</option>
        </select>
        <span class="muted">共 {{ data.totals.clusters }} 座、{{ data.totals.nodes }} 個節點<template v-if="data.totals.ungrouped">，{{ data.totals.ungrouped }} 台判不出叢集</template></span>
        <span v-if="!one && riskFilter" class="chip on">只看「{{ RISK_LABEL[riskFilter] || riskFilter }}」<button type="button" class="x" aria-label="清除" @click="go({ risk: undefined })">✕</button></span>
        <span v-if="roleFilter" class="chip on">只看「{{ roleFilter }}」<button type="button" class="x" aria-label="清除" @click="go({ role: undefined })">✕</button></span>
        <button v-if="api && !one && !pendingView" type="button" class="chip" data-testid="ocp-pending-open" @click="go({ pending: '1' })">實測待確認 {{ (api.pending ?? []).length }}</button>
        <span v-if="pendingView && !one" class="chip on">只看「實測待確認」<button type="button" class="x" aria-label="清除" @click="go({ pending: undefined })">✕</button></span>
        <span v-if="data.api?.error" class="err">{{ data.api.error }}</span>
        <InfoNote>Ready 數後面括號是節點清單的資料時間，超過 26 小時沒更新會標「舊資料」，這時不判「API 沒有」。API 節點撞名＝同一座 API 有兩個節點算成同一台（主機名或 IP 相同），兩個都不掛實測。OCP 節點不建收集帳號，資料來自資產清單與掃描；角色或叢集判不出來時，可在表上自己指定。叢集 API 實測（模組開著才有）只讀 API、不碰節點，跟人填欄位並列；節點對資產用全站「同一台」的同一把尺。待確認：未登記＝API 有、資產庫沒有；API 沒有＝資產有、這座最近一次讀完整份節點清單卻沒有它（讀失敗或過期時不判）；分群不同＝API 跟 CIA 分在不同叢集；已登記但未判為 OCP 節點＝資產有登記，但 OS 沒寫成 CoreOS。</InfoNote>
      </div>

      <template v-if="pendingView && api && !one">
        <V2Table :rows="pendRows" :cols="pendCols" prefix="P" row-key="key" unit="筆" export-name="OCP實測待確認" empty="沒有待確認：API 與資產對得上" data-testid="ocp-pending" />
        <div v-if="(api.unmatched_clusters ?? []).length || (api.cia_without_api ?? []).length" class="boxes">
          <div v-if="(api.unmatched_clusters ?? []).length" class="box"><b>API 有、CIA 沒有這個分群</b>
            <p v-for="u in api.unmatched_clusters" :key="u.name" class="mono">{{ u.name }}（{{ u.status }}，{{ u.nodes_total }} 個節點）</p></div>
          <div v-if="(api.cia_without_api ?? []).length" class="box"><b>CIA 有、沒有設定 API 的分群</b>
            <p v-for="n in api.cia_without_api" :key="n" class="mono">{{ n }}</p></div>
        </div>
      </template>

      <V2Table v-else-if="!one && roleFilter" :rows="crossRows" prefix="X" row-key="key" unit="台" :export-name="`OCP節點_${roleFilter}`" empty="沒有這種角色的節點"
               :cols="[{ k: 'cluster', label: '叢集' }, { k: 'hostname', label: '節點', link: machineLink, text: nodeText }, { k: 'ip', label: 'IP', mono: true }, { k: 'os', label: '版本' },
                       { k: 'stage_label', label: '狀態', tone: stageTone }, { k: 'location', label: '機房' }, { k: 'purpose', label: '用途' }]">
        <template #cell-cluster="{ row }"><button type="button" class="lb" @click="pick(row.cluster)">{{ row.cluster }}</button></template>
      </V2Table>

      <V2Table v-else-if="!one" :rows="listRows" prefix="C" row-key="cluster" unit="座" export-name="OCP叢集清單" empty="沒有叢集"
               :cols="listCols">
        <template #cell-cluster="{ row }"><button type="button" class="lb" data-testid="ocp-pick" @click="pick(row.cluster)">{{ row.cluster }}</button></template>
      </V2Table>

      <template v-else>
        <h3 class="h3">{{ one.cluster }}<span class="muted">{{ one.primary_location }}・{{ one.primary_env }}・分群依據 {{ one.basis }}</span>
          <button type="button" class="lb" @click="pick('')">‹ 全部叢集</button></h3>
        <div class="boxes">
          <div class="box"><b>入口 VIP</b>
            <p v-if="!one.vips.length" class="muted" title="負載平衡清單沒對到這座，不代表沒有">未知</p>
            <p v-for="v in one.vips" v-else :key="v" class="mono">{{ v }}</p></div>
          <div class="box"><b>版本分佈</b><p v-for="(n, v) in one.versions" :key="v">{{ v }} × {{ n }}</p></div>
          <div class="box"><b>角色</b>
            <p v-for="(t, role) in one.role_tiers" :key="role"><button type="button" class="lb" @click="go({ role: roleFilter === String(role) ? undefined : String(role) })">{{ role }} {{ t.count }}</button>
              <span class="muted">資料齊全 {{ t.ready }}<template v-if="t.retired">、另有 {{ t.retired }} 台已退役</template></span></p></div>
          <div v-if="api" class="box wide" data-testid="ocp-measured-box"><b>叢集 API 實測</b>
            <p v-if="!one.measured" class="muted">這座沒有對應的 API 設定（或設定的 CIA 分群名不一樣）。</p>
            <template v-else>
              <p>{{ one.measured.status }}・版本 <span class="mono">{{ one.measured.version || '—' }}</span><template v-if="one.measured.upgrading">（升級中）</template>・Ready {{ readyText(one.measured) }}・上次收集 <span class="mono">{{ one.measured.collected_at || '—' }}</span></p>
              <p data-testid="ocp-eos">EOS：<template v-if="one.measured.eos">{{ eosText(one.measured.eos) }}</template><template v-else>—</template>
                <InfoNote>生命週期依叢集 API 實測版本（例 4.16.21 → 4.16）對設定頁「OCP 版本 EOS」登記的日期；沒登記＝待設定，不自己猜。CIA 人填的版本只供參考。<template v-if="one.measured.eos?.source">出處：{{ one.measured.eos.source }}</template></InfoNote></p>
              <p v-if="one.measured.degraded_count">異常元件：{{ one.measured.degraded_operators.map(d => `${d.name}（${d.why}）`).join('、') }}</p>
              <p v-if="one.measured.missing.length" class="warn">缺：{{ one.measured.missing.join('、') }}</p>
              <p v-if="one.measured.token_warn" class="warn">{{ one.measured.token_warn }}</p>
              <p class="muted">{{ one.measured.message }}</p>
            </template>
          </div>
          <div class="box wide"><b>要注意的</b>
            <p v-if="!one.risks.length && !one.spans.length" class="muted">沒偵測到混版、重複登記或跨機房。</p>
            <ul v-else><li v-for="r in [...one.spans, ...one.risks]" :key="r">{{ r }}</li></ul></div>
        </div>
        <template v-if="api && one.measured">
          <b class="sub">已裝 Operator <template v-if="one.measured.operators?.n != null">{{ one.measured.operators.n }}</template>
            <span v-else class="warn">{{ one.measured.operators ? opsCount(one.measured.operators, one.measured.status) : '沒收到' }}</span>
            <InfoNote>叢集 API 讀 Operator 訂閱（Subscription）：名稱、頻道、已安裝版本（CSV）、來源目錄。7.3 軟體盤點的「搜尋軟體」也查得到。<template v-if="one.measured.operators?.why">{{ one.measured.operators.why }}</template></InfoNote></b>
          <V2Table v-if="one.measured.operators?.n != null" :rows="opRows" :cols="opCols" prefix="O" row-key="key" unit="個" :export-name="`OCP已裝Operator_${one.cluster}`" empty="這座沒有裝 Operator" data-testid="ocp-operators" />
          <details v-if="mcpRows.length" class="more"><summary>節點設定組（MachineConfigPool）{{ mcpRows.length }}</summary>
            <V2Table :rows="mcpRows" prefix="M" row-key="key" unit="組" :export-name="`OCP節點設定組_${one.cluster}`"
                     :cols="[{ k: 'name', label: '設定組' }, { k: 'ready_t', label: '就緒／機器', mono: true }, { k: 'st', label: '狀態' }, { k: 'config', label: '目前設定', mono: true }, { k: 'src_t', label: '組成' }]" />
          </details>
        </template>
        <template v-if="api && pendRows.length">
          <b class="sub">這座的實測待確認</b>
          <V2Table :rows="pendRows" :cols="pendCols" prefix="P" row-key="key" unit="筆" :export-name="`OCP實測待確認_${one.cluster}`" empty="沒有待確認" data-testid="ocp-pending-one" />
        </template>
        <div class="bar"><input v-model="nq" class="in" type="search" placeholder="搜主機名／IP／角色／版本／狀態…" aria-label="搜尋節點"><span class="muted">{{ nodesShown.length }}／{{ one.node_count }}</span></div>
        <V2Table :rows="nodesShown" prefix="N" row-key="key" unit="台" :export-name="`OCP節點_${one.cluster}`" :empty="nq ? `找不到符合「${nq}」的節點` : '沒有節點'"
                 :cols="[{ k: 'hostname', label: '節點', link: machineLink, text: nodeText }, { k: 'ip', label: 'IP', mono: true }, { k: 'role_text', label: '角色' },
                         { k: 'purpose', label: '用途' }, { k: 'os', label: '版本（人填）' }, ...(api ? [{ k: 'm_os', label: '實測 RHCOS' }, { k: 'm_ready', label: '實測 Ready' }] : []),
                         { k: 'stage_label', label: '狀態', tone: stageTone }, { k: 'location', label: '機房' },
                         { k: 'cluster_basis', label: '叢集', text: () => one!.cluster }]">
          <template #cell-role_text="{ row }">
            <select v-if="!isViewer && row.asset_serial && editing === row.asset_serial" :value="ROLES.includes(row.role) ? row.role : ''" :disabled="saving === row.asset_serial" aria-label="改角色"
                    :title="row.role_basis === '人工指定' ? `人工指定（${row.cluster_by || '—'} ${row.cluster_at || ''}）` : `自動判斷：${row.role_basis}`"
                    @change="setRole(row, ($event.target as HTMLSelectElement).value)">
              <option value="">（自動）{{ ROLES.includes(row.role) ? '' : ' 未標示' }}</option>
              <option v-for="r in ROLES" :key="r" :value="r">{{ r }}</option>
            </select>
            <span v-else>{{ row.role_text }}</span>
            <button v-if="!isViewer && row.asset_serial && editing !== row.asset_serial" type="button" class="lb ed" data-testid="ocp-edit" @click="toggleEdit(row)">編輯</button>
            <button v-else-if="!isViewer && row.asset_serial" type="button" class="lb ed" data-testid="ocp-edit-cancel" @click="editing = ''">取消</button>
          </template>
          <template #cell-cluster_basis="{ row }">
            <select v-if="!isViewer && row.asset_serial && editing === row.asset_serial" :value="one.cluster === '未分群' ? '' : one.cluster" :disabled="saving === row.asset_serial" aria-label="改叢集"
                    :title="row.cluster_basis === '人工指定' ? `人工指定（${row.cluster_by || '—'} ${row.cluster_at || ''}）` : `自動判斷：${row.cluster_basis}`"
                    @change="moveCluster(row, ($event.target as HTMLSelectElement).value)">
              <option value="">（未分群）</option>
              <option v-for="c in data.cluster_names" :key="c" :value="c">{{ c }}</option>
            </select>
            <span v-else>{{ one.cluster }}</span>
          </template>
        </V2Table>
      </template>
    </template>
  </div>
</template>

<style scoped>
.bar { display: flex; gap: 10px; align-items: center; flex-wrap: wrap; margin: 6px 0 10px; font-size: 13px; }
.h3 { margin: 4px 0 8px; font-size: 16px; display: flex; gap: 10px; align-items: baseline; flex-wrap: wrap; }
.boxes { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 10px; margin-bottom: 10px; }
@media (max-width: 900px) { .boxes { grid-template-columns: 1fr; } }
.box { padding: 10px 12px; border: 1px solid var(--border); border-radius: var(--radius); background: var(--card); font-size: 13px; }
.box p { margin: 4px 0; }
.box.wide { grid-column: 1 / -1; }
.chip { font-size: 12px; padding: 3px 10px; border-radius: 16px; border: 1px solid var(--border-strong); background: var(--card); }
.chip.on { border-color: var(--brand); color: var(--brand-dark); background: var(--mint); }
.x { border: 0; background: none; cursor: pointer; font-family: inherit; }
.in { font-family: inherit; font-size: 13px; padding: 5px 9px; min-width: 280px; border: 1px solid var(--border-strong); border-radius: 8px; }
.lb { background: none; border: 0; color: var(--link); cursor: pointer; font-family: inherit; font-size: 13px; padding: 0; }
.mono { font-family: var(--disp); }
.ed { margin-left: 8px; }
.muted { color: var(--muted); font-size: 12px; }
.err { color: var(--bad); }
.warn { color: var(--warn-text); }
.sub { display: block; margin: 10px 0 4px; }
.more { margin: 6px 0; font-size: 13px; } .more summary { cursor: pointer; color: var(--ink-aux); }
</style>
