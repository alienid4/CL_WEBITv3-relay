<script setup lang="ts">
// 6.2 設備收集「VIOS」頁籤（G3 線 B，2026-12-10）：每台 VIOS 的 NPIV（虛擬 FC → 實體 FC 埠 → client 分區）與 vSCSI 對應。
// API：GET /api/vios/hosts、GET /api/vios/hosts/{ip}、GET /api/vios/hosts/{ip}/raw、POST /api/vios/collect（管理員；後端 ADMIN_WRITE＋盤中確認）。
// 兩條路進同一份資料：線上收集（唯讀 view 帳號，只跑唯讀白名單）；進不去的走「資料匯入」頁 VIOS 那一列（本頁不放匯入按鈕）。
// 明細在網址：?tab=vios&vd=<VIOS IP>、&rc=<連線狀況>（U121）。
// U121（2026-12-17）：測連線＋連線狀況欄、收集中顯示已等幾秒、失敗字樣跟其他頁籤同一套分類、一批有失敗不跳綠色。
import { useReachTargets } from '~/composables/useReachTargets'
import { batchSummary, byReach, failText, reachText, reachTone, waitText } from '~/utils/deviceReach'
import { useElapsed } from '~/composables/useElapsed'
import DeviceReachBar from './DeviceReachBar.vue'
import DeviceFail from './DeviceFail.vue'
import { useDeviceScope } from '~/composables/useDeviceScope'
import { uncollectedOnly } from '~/utils/deviceScope'
import DeviceUncollectedChip from './DeviceUncollectedChip.vue'
const { apiFetch } = useApi()
const { showToast } = useToast()
const route = useRoute()
const { isAdmin } = useAuth()
const errMsg = (e: any) => { const d = e?.data?.detail; return typeof d === 'string' ? d : d?.message ?? e?.message ?? '未知錯誤' }
const MAP_KEYS: Record<string, string> = { lsmap_npiv: 'NPIV 對應', lsmap_vscsi: 'vSCSI 對應', lsnports: 'FC 埠' }
const STALE_DAYS = 14

// U139：6.2 三層範圍（後端沒回 layers＝開關關＝ds.layered 為 false，下面每一處都退回改前的樣子）
const ds = useDeviceScope('vios')
const items = ref<any[]>([])
const total = ref(0)
const done = ref(0)
const loading = ref(true)
const err = ref('')
const limit = ref<number | null>(null)          // 連上上限秒數（後端常數帶來）
const port = ref<number | null>(null)
const begin = useLatest()
async function load() {
  const isLatest = begin()
  loading.value = true
  try {
    const r = await apiFetch<any>('/api/vios/hosts')
    if (!isLatest()) return
    items.value = r.items ?? []; total.value = r.total; done.value = r.collected; err.value = ''; ds.ingest(r)
    limit.value = r.connect_timeout_s ?? null; port.value = r.port ?? null
  } catch (e: any) { if (isLatest()) err.value = `VIOS 清單載入失敗：${errMsg(e)}` } finally { if (isLatest()) loading.value = false }
}
ds.setReload(load)
onMounted(load)

// ---- 憑證（已存 storage 憑證或當場輸入、不留存）＋收集 ----
const storageCreds = ref<any[]>([])
async function loadCreds() {
  try { storageCreds.value = (await apiFetch<any[]>('/api/credentials')).filter((c: any) => c.kind === 'storage') }
  catch (e) { storageCreds.value = []; console.warn('收集憑證清單載不到，只剩當場輸入（不擋收集）', e) }
}
onMounted(() => { if (isAdmin.value) loadCreds() })
const credOpen = ref(false)
const cCred = ref('')
const cUser = ref('')
const cPass = ref('')
const cTargets = ref<string[]>([])
const manualIp = ref('')
const running = ref(false)
const el = useElapsed()
const prog = ref({ done: 0, total: 0, cur: '' })
const rowStatus = ref<Record<string, string>>({})
const picked = ref<Record<string, boolean>>({})
const un = computed(() => route.query.un === '1')    // X13：只看未收集
watch([() => ds.sc, un], () => { picked.value = {} })      // 換範圍／篩選＝勾選清掉（看不到的列不會被偷偷送出去）
function ask(ip: string) { cTargets.value = [ip]; credOpen.value = true }
function askManual() {
  const ip = manualIp.value.trim()
  if (!ip) { showToast('先輸入 VIOS 的 IP', 'warn'); return }
  ask(ip)
}
function cancelCred() { credOpen.value = false; cPass.value = '' }
async function runCollect() {
  if (!cCred.value && (!cUser.value || !cPass.value)) { showToast('帳號、密碼都要填，或改選一組已設定的憑證', 'warn'); return }
  credOpen.value = false; running.value = true
  prog.value = { done: 0, total: cTargets.value.length, cur: '' }
  let nOk = 0; let nFail = 0
  for (const ip of cTargets.value) {
    prog.value.cur = ip; rowStatus.value = { ...rowStatus.value, [ip]: 'running' }; el.start()
    try {
      const r = await apiFetch<any>('/api/vios/collect', { method: 'POST', body: cCred.value ? { ip, credential: cCred.value } : { ip, username: cUser.value, password: cPass.value } })
      rowStatus.value = { ...rowStatus.value, [ip]: `ok:NPIV ${r.npiv_count ?? '—'}／vSCSI ${r.vscsi_count ?? '—'}` }; nOk++
    } catch (e: any) { rowStatus.value = { ...rowStatus.value, [ip]: `err:${errMsg(e)}` }; nFail++ }
    prog.value.done++
  }
  el.stop(); cPass.value = ''; running.value = false; manualIp.value = ''      // 收完即清
  await load()
  const sum = batchSummary(nOk, nFail); showToast(sum.text, sum.tone, nFail ? 12000 : 4000)   // 有失敗不跳綠色「收集完成」
}
// 失敗訊息：剛按的優先；沒按過就看清單上這台的「最近一次失敗」
const failMsg = (r: any) => { const s = rowStatus.value[r.ip] || ''; return s.startsWith('err') ? s.slice(4) : (!s && r.last_failed ? String(r.last_message || r.kind_label || '') : '') }

const ageDays = (t?: string) => (t ? (Date.now() - new Date(t.replace(' ', 'T')).getTime()) / 86400000 : null)
// 某段這次沒收到：以前收過＝數字是保留下來的上次列數（標「沿用上次（時間）」）；從沒收過＝沒有資料（數字是「—」）
const t16 = (t?: string) => (t ? String(t).slice(0, 16) : '')
const carriedText = (k: string, carried: Record<string, string | null> | undefined) =>
  carried && k in carried ? `${MAP_KEYS[k]}沿用上次（${t16(carried[k] ?? '') || '時間不明'}）` : `${MAP_KEYS[k]}沒有資料`
const missingMaps = (r: any) => (r.missing ?? []).filter((k: string) => k in MAP_KEYS).map((k: string) => carriedText(k, r.carried))
function stText(r: any) {
  const s = rowStatus.value[r.ip] || ''
  if (s === 'running') return '收集中…'
  if (s.startsWith('ok')) return `剛收到 ${s.slice(3)}`
  if (s.startsWith('err')) return `失敗：${failText(s.slice(4))}`
  if (r.last_failed) return `失敗：${failText(r.last_message, r.kind_label)}`
  if (!r.collected) return '沒收到'
  const miss = missingMaps(r)
  if (miss.length) return `只收到一半（${miss.join('、')}）`
  const a = ageDays(r.collected_at)
  return a !== null && a > STALE_DAYS ? '過期' : '正常'
}
const tone = (r: any) => (r.st.startsWith('失敗') || r.st === '沒收到' ? 'bad' : r.st.startsWith('只收到') || r.st === '過期' ? 'test' : r.st === '正常' || r.st.startsWith('剛收到') ? 'dr' : '')
const SRC: Record<string, string> = { online: '線上收集', offline: '離線匯入' }
const rc = computed(() => (typeof route.query.rc === 'string' ? route.query.rc : ''))
const allRows = computed(() => uncollectedOnly(ds.pick(items.value).map((c: any, i: number) => ({ ...c, __no: i + 1 })), un.value))
const rows = computed(() => byReach(allRows.value, rc.value).map((c: any) => ({ ...c, st: stText(c), src: SRC[c.source] ?? '—', reach: reachText(c) })))
const { tbl, pickedIps, reachTargets } = useReachTargets(picked, rows)     // 只送清單上看得到的
const u = (extra: Record<string, string | undefined> = {}) => ({ path: '/v2/collect', query: Object.fromEntries(Object.entries({ tab: 'vios', sc: typeof route.query.sc === 'string' ? route.query.sc : undefined, un: un.value ? '1' : undefined, ...extra }).filter(([, v]) => v)) })

// ---- 單台明細 ----
const vd = computed(() => (typeof route.query.vd === 'string' ? route.query.vd : ''))
const det = ref<any>(null)
const detErr = ref('')
const raw = ref('')
const beginDet = useLatest()
watch(vd, async (ip) => {
  const isLatest = beginDet()
  det.value = null; detErr.value = ''; raw.value = ''
  if (!ip) return
  try { const r = await apiFetch<any>(`/api/vios/hosts/${encodeURIComponent(ip)}`); if (isLatest()) det.value = r } catch (e: any) { if (isLatest()) detErr.value = `明細載入失敗：${errMsg(e)}` }
}, { immediate: true })
async function loadRaw() {
  try { raw.value = (await apiFetch<any>(`/api/vios/hosts/${encodeURIComponent(vd.value)}/raw`)).text } catch (e: any) { showToast(`原始輸出載入失敗：${errMsg(e)}`, 'error') }
}
const detName = computed(() => det.value?.vios_name || items.value.find((x: any) => x.ip === vd.value)?.name || vd.value)
const detMiss = computed(() => (det.value?.data?.missing ?? []).filter((k: string) => k in MAP_KEYS)
  .map((k: string) => carriedText(k, det.value?.data?.carried)))
const detFailed = computed(() => Object.entries(det.value?.data?.failed ?? {}).map(([k, v]) => `${MAP_KEYS[k] ?? k}：${v}`))
const nz = (v: any) => (v === null || v === undefined || v === '' ? '—' : v)
const npivRows = computed(() => (det.value?.npiv ?? []).map((x: any, i: number) => ({ ...x, __no: i + 1, client: nz(x.client_name), fab: x.fabric === null ? '—' : x.fabric ? '有' : '無' })))
const vscsiRows = computed(() => (det.value?.vscsi ?? []).map((x: any, i: number) => ({ ...x, __no: i + 1, rk: `${x.vhost}|${x.vtd}` })))
const unmapped = computed<string[]>(() => det.value?.unmapped_vhosts ?? [])
const portRows = computed(() => (det.value?.ports ?? []).map((x: any, i: number) => ({ ...x, __no: i + 1, fab: x.fabric ? '有' : '無' })))
</script>

<template>
  <div>
    <p v-if="running" class="warn" data-test="running">收集中… {{ prog.done }}/{{ prog.total }}　目前：{{ prog.cur }}・{{ waitText(el.sec.value, limit) }}</p>
    <template v-if="vd">
      <div class="bar"><NuxtLink :to="u()">‹ 返回</NuxtLink><b>{{ detName }}</b><span class="mono muted">{{ vd }}</span>
        <span v-if="det" class="muted">VIOS {{ det.ioslevel || '—' }}・{{ SRC[det.source] ?? '—' }}・{{ det.collected_at }}（{{ det.collected_by || '—' }}）</span></div>
      <p v-if="detErr" class="err">{{ detErr }}</p>
      <p v-else-if="!det" class="muted">載入中…</p>
      <template v-else>
        <p v-if="detMiss.length" class="warn" data-test="vios-partial">只收到一半：{{ detMiss.join('、') }}</p>
        <p v-if="det.last_kind && det.last_attempt_at && det.last_attempt_at > det.collected_at" class="err" data-test="vios-last-fail">
          最近一次 {{ t16(det.last_attempt_at) }} 收集失敗：{{ det.last_message || '原因見收集紀錄' }}（下面是 {{ t16(det.collected_at) }} 收到的資料）</p>
        <h3 class="h3">NPIV 對應 <InfoNote>虛擬 FC（vfchost）→ VIOS 實體 FC 埠（fcsN）→ client 分區。fabric＝該實體埠接上支援 NPIV 的交換器；「—」＝未取得，不是沒有。
          client WWPN 不在 VIOS 指令輸出裡，由 HMC 虛擬 FC 收集補上後才顯示。</InfoNote></h3>
        <V2Table :rows="npivRows" :search="true" prefix="N" row-key="vfchost" unit="個" :export-name="`VIOS_${vd}_NPIV`" empty="這台沒有 NPIV 對應"
                 :cols="[{ k: 'vfchost', label: 'vfchost' }, { k: 'client', label: 'client 分區' }, { k: 'client_id', label: '分區 ID', mono: true },
                         { k: 'status', label: '狀態', tone: (r: any) => (r.status === 'LOGGED_IN' ? 'dr' : 'test') }, { k: 'fc_name', label: '實體 FC 埠' },
                         { k: 'fab', label: 'fabric' }, { k: 'vfc_client_name', label: 'client 端 FC' }, { k: 'ports_logged_in', label: '登入埠數', mono: true },
                         { k: 'fc_physloc', label: '實體埠位置', mono: true }]" />
        <h3 class="h3">vSCSI 對應 <InfoNote>vhost → VTD → 後端裝置（hdisk／LV／光碟）。後端是 FC LUN 時，目標 WWPN 與 LUN ID 取自位置碼。</InfoNote></h3>
        <V2Table :rows="vscsiRows" :search="true" prefix="S" row-key="rk" unit="筆" :export-name="`VIOS_${vd}_vSCSI`" empty="這台沒有 vSCSI 對應"
                 :cols="[{ k: 'vhost', label: 'vhost' }, { k: 'client_id', label: '分區 ID', mono: true }, { k: 'vtd', label: 'VTD' },
                         { k: 'backing_device', label: '後端裝置' }, { k: 'status', label: '狀態' }, { k: 'target_wwpn', label: '目標 WWPN', mono: true },
                         { k: 'lun_id', label: 'LUN ID', mono: true }, { k: 'mirrored', label: '鏡像' }]" />
        <p v-if="unmapped.length" class="muted" data-test="vios-unmapped">沒有對應的 vhost {{ unmapped.length }} 個：{{ unmapped.join('、') }}</p>
        <h3 class="h3">實體 FC 埠</h3>
        <V2Table :rows="portRows" prefix="P" row-key="port_name" unit="埠" :export-name="`VIOS_${vd}_FC埠`" empty="沒有 lsnports 資料"
                 :cols="[{ k: 'port_name', label: '埠' }, { k: 'fab', label: 'fabric' }, { k: 'swwpns', label: '支援 WWPN', mono: true },
                         { k: 'awwpns', label: '可用 WWPN', mono: true }, { k: 'tports', label: 'tports', mono: true }, { k: 'aports', label: 'aports', mono: true },
                         { k: 'physloc', label: '位置', mono: true }]" />
        <details v-if="isAdmin || detFailed.length" class="more" @toggle="(e: any) => { if (isAdmin && e.target.open && !raw) loadRaw() }">
          <summary>更多：<template v-if="isAdmin">原始輸出</template><template v-if="detFailed.length">・沒收到的指令 {{ detFailed.length }}</template></summary>
          <ul v-if="detFailed.length" class="fail"><li v-for="f in detFailed" :key="f">{{ f }}</li></ul>
          <pre v-if="isAdmin" class="raw">{{ raw || '載入中…' }}</pre>
        </details>
      </template>
    </template>
    <template v-else>
      <V2DeviceScopeBar :ds="ds" />
      <div class="bar">
        <span v-if="!ds.layered">已收集 <b class="mono">{{ done }}</b>／共 <b class="mono">{{ total }}</b> 台</span>
        <InfoNote>收 VIOS 的 NPIV（虛擬 FC → 實體 FC 埠 → client 分區）與 vSCSI 對應。用 VIOS 唯讀帳號（padmin 建的 view 群組），
          只跑唯讀指令（ioslevel／lsmap／lsnports／lsdev），不改 VIOS 任何設定；帳密可選已存的儲存設備憑證，或當場輸入、收完即清。
          帳號權限不足或進不去：請 VIOS 管理者照「資料匯入」頁 VIOS 那一列的指令跑，存成文字檔後在那裡上傳，結果跟線上收集同一張表。</InfoNote>
        <NuxtLink class="lb" to="/v2/settings?st=import&src=vios">資料匯入 ›</NuxtLink>
        <DeviceUncollectedChip />
        <template v-if="isAdmin">
          <input v-model="manualIp" class="in" placeholder="VIOS 管理 IP" aria-label="VIOS 管理 IP" @keyup.enter="askManual">
          <button type="button" class="btn2" :disabled="running" @click="askManual">收集此 IP</button>
        </template>
        <span v-else class="muted" data-test="admin-only">收集限管理員</span>
        <V2DeviceScopeBatch :ds="ds" :rows="rows" :picked="picked" />
        <DeviceReachBar kind="vios" :targets="reachTargets" :picked="!!pickedIps.length" :rows="allRows" :limit="limit" :port="port" :scoped="ds.layered" @done="load" />
      </div>
      <p v-if="err" class="err">{{ err }}</p>
      <p v-else-if="loading && !items.length" class="muted">載入中…</p>
      <V2Table v-else v-model:selected="picked" ref="tbl" prune-hidden :selectable="isAdmin" :rows="rows" :search="true" prefix="V" row-key="ip" unit="台" :export-name="ds.fileName(un ? 'VIOS 未收集' : 'VIOS 對應')" :empty="un ? '這個範圍沒有未收集的 VIOS' : '還沒有 VIOS——用上面輸入 IP 收集，或到資料匯入頁上傳離線檔'"
               :row-class="ds.rowClass" :export-cols="ds.exportCols"
               :cols="[{ k: 'name', label: 'VIOS' }, { k: 'ip', label: 'IP', mono: true }, ...ds.cols, { k: 'ioslevel', label: '版本' },
                       { k: 'st', label: '狀態', w: 120, tone }, { k: 'reach', label: '連線狀況', tone: reachTone },
                       { k: 'npiv_count', label: 'NPIV', mono: true, link: (r: any) => (r.collected ? u({ vd: r.ip }) : null) },
                       { k: 'vscsi_count', label: 'vSCSI', mono: true, link: (r: any) => (r.collected ? u({ vd: r.ip }) : null) },
                       { k: 'port_count', label: 'FC 埠', mono: true, link: (r: any) => (r.collected ? u({ vd: r.ip }) : null) }, { k: 'src', label: '來源' },
                       { k: 'collected_at', label: '上次收集', mono: true }, { k: 'act', label: '操作', w: 150 }]">
        <template #cell-scope_text="{ row }"><V2DeviceScopeCell :ds="ds" :row="row" /></template>
        <template #cell-st="{ row }">
          <span v-if="!failMsg(row) || rowStatus[row.ip] === 'running'">{{ row.st }}</span>
          <DeviceFail prefix v-else :msg="failMsg(row)" :kind-label="rowStatus[row.ip] ? null : row.kind_label" :at="rowStatus[row.ip] ? null : row.last_attempt_at" />
        </template>
        <template #cell-act="{ row }">
          <span class="nw">
          <button v-if="isAdmin" type="button" class="lb" :disabled="running || rowStatus[row.ip] === 'running'" @click="ask(row.ip)">收集</button>
          <NuxtLink v-if="row.collected" :to="u({ vd: row.ip })" class="lb">明細</NuxtLink>
          </span>
        </template>
      </V2Table>
    </template>

    <V2DeviceScopeHost :ds="ds" />
    <div v-if="credOpen" class="mask" @click="cancelCred" />
    <div v-if="credOpen" class="modal" role="dialog" aria-label="登入 VIOS">
      <h3 class="h3">登入 VIOS（{{ cTargets.join('、') }}）</h3>
      <p class="muted">帳密只用這一次、收完即清，不會存起來。</p>
      <label>憑證
        <select v-model="cCred" class="in" aria-label="憑證">
          <option value="">當場輸入（不留存）</option>
          <option v-for="c in storageCreds" :key="c.name" :value="c.name">{{ c.name }}（{{ c.username }}）</option>
        </select></label>
      <label>帳號<input v-model="cUser" class="in" autocomplete="off" :disabled="!!cCred"></label>
      <label>密碼<input v-model="cPass" class="in" type="password" autocomplete="off" :disabled="!!cCred" @keyup.enter="runCollect"></label>
      <div class="bar"><button type="button" class="btn" @click="runCollect">開始收集</button><button type="button" class="btn2" @click="cancelCred">取消</button></div>
    </div>
  </div>
</template>

<style scoped>
.bar { display: flex; gap: 8px; align-items: center; flex-wrap: wrap; margin: 6px 0 10px; font-size: 13px; }
.h3 { margin: 12px 0 6px; font-size: 15px; }
.mono { font-family: var(--disp); font-variant-numeric: tabular-nums; }
.in { padding: 5px 10px; border: 1px solid var(--border-strong); border-radius: 8px; background: var(--card); color: var(--ink); font: inherit; font-size: 13px; }
.btn { border: 1px solid var(--brand); background: var(--brand); color: var(--type-on); border-radius: 8px; padding: 5px 14px; font-size: 13px; font-family: inherit; cursor: pointer; }
.btn2 { font-family: inherit; font-size: 13px; padding: 4px 12px; border-radius: 8px; border: 1px solid var(--border-strong); background: var(--card); cursor: pointer; }
.btn2:disabled, .lb:disabled { opacity: .5; cursor: default; }
.lb { background: none; border: 0; color: var(--link); cursor: pointer; font-family: inherit; font-size: 12px; padding: 0 6px 0 0; text-decoration: none; }
.warn { color: var(--warn-text); font-size: 13px; }
.muted { color: var(--muted); font-size: 12px; }
.err { color: var(--bad); }
.more { margin-top: 14px; font-size: 13px; }
.more summary { cursor: pointer; color: var(--ink-soft); }
.fail { color: var(--warn-text); margin: 6px 0; }
.raw { background: var(--sub); border: 1px solid var(--line); border-radius: 8px; padding: 8px 10px; max-height: 360px; overflow: auto; font-size: 12px; white-space: pre; }
.mask { position: fixed; inset: 0; background: rgba(0,0,0,.45); z-index: 39; }
.modal { position: fixed; left: 50%; top: 50%; transform: translate(-50%, -50%); width: 360px; max-width: 94vw; background: var(--card); border: 1px solid var(--border-strong); border-radius: var(--radius); box-shadow: var(--shadow); z-index: 40; padding: 18px 20px; }
.modal label { display: block; font-size: 12px; color: var(--muted); margin-top: 10px; }
.modal .in { width: 100%; margin-top: 3px; }
.nw { display: inline-flex; gap: 6px; align-items: center; flex-wrap: nowrap; white-space: nowrap; }
</style>
