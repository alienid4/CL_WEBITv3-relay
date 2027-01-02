<script setup lang="ts">
// OCP 叢集 API 唯讀收集（2.113.0，U86）：節點照舊不納管，改對每座叢集的 API（6443）只做 GET。
// 設定：叢集清單（名稱、API 網址、CIA 分群名、CA PEM、啟用）、每座一把權杖（只送出、不回顯；留空＝不變）、權杖到期日、每日收集時間。
// 盤中靜默窗內按「測試連線／立即收集」由 useApi 統一跳二次確認。管理員專用（後端每支 API 都再擋）。
import { TRIGGER } from '~/types/integrations'
const { apiFetch } = useApi()
const { showToast } = useToast()
const errMsg = (e: any) => { const d = e?.data?.detail; return typeof d === 'string' ? d : d?.message ?? e?.message ?? '未知錯誤' }

interface OcpCluster { name: string; api_url: string; cia_name: string; ca_pem: string; ca_set: boolean; enabled: boolean; has_token: boolean
  token_expires: string; token_set_at: string; token_warn: string; updated_at: string; updated_by: string
  kubeadmin_removed_on?: string; kubeadmin_note?: string }
// 2.116.0（U89）OCP 版本生命週期：小版 → EOS 日期＋出處（日期空白＝待設定）；ref_* 是 EOS 對照表的參考值（只參考，不自動帶入）
interface EosRow { version: string; date: string; source: string; in_use?: boolean; ref_date?: string; ref_source?: string; isNew?: boolean }
interface OcpLatest { name: string; status: string; message: string; collected_at: string | null; ok_at: string | null; version: string
  upgrading: boolean; degraded_operators: { name: string; why: string }[]; degraded_count: number; nodes_total: number; nodes_ready: number
  nodes_at: string | null; nodes_fresh: boolean; missing: string[]; token_warn: string; configured: boolean }
interface OcpRun { id: number; started_at: string; finished_at: string | null; trigger: string; started_by: string | null; status: string; message: string
  detail: { cluster: string; status: string; message: string }[] }
interface OcpView { enabled: boolean; run_at: string; clusters: OcpCluster[]; eos?: EosRow[]; config_audit: { id: number; at: string; username: string | null; action: string }[]
  latest: { clusters: OcpLatest[]; counts: Record<string, number>; last_run: OcpRun | null; runs: OcpRun[] } }
interface Row { name: string; api_url: string; cia_name: string; ca_pem: string; enabled: boolean; token: string; clear_token: boolean; token_expires: string
  has_token: boolean; token_warn: string; showCa: boolean; isNew: boolean; kubeadmin_removed_on: string; kubeadmin_note: string }

const RUN_ST: Record<string, string> = { ok: '成功', partial: '部分成功', failed: '失敗', running: '進行中', skipped: '沒有可讀的叢集', paused: '盤中暫停' }
const STATUSES = ['正常', '過期', '失敗', '只收到一半', '沒收到', '待設定']
const TONE: Record<string, string> = { 正常: 'ok', 過期: 'stale', 失敗: 'bad', 只收到一半: 'stale', 沒收到: 'never', 待設定: 'never' }

const view = ref<OcpView | null>(null)
const err = ref('')
const busy = ref('')
const sched = reactive({ enabled: false, run_at: '18:30' })
const rows = ref<Row[]>([])
const eosRows = ref<EosRow[]>([])
const saved = ref('')
const tests = ref<Record<string, { ok: boolean; message: string; warning?: string }>>({})
const openRun = ref<OcpRun | null>(null)
const snapshot = () => JSON.stringify({ sched, rows: rows.value.map(r => ({ ...r, showCa: false })), eos: eosRows.value })
const dirty = computed(() => saved.value !== '' && snapshot() !== saved.value)

function fill(v: OcpView) {
  view.value = v
  Object.assign(sched, { enabled: v.enabled, run_at: v.run_at })
  rows.value = v.clusters.map(c => ({ name: c.name, api_url: c.api_url, cia_name: c.cia_name, ca_pem: c.ca_pem, enabled: c.enabled, token: '', clear_token: false,
    token_expires: c.token_expires, has_token: c.has_token, token_warn: c.token_warn, showCa: false, isNew: false,
    kubeadmin_removed_on: c.kubeadmin_removed_on ?? '', kubeadmin_note: c.kubeadmin_note ?? '' }))
  eosRows.value = (v.eos ?? []).map(e => ({ ...e }))
  saved.value = snapshot()
}
async function load() {
  err.value = ''
  try { fill(await apiFetch<OcpView>('/api/integrations/ocp')) } catch (e: any) { err.value = `OCP 叢集 API 設定載入失敗：${errMsg(e)}` }
}
onMounted(load)

function addRow() {
  rows.value.push({ name: '', api_url: '', cia_name: '', ca_pem: '', enabled: true, token: '', clear_token: false,
    token_expires: '', has_token: false, token_warn: '', showCa: true, isNew: true, kubeadmin_removed_on: '', kubeadmin_note: '' })
}
function addEos() { eosRows.value.push({ version: '', date: '', source: '', isNew: true }) }
function removeRow(i: number) { rows.value.splice(i, 1) }

async function save() {
  busy.value = 'save'
  try {
    const body = { enabled: sched.enabled, run_at: sched.run_at, clusters: rows.value.map(r => ({
      name: r.name.trim(), api_url: r.api_url.trim(), cia_name: r.cia_name.trim(), ca_pem: r.ca_pem, enabled: r.enabled,
      token_expires: r.token_expires || '', clear_token: r.clear_token, kubeadmin_removed_on: r.kubeadmin_removed_on || '', kubeadmin_note: r.kubeadmin_note.trim(),
      ...(r.token.trim() ? { token: r.token.trim() } : {}) })),
      eos: eosRows.value.filter(e => e.version.trim()).map(e => ({ version: e.version.trim(), date: e.date || '', source: e.source.trim() })) }
    fill(await apiFetch<OcpView>('/api/integrations/ocp', { method: 'PUT', body }))
    showToast('已儲存設定', 'success')
  } catch (e: any) { showToast(`儲存失敗：${errMsg(e)}`, 'error') } finally { busy.value = '' }
}
async function test(name: string) {
  busy.value = 'test:' + name
  try { tests.value = { ...tests.value, [name]: await apiFetch<{ ok: boolean; message: string; warning?: string }>('/api/integrations/ocp/test', { method: 'POST', body: { name } }) } }
  catch (e: any) { tests.value = { ...tests.value, [name]: { ok: false, message: errMsg(e) } } } finally { busy.value = '' }
}
async function runNow() {
  busy.value = 'run'
  try {
    const r = await apiFetch<{ status: string; message: string; refused?: boolean; reason?: string }>('/api/integrations/ocp/run', { method: 'POST' })
    showToast(r.refused ? (r.reason ?? '未執行') : r.message, r.status === 'ok' ? 'success' : r.status === 'failed' ? 'error' : 'warn', 8000)
    await load()
  } catch (e: any) { showToast(`收集沒有完成：${errMsg(e)}`, 'error') } finally { busy.value = '' }
}

const counts = computed(() => view.value?.latest.counts ?? {})
const statusRows = computed(() => (view.value?.latest.clusters ?? []).map((c, i) => ({ ...c, __no: i + 1,
  ready: c.nodes_total ? `${c.nodes_ready}／${c.nodes_total}` : '—', upg: c.upgrading ? '升級中' : '',
  nodes_when: c.nodes_at ? c.nodes_at + (c.nodes_fresh ? '' : '（舊資料）') : '—',
  deg: c.degraded_count ? `${c.degraded_count}（${c.degraded_operators.map(d => d.name).join('、')}）` : '0' })))
const statusCols = [
  { k: 'name', label: '叢集' }, { k: 'status', label: '狀態' }, { k: 'version', label: '版本', mono: true }, { k: 'upg', label: '升級' },
  { k: 'ready', label: 'Ready／節點', mono: true }, { k: 'nodes_when', label: '節點資料時間', mono: true }, { k: 'deg', label: '異常元件' }, { k: 'collected_at', label: '上次收集', mono: true },
  { k: 'token_warn', label: '權杖' }, { k: 'message', label: '說明' },
]
const runRows = computed(() => (view.value?.latest.runs ?? []).map(r => ({ ...r, st: RUN_ST[r.status] ?? r.status, trig: TRIGGER[r.trigger] ?? r.trigger })))
const runCols = [{ k: 'started_at', label: '開始時間', mono: true }, { k: 'trig', label: '觸發' }, { k: 'st', label: '結果' }, { k: 'started_by', label: '操作者' }, { k: 'message', label: '說明' }]
function show(r: OcpRun) { openRun.value = openRun.value?.id === r.id ? null : r }
// kubeadmin 證明日期不可是未來（後端同樣擋）
const todayStr = (() => { const d = new Date(); return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}` })()
</script>

<template>
  <div class="box">
    <div class="hd">
      <b class="t">OCP 叢集 API</b><span class="chip">未實機驗證</span>
      <InfoNote>節點照舊不納管（不 SSH、不建帳號、不 oc debug）。系統只對每座叢集的 API（https://api.&lt;叢集&gt;:6443）做 GET：節點清單、叢集版本、叢集元件狀態，以及叢集層盤點九項（使用者、群組、登入來源、角色、叢集層綁定、命名空間層綁定、SCC、已裝 Operator、節點設定組；不讀 identities，使用者本身已帶登入來源）；結果並列在「3.2 架構圖 › OCP」與「3-7 帳號盤點 › OCP」，不蓋掉 CIA 人填的欄位。權杖請 OCP 管理員建唯讀 ServiceAccount＋自訂 ClusterRole webit3scan-readonly（只給上述資源的 get／list，不含 secrets、pods、deployments、daemonsets、cronjobs、machineconfigs、routes；不要用內建 cluster-reader），用有期限的權杖。某一項權限沒給＝那座「只收到一半」，會寫缺哪項、影響哪幾項。</InfoNote>
    </div>
    <p v-if="err" class="err">{{ err }}</p>

    <div v-if="view" class="status" data-test="ocp-counts">
      <span v-for="s in STATUSES" :key="s" class="lamp" :class="TONE[s]">● {{ s }} {{ counts[s] ?? 0 }}</span>
      <InfoNote>正常＝最近一次三項都讀到；只收到一半＝有讀到但缺節點／版本／元件其中幾項（缺的沿用上次）；失敗＝最近一次什麼都沒讀到（保留上次資料）；過期＝節點清單超過 26 小時沒更新、或超過 48 小時沒有三項都讀到；沒收到＝設好了但還沒收過；待設定＝沒有網址或權杖、或已停用。</InfoNote>
    </div>

    <dl class="kv">
      <dt>每日收集</dt><dd><label class="chk"><input v-model="sched.enabled" type="checkbox" aria-label="啟用每日收集"> 啟用，每天 <input v-model="sched.run_at" type="time" class="in xs" aria-label="收集時間"></label>
        <InfoNote>預設關。時間不可落在盤中靜默時段；當天跑過（含手動）就不再跑。每次請求連線 5 秒、讀取 20 秒逾時，每座整輪最多 120 秒（節點、版本、元件），叢集層盤點另有 180 秒、依優先順序讀，時間到或超過筆數／大小上限的項目記「只收到一半」並寫原因；單一回應最多 64MB；同一座連續兩次連不上、或權杖被拒（401／403）就停這座，其他叢集照跑。</InfoNote></dd>
    </dl>

    <b class="sub">叢集</b>
    <div v-for="(r, i) in rows" :key="i" class="cl" :data-test="`ocp-row-${i}`">
      <div class="line">
        <input v-model="r.name" class="in s" placeholder="叢集名（例 demo-ocp-a）" aria-label="叢集名" :readonly="!r.isNew">
        <input v-model="r.api_url" class="in" placeholder="https://api.demo-ocp-a.example.local:6443" aria-label="API 網址">
        <label class="chk"><input v-model="r.enabled" type="checkbox" aria-label="啟用"> 啟用</label>
        <button type="button" class="mini" :disabled="!!busy || r.isNew" @click="test(r.name)">{{ busy === 'test:' + r.name ? '測試中…' : '測試連線' }}</button>
        <button type="button" class="mini" @click="removeRow(i)">移除</button>
      </div>
      <div class="line">
        <input v-model="r.cia_name" class="in s" placeholder="CIA 分群名（同叢集名免填）" aria-label="CIA 分群名">
        <input v-model="r.token" class="in" type="password" autocomplete="new-password" :disabled="r.clear_token"
               :placeholder="r.has_token ? '已設定（留空＝不變）' : '權杖（未設定）'" aria-label="權杖">
        <input v-model="r.token_expires" class="in xs2" type="date" aria-label="權杖到期日">
        <label v-if="r.has_token" class="chk"><input v-model="r.clear_token" type="checkbox" aria-label="作廢權杖"> 作廢權杖</label>
        <span v-if="r.token_warn" class="warn" data-test="token-warn">{{ r.token_warn }}</span>
        <button type="button" class="lb" @click="r.showCa = !r.showCa">{{ r.ca_pem.trim() ? 'CA 已貼' : 'CA 未貼' }} {{ r.showCa ? '▴' : '▾' }}</button>
      </div>
      <textarea v-if="r.showCa" v-model="r.ca_pem" class="in ta" rows="4" placeholder="-----BEGIN CERTIFICATE-----" aria-label="CA 憑證（PEM）" />
      <div class="line">
        <span class="muted">kubeadmin 移除證明</span>
        <input v-model="r.kubeadmin_removed_on" class="in xs2" type="date" :max="todayStr" aria-label="kubeadmin 移除證明日期">
        <input v-model="r.kubeadmin_note" class="in s" placeholder="依據（必填，例 文件編號）" aria-label="kubeadmin 證明說明" maxlength="100"
               :required="!!r.kubeadmin_removed_on">
        <span v-if="r.kubeadmin_removed_on && !r.kubeadmin_note.trim()" class="warn" data-test="ka-note-need">要填依據</span>
        <InfoNote>管理員聲明，不蓋掉 API 看到的跡象：API 看得到其他登入來源時顯示「管理員聲明已移除（日期，未經 API 驗證）」；看不到其他登入來源時顯示「矛盾，待確認」。依據必填、日期不可是未來。</InfoNote>
      </div>
      <span v-if="tests[r.name]" :class="tests[r.name].ok ? 'ok' : 'err'" data-test="test-result">{{ tests[r.name].ok ? '連線成功：' : '連線失敗：' }}{{ tests[r.name].message }}</span>
      <span v-if="tests[r.name]?.warning" class="warn">⚠ {{ tests[r.name].warning }}</span>
    </div>
    <div class="acts">
      <button type="button" class="btn" @click="addRow">＋ 新增叢集</button>
      <InfoNote>叢集名用英文小寫；CIA 登記的分群名不一樣時填「CIA 分群名」（例 CIA 寫成別的名字）。API 網址只收 https://，只填到主機與埠。CA 貼 PEM 全文：貼了就只信這張；沒貼用系統信任清單；沒有略過驗證的選項。權杖只送出不回顯，留空＝不變；改了叢集名等於新的一座，權杖要重貼。到期日填了，到期前 14 天會提醒。移除叢集後那座不再顯示、不計數（舊資料列留在資料庫備查）。一個 CIA 分群只能對一座叢集。網址不可指向 link-local（169.254.x、fe80::）或 multicast；不走系統代理。</InfoNote>
    </div>
    <b class="sub">OCP 版本 EOS
      <InfoNote>叢集生命週期依 API 實測版本的小版（例 4.16.21 → 4.16）對這張表；沒登記的小版顯示「待設定」，不自己猜。日期請照紅帽 OpenShift 生命週期頁（維護支援結束日），出處必填。日期留空＝刪掉這列（回到待設定）。「EOS 表參考」是既有 EOS 對照表的值，只供參考、不會自動帶入。</InfoNote></b>
    <div v-for="(e, i) in eosRows" :key="i" class="line" :data-test="`eos-row-${i}`">
      <input v-model="e.version" class="in xs" placeholder="4.16" aria-label="OCP 小版" :readonly="!e.isNew">
      <input v-model="e.date" class="in xs2" type="date" aria-label="EOS 日期">
      <input v-model="e.source" class="in" placeholder="出處（紅帽生命週期頁網址或文件）" aria-label="EOS 出處" maxlength="300">
      <span v-if="e.in_use" class="chip">使用中</span>
      <span v-if="e.ref_date" class="muted">EOS 表參考 {{ e.ref_date }}</span>
    </div>
    <div class="acts"><button type="button" class="btn" @click="addEos">＋ 新增版本</button></div>
    <div class="acts">
      <button type="button" class="btn" :disabled="!!busy" @click="save">{{ busy === 'save' ? '儲存中…' : '儲存設定' }}</button>
      <button type="button" class="btn pri" :disabled="!!busy" @click="runNow">{{ busy === 'run' ? '收集中…' : '立即收集' }}</button>
      <InfoNote>測試連線只讀叢集版本與節點第一頁，不寫資料；測試與立即收集用的是已儲存的設定。</InfoNote>
      <span v-if="dirty" class="warn" data-test="dirty">有未儲存的變更</span>
    </div>

    <b class="sub">各叢集狀態</b>
    <V2Table :rows="statusRows" :cols="statusCols" prefix="C" row-key="name" unit="座" export-name="OCP叢集API狀態" empty="還沒有設定叢集" />
    <NuxtLink class="lk" to="/v2/arch?tab=ocpdetail">到 3.2 OCP 逐台明細看節點與待確認 ›</NuxtLink>

    <b class="sub">收集紀錄</b>
    <V2Table :rows="runRows" :cols="runCols" prefix="R" export-name="OCP叢集API收集紀錄" empty="還沒有收集紀錄" />
    <div v-if="runRows.length" class="pick"><span class="muted">看某一次的明細：</span>
      <button v-for="r in runRows.slice(0, 8)" :key="r.id" type="button" class="mini" :class="{ on: openRun?.id === r.id }" @click="show(r)">R{{ r.id }} {{ r.started_at.slice(5, 16) }}（{{ r.st }}）</button>
    </div>
    <div v-if="openRun" class="detail" data-test="run-detail">
      <b>R{{ openRun.id }} {{ openRun.started_at }}：{{ openRun.message || '—' }}</b>
      <ol v-if="openRun.detail?.length"><li v-for="(d, i) in openRun.detail" :key="i">{{ d.cluster }}：{{ d.status }}・{{ d.message }}</li></ol>
    </div>

    <details v-if="view?.config_audit?.length" class="more">
      <summary>設定異動紀錄（{{ view.config_audit.length }}）</summary>
      <ol><li v-for="a in view.config_audit" :key="a.id"><span class="mono">{{ a.at }}</span> {{ a.username || '—' }}：{{ a.action }}</li></ol>
    </details>
  </div>
</template>

<style scoped>
.box { display: flex; flex-direction: column; gap: 12px; }
.hd { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
.t { font-size: 16px; }
.chip { font-size: 12px; font-weight: 700; padding: 1px 9px; border-radius: 10px; background: var(--warn-soft); color: var(--warn-text); box-shadow: inset 0 0 0 1px var(--warn); }
.status { display: flex; gap: 12px; align-items: center; flex-wrap: wrap; font-size: 13px; }
.lamp { font-weight: 700; }
.lamp.ok { color: var(--st-online); } .lamp.stale { color: var(--warn-text); } .lamp.bad { color: var(--bad); } .lamp.never { color: var(--st-unknown); }
.kv { display: grid; grid-template-columns: 110px minmax(0, 1fr); gap: 8px 12px; margin: 0; align-items: center; font-size: 14px; }
.kv dt { color: var(--ink-aux); } .kv dd { margin: 0; }
.cl { display: flex; flex-direction: column; gap: 6px; padding: 10px 12px; border: 1px solid var(--border); border-radius: 10px; background: var(--card); }
.line { display: flex; gap: 8px; align-items: center; flex-wrap: wrap; }
.in { font-family: inherit; font-size: 13.5px; padding: 5px 10px; border: 1px solid var(--border-strong); border-radius: 8px; width: min(420px, 100%); background: var(--card); color: var(--ink); }
.in.ta { font-family: var(--mono, monospace); resize: vertical; width: 100%; }
.in.s { width: 220px; } .in.xs { width: 110px; } .in.xs2 { width: 150px; }
.mono { font-family: var(--mono, monospace); }
.chk { display: inline-flex; align-items: center; gap: 6px; font-size: 13px; }
.acts { display: flex; gap: 8px; align-items: center; flex-wrap: wrap; }
.btn { border: 1px solid var(--border-strong); background: var(--card); color: var(--ink); border-radius: 8px; padding: 6px 14px; font-size: 13.5px; font-family: inherit; cursor: pointer; }
.btn.pri { background: var(--brand); border-color: var(--brand); color: var(--type-on); }
.btn:disabled { opacity: .6; cursor: default; }
.lk { color: var(--brand); font-size: 13px; text-decoration: none; }
.lb { background: none; border: 0; color: var(--link); cursor: pointer; font-family: inherit; font-size: 13px; padding: 0; }
.sub { margin-top: 6px; }
.ok { color: var(--good); } .err { color: var(--bad); } .warn { color: var(--warn-text); font-size: 13px; }
.muted { color: var(--muted); font-size: 13px; }
.pick { display: flex; gap: 6px; flex-wrap: wrap; align-items: center; }
.mini { font-family: inherit; font-size: 12px; padding: 2px 8px; border-radius: 6px; border: 1px solid var(--border-strong); background: var(--card); color: var(--ink); cursor: pointer; }
.mini.on { background: var(--mint); border-color: var(--brand); }
.detail { background: var(--sub); border: 1px solid var(--border); border-radius: 10px; padding: 10px 14px; font-size: 13px; }
.detail ol, .more ol { margin: 6px 0 0; padding-left: 20px; line-height: 1.7; font-size: 13px; }
.more summary { cursor: pointer; font-size: 13px; color: var(--ink-aux); }
</style>
