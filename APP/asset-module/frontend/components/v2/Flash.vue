<script setup lang="ts">
// 6.2 設備收集「IBM FlashSystem」頁籤（G1，2026-12-10）。⚠D2：收集只走後端 flash_collector 唯讀白名單。
// GET /api/flash/systems、GET /api/flash/systems/{ip}、POST /api/flash/collect（管理員；後端 ADMIN_WRITE＋盤中二次確認）。
// 帳密：當場輸入（只在記憶體、收完即清）或選「收集憑證」裡 storage 類型的一筆（跟 SAN／HMC 同一套）。
// 明細在網址：?tab=flash&fd=<管理 IP>&ft=<maps|hosts|ports|nodes|vdisks|events>&host=<主機名>（可分享）、&rc=<連線狀況>（U121）。
// U121（2026-12-17）：測連線＋連線狀況欄、收集中顯示已等幾秒、失敗字樣跟其他頁籤同一套分類（原文點開看）。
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

// U139：6.2 三層範圍（後端沒回 layers＝開關關＝ds.layered 為 false，下面每一處都退回改前的樣子）
const ds = useDeviceScope('flash')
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
    const r = await apiFetch<any>('/api/flash/systems')
    if (!isLatest()) return
    items.value = r.items ?? []; total.value = r.total; done.value = r.collected; err.value = ''; ds.ingest(r)
    limit.value = r.connect_timeout_s ?? null; port.value = r.port ?? null
  } catch (e: any) { if (isLatest()) err.value = `FlashSystem 清單載入失敗：${errMsg(e)}` } finally { if (isLatest()) loading.value = false }
}
ds.setReload(load)
onMounted(load)

// ---- 憑證（當場打、不留存）＋收集 ----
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
const cTarget = ref('')
const manualIp = ref('')
const running = ref(false)
const el = useElapsed()
const rowStatus = ref<Record<string, string>>({})
const picked = ref<Record<string, boolean>>({})
const un = computed(() => route.query.un === '1')    // X13：只看未收集
watch([() => ds.sc, un], () => { picked.value = {} })      // 換範圍／篩選＝勾選清掉（看不到的列不會被偷偷送出去）
function ask(ip: string) { cTarget.value = ip; credOpen.value = true }
function askManual() {
  const ip = manualIp.value.trim()
  if (!ip) { showToast('先輸入 FlashSystem 的管理 IP', 'warn'); return }
  ask(ip)
}
function cancelCred() { credOpen.value = false; cPass.value = '' }
async function runCollect() {
  if (!cCred.value && (!cUser.value || !cPass.value)) { showToast('帳號、密碼都要填，或改選一組已設定的憑證', 'warn'); return }
  const ip = cTarget.value
  credOpen.value = false; running.value = true
  rowStatus.value = { ...rowStatus.value, [ip]: 'running' }; el.start()
  try {
    const r = await apiFetch<any>('/api/flash/collect', { method: 'POST', body: cCred.value ? { ip, credential: cCred.value } : { ip, username: cUser.value, password: cPass.value } })
    rowStatus.value = { ...rowStatus.value, [ip]: `ok:${r.message}` }
    showToast(`${ip}：${r.message}`, r.kind === 'ok' ? 'success' : 'warn')
  } catch (e: any) {
    rowStatus.value = { ...rowStatus.value, [ip]: `err:${errMsg(e)}` }
    showToast(`${ip}：${batchSummary(0, 1).text}（${failText(errMsg(e))}）`, 'error', 12000)
  }
  el.stop(); cPass.value = ''; running.value = false; manualIp.value = ''      // 收完即清
  await load(); if (fd.value === ip) await loadDet(ip)
}
const stText = (r: any) => {
  const s = rowStatus.value[r.ip] || ''
  if (s === 'running') return '收集中…'
  return r.status
}
// 失敗那一格：照共用分類寫字樣（設備自己的分類，例如「指令被拒」，分不出來時沿用），原文點開看
const failMsg = (r: any) => (rowStatus.value[r.ip] === 'running' || r.st !== '失敗' ? '' : String(r.last_message || r.kind_label || ''))
const rc = computed(() => (typeof route.query.rc === 'string' ? route.query.rc : ''))
const allRows = computed(() => uncollectedOnly(ds.pick(items.value).map((c: any, i: number) => ({ ...c, __no: i + 1 })), un.value))
const tone = (st: string) => (st === '失敗' ? 'bad' : st === '只收到一半' || st === '過期' ? 'test' : st === '正常' ? 'dr' : '')
// 收過但這一項從沒收到＝無資料（後端存 NULL），不寫 0；沒收過的整列本來就是「—」
const cnt = (r: any, k: string) => (r.collected && (r[k] === null || r[k] === undefined) ? '無資料' : r[k])
const rows = computed(() => byReach(allRows.value, rc.value).map((c: any) => ({ ...c, st: stText(c), label: c.hostname || c.name || '', model: c.product_name || c.device_model || '', reach: reachText(c) })))
const { tbl, pickedIps, reachTargets } = useReachTargets(picked, rows)     // 只送清單上看得到的
const u = (extra: Record<string, string | undefined> = {}) => ({ path: '/v2/collect', query: Object.fromEntries(Object.entries({ tab: 'flash', sc: typeof route.query.sc === 'string' ? route.query.sc : undefined, un: un.value ? '1' : undefined, ...extra }).filter(([, v]) => v)) })

// ---- 單台明細 ----
const fd = computed(() => (typeof route.query.fd === 'string' ? route.query.fd : ''))
const ft = computed(() => (typeof route.query.ft === 'string' ? route.query.ft : 'maps'))
const fhost = computed(() => (typeof route.query.host === 'string' ? route.query.host : ''))
const det = ref<any>(null)
const detErr = ref('')
const beginDet = useLatest()
async function loadDet(ip: string) {
  const isLatest = beginDet()
  det.value = null; detErr.value = ''
  if (!ip) return
  try { const r = await apiFetch<any>(`/api/flash/systems/${encodeURIComponent(ip)}`); if (isLatest()) det.value = r } catch (e: any) { if (isLatest()) detErr.value = `明細載入失敗：${errMsg(e)}` }
}
watch(fd, ip => loadDet(ip), { immediate: true })
const gib = (b: any) => (b === null || b === undefined ? null : Math.round((Number(b) / 1024 ** 3) * 100) / 100)
const SUBS = computed(() => [
  { k: 'maps', label: '主機→LUN', n: det.value?.maps?.length ?? 0 },
  { k: 'hosts', label: '主機', n: det.value?.hosts?.length ?? 0 },
  { k: 'ports', label: '儲存埠', n: det.value?.ports?.length ?? 0 },
  { k: 'nodes', label: '控制器', n: det.value?.nodes?.length ?? 0 },
  { k: 'vdisks', label: 'LUN', n: det.value?.vdisks?.length ?? 0 },
  { k: 'events', label: '未修復事件', n: det.value?.data?.events?.length ?? 0 }])
const mapRows = computed(() => (det.value?.maps ?? []).filter((m: any) => !fhost.value || m.host_name === fhost.value)
  .map((m: any, i: number) => ({ ...m, __no: i + 1, rk: `${m.host_id}-${m.vdisk_id}`, gb: gib(m.capacity_bytes) })))
const hostRows = computed(() => (det.value?.hosts ?? []).map((h: any, i: number) => ({ ...h, __no: i + 1, wwpn_text: (h.wwpns ?? []).join('、'), wn: h.wwpns == null ? null : h.wwpns.length })))
const portRows = computed(() => (det.value?.ports ?? []).map((p: any, i: number) => ({ ...p, __no: i + 1 })))
const nodeRows = computed(() => (det.value?.nodes ?? []).map((n: any, i: number) => ({ ...n, __no: i + 1 })))
const vdiskRows = computed(() => (det.value?.vdisks ?? []).map((v: any, i: number) => ({ ...v, __no: i + 1, gb: gib(v.capacity_bytes), mh: v.mapped_hosts === null || v.mapped_hosts === undefined ? null : v.mapped_hosts })))
const eventRows = computed(() => (det.value?.data?.events ?? []).map((e: any, i: number) => ({ ...e, __no: i + 1, rk: e.seq ?? String(i) })))
const missing = computed(() => (det.value?.missing_text ?? (det.value?.data?.missing ?? []).join('、')) as string)
const probs = computed(() => Object.entries({ ...(det.value?.data?.failed ?? {}), ...Object.fromEntries(Object.entries(det.value?.data?.problems ?? {}).map(([k, v]: any) => [`${k}（解析）`, (v as string[]).join('；')])) }))
</script>

<template>
  <div>
    <p v-if="running" class="warn" data-test="running">收集中…　目前：{{ cTarget }}・{{ waitText(el.sec.value, limit) }}</p>
    <template v-if="fd">
      <div class="bar"><NuxtLink :to="u()">‹ 返回</NuxtLink><b>{{ det?.name || fd }}</b>
        <span v-if="det" class="muted">{{ fd }}・{{ det.product_name || '型號未知' }}・{{ det.code_level || '—' }}・序號 {{ det.serial || '—' }}・上次收集 {{ det.collected_at || '—' }}</span>
        <span v-if="det" class="chip" :class="tone(det.status)" data-testid="flash-status">{{ det.status }}<template v-if="det.status === '失敗'">（{{ det.kind_label }}）</template></span>
        <button v-if="isAdmin" type="button" class="btn2" :disabled="running" @click="ask(fd)">重新收集</button>
      </div>
      <p v-if="detErr" class="err">{{ detErr }}</p>
      <p v-else-if="!det" class="muted">載入中…</p>
      <template v-else>
        <p v-if="det.status === '失敗'" class="err" data-testid="flash-last-error">{{ det.last_message }}</p>
        <p v-if="missing" class="warn" data-testid="flash-missing">只收到一半：缺 {{ missing }}（這幾張表是上次的結果）</p>
        <div class="subs">
          <NuxtLink v-for="s in SUBS" :key="s.k" :to="u({ fd, ft: s.k })" class="sub" :class="{ on: ft === s.k }">{{ s.label }} <span class="mono">{{ s.n }}</span></NuxtLink>
        </div>
        <template v-if="ft === 'hosts'">
          <V2Table :rows="hostRows" prefix="H" row-key="host_id" unit="台" :search="true" :export-name="`FlashSystem_${fd}_主機`" empty="這台沒有定義主機"
                   :cols="[{ k: 'name', label: '主機' }, { k: 'status', label: '狀態', tone: (r: any) => (r.status === 'online' ? 'dr' : r.status === 'offline' ? 'test' : '') },
                           { k: 'protocol', label: '協定' }, { k: 'port_count', label: '埠數', mono: true }, { k: 'wwpn_text', label: 'WWPN', mono: true, text: (r: any) => (r.wn === null ? '無資料' : r.wn ? r.wwpn_text : '無') },
                           { k: 'map_n', label: 'LUN 數', mono: true, text: (r: any) => (r.map_n === null ? '無資料' : r.map_n), link: (r: any) => (r.map_n ? u({ fd, ft: 'maps', host: r.name }) : null) }, { k: 'collected_at', label: '收集時間', mono: true }]" />
        </template>
        <template v-else-if="ft === 'ports'">
          <V2Table :rows="portRows" prefix="P" row-key="port_row_id" unit="個" :search="true" :export-name="`FlashSystem_${fd}_儲存埠`" empty="沒有 FC 埠"
                   :cols="[{ k: 'node_name', label: '控制器' }, { k: 'port_id', label: '埠', mono: true }, { k: 'wwpn', label: 'WWPN', mono: true },
                           { k: 'status', label: '狀態', tone: (r: any) => (r.status === 'active' ? 'dr' : r.status === 'inactive_unconfigured' ? '' : r.status ? 'test' : '') },
                           { k: 'port_speed', label: '速度', mono: true }, { k: 'attachment', label: '連接' }, { k: 'type', label: '類型' }, { k: 'adapter_location', label: '卡位置', mono: true }, { k: 'collected_at', label: '收集時間', mono: true }]" />
        </template>
        <template v-else-if="ft === 'nodes'">
          <V2Table :rows="nodeRows" prefix="N" row-key="node_id" unit="個" :search="true" :export-name="`FlashSystem_${fd}_控制器`" empty="沒有控制器資料"
                   :cols="[{ k: 'name', label: '控制器' }, { k: 'status', label: '狀態', tone: (r: any) => (r.status === 'online' ? 'dr' : r.status ? 'test' : '') }, { k: 'io_group', label: 'I/O 群組' },
                           { k: 'config_node', label: '設定節點' }, { k: 'wwnn', label: 'WWNN', mono: true }, { k: 'enclosure_serial', label: '機箱序號', mono: true }, { k: 'canister_id', label: '槽位', mono: true }, { k: 'collected_at', label: '收集時間', mono: true }]" />
        </template>
        <template v-else-if="ft === 'vdisks'">
          <V2Table :rows="vdiskRows" prefix="V" row-key="vdisk_id" unit="顆" :search="true" :max="200" :export-name="`FlashSystem_${fd}_LUN`" empty="沒有 LUN"
                   :cols="[{ k: 'name', label: 'LUN' }, { k: 'vdisk_uid', label: 'vdisk_UID', mono: true }, { k: 'gb', label: '容量 GiB', mono: true }, { k: 'status', label: '狀態' },
                           { k: 'pool', label: '儲存池' }, { k: 'mh', label: '對應主機數', mono: true, text: (r: any) => (r.mh === null ? '無資料' : r.mh) }, { k: 'rc_name', label: '遠端複寫' }, { k: 'rc_function', label: '複寫角色' }, { k: 'collected_at', label: '收集時間', mono: true }]" />
        </template>
        <template v-else-if="ft === 'events'">
          <V2Table :rows="eventRows" prefix="E" row-key="rk" unit="筆" :search="true" :export-name="`FlashSystem_${fd}_未修復事件`" empty="沒有未修復事件"
                   :cols="[{ k: 'last_time', label: '時間', mono: true }, { k: 'object', label: '對象' }, { k: 'status', label: '狀態' }, { k: 'error_code', label: '錯誤碼', mono: true }, { k: 'event_id', label: '事件', mono: true }, { k: 'description', label: '說明' }]" />
        </template>
        <template v-else>
          <p v-if="fhost" class="muted">只看主機 <b>{{ fhost }}</b>　<NuxtLink :to="u({ fd, ft: 'maps' })">看全部</NuxtLink></p>
          <V2Table :rows="mapRows" prefix="M" row-key="rk" unit="筆" :search="true" :max="200" :export-name="`FlashSystem_${fd}_主機對LUN`" empty="沒有主機→LUN 對照"
                   :cols="[{ k: 'host_name', label: '主機', link: (r: any) => u({ fd, ft: 'maps', host: r.host_name }) }, { k: 'scsi_id', label: 'SCSI id', mono: true }, { k: 'vdisk_name', label: 'LUN' },
                           { k: 'vdisk_uid', label: 'vdisk_UID', mono: true }, { k: 'gb', label: '容量 GiB', mono: true }, { k: 'io_group', label: 'I/O 群組' }, { k: 'mapping_type', label: '對應方式' }, { k: 'collected_at', label: '收集時間', mono: true }]" />
        </template>
        <details v-if="probs.length" class="more"><summary>更多</summary>
          <ul class="muted"><li v-for="[k, v] in probs" :key="k"><b>{{ k }}</b>：{{ v }}</li></ul></details>
      </template>
    </template>
    <template v-else>
      <V2DeviceScopeBar :ds="ds" />
      <div class="bar">
        <span v-if="!ds.layered">已收集 <b class="mono">{{ done }}</b>／共 <b class="mono">{{ total }}</b> 台</span>
        <InfoNote>收 IBM FlashSystem（FS5300 等）的控制器、儲存埠 WWPN、主機（含主機 WWPN）、主機→LUN（vdisk_UID、容量、SCSI id）。
          帳號用設備上的唯讀帳號（使用者群組 Monitor）；帳密當場輸入只在記憶體、收完即清，或選收集憑證裡 storage 類型的一筆。
          只跑唯讀查詢指令（lssystem、lsnodecanister、lsportfc、lshost、lshostvdiskmap、lsvdisk、lseventlog），不改設備任何設定。
          狀態：正常／只收到一半（部分指令被拒，缺的那幾張表留上次結果）／失敗（連不上、認證失敗、指令被拒、解析失敗）／過期（超過 7 天沒成功）／沒收到。
          失敗也會出現在 1.5 每日檢查的「IBM FlashSystem 收集」。</InfoNote>
        <DeviceUncollectedChip />
        <template v-if="isAdmin">
          <input v-model="manualIp" class="in" placeholder="FlashSystem 管理 IP" aria-label="FlashSystem 管理 IP" @keyup.enter="askManual">
          <button type="button" class="btn2" :disabled="running" @click="askManual">收集此 IP</button>
        </template>
        <span v-else class="muted" data-test="admin-only">收集限管理員</span>
        <V2DeviceScopeBatch :ds="ds" :rows="rows" :picked="picked" />
        <DeviceReachBar kind="flash" :targets="reachTargets" :picked="!!pickedIps.length" :rows="allRows" :limit="limit" :port="port" :scoped="ds.layered" @done="load" />
      </div>
      <p v-if="err" class="err">{{ err }}</p>
      <p v-else-if="loading && !items.length" class="muted">載入中…</p>
      <V2Table v-else v-model:selected="picked" ref="tbl" prune-hidden :selectable="isAdmin" :rows="rows" prefix="F" row-key="ip" unit="台" :export-name="ds.fileName(un ? 'FlashSystem 未收集' : 'FlashSystem 收集')" :empty="un ? '這個範圍沒有未收集的 FlashSystem' : '資產庫沒有登記 IBM FlashSystem——用上面手動輸入管理 IP 收集'"
               :row-class="ds.rowClass" :export-cols="ds.exportCols"
               :cols="[{ k: 'label', label: '名稱', link: (r: any) => (r.collected ? u({ fd: r.ip }) : null) }, { k: 'ip', label: '管理 IP', mono: true }, ...ds.cols, { k: 'model', label: '型號' },
                       { k: 'st', label: '狀態', w: 120, tone: (r: any) => tone(r.st), text: (r: any) => (r.st === '失敗' ? `失敗（${failText(r.last_message, r.kind_label)}）` : r.st === '只收到一半' && r.missing_text ? `只收到一半（缺 ${r.missing_text}）` : r.st) },
                       { k: 'reach', label: '連線狀況', tone: reachTone },
                       { k: 'node_count', label: '控制器', mono: true, text: (r: any) => cnt(r, 'node_count'), link: (r: any) => (r.collected ? u({ fd: r.ip, ft: 'nodes' }) : null) },
                       { k: 'port_count', label: '儲存埠', mono: true, text: (r: any) => cnt(r, 'port_count'), link: (r: any) => (r.collected ? u({ fd: r.ip, ft: 'ports' }) : null) },
                       { k: 'host_count', label: '主機', mono: true, text: (r: any) => cnt(r, 'host_count'), link: (r: any) => (r.collected ? u({ fd: r.ip, ft: 'hosts' }) : null) },
                       { k: 'map_count', label: '主機→LUN', mono: true, text: (r: any) => cnt(r, 'map_count'), link: (r: any) => (r.collected ? u({ fd: r.ip, ft: 'maps' }) : null) },
                       { k: 'collected_at', label: '上次成功', mono: true }, { k: 'last_message', label: '上次結果', brief: (r: any) => String(r.last_message || '').slice(0, 24) },
                       { k: 'act', label: '操作', w: 150 }]">
        <template #cell-scope_text="{ row }"><V2DeviceScopeCell :ds="ds" :row="row" /></template>
        <template #cell-st="{ row }">
          <DeviceFail prefix v-if="failMsg(row)" :msg="failMsg(row)" :kind-label="row.kind_label" :at="row.last_attempt_at" />
          <span v-else class="stag" :class="'stag-' + (tone(row.st) || 'none')">{{ row.st === '只收到一半' && row.missing_text ? `只收到一半（缺 ${row.missing_text}）` : row.st }}</span>
        </template>
        <template #cell-act="{ row }">
          <span class="nw">
          <button v-if="isAdmin" type="button" class="lb" :disabled="running || rowStatus[row.ip] === 'running'" @click="ask(row.ip)">收集</button>
          <NuxtLink v-if="row.collected" :to="u({ fd: row.ip })" class="lb">明細</NuxtLink>
          </span>
        </template>
      </V2Table>
    </template>

    <V2DeviceScopeHost :ds="ds" />
    <div v-if="credOpen" class="mask" @click="cancelCred" />
    <div v-if="credOpen" class="modal" role="dialog" aria-label="登入 FlashSystem">
      <h3 class="h3">登入 FlashSystem（{{ cTarget }}）</h3>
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
.chip { font-size: 12px; padding: 1px 8px; border-radius: 10px; background: var(--sub); }
.chip.dr { background: var(--good-soft); color: var(--good); }
.chip.test { background: var(--warn-soft); color: var(--warn-text); }
.chip.bad { background: var(--bad-soft); color: var(--bad); }
.subs { display: flex; gap: 6px; flex-wrap: wrap; margin: 4px 0 10px; }
.sub { font-size: 13px; padding: 3px 10px; border-radius: 8px; border: 1px solid var(--border); color: var(--ink-soft); text-decoration: none; }
.sub.on { border-color: var(--brand); color: var(--brand); background: var(--mint); }
.more { margin-top: 10px; font-size: 12px; }
.warn { color: var(--warn-text); font-size: 13px; }
.muted { color: var(--muted); font-size: 12px; }
.err { color: var(--bad); }
.stag { font-size: 11.5px; padding: 1px 8px; border-radius: 999px; white-space: nowrap; }
.stag-dr { background: var(--good-soft); color: var(--brand-dark); }
.stag-test { background: var(--warn-soft); color: var(--warn-text); }
.stag-bad { background: var(--bad-soft); color: var(--bad); }
.stag-none { color: var(--ink-soft); }
.mask { position: fixed; inset: 0; background: rgba(0,0,0,.45); z-index: 39; }
.modal { position: fixed; left: 50%; top: 50%; transform: translate(-50%, -50%); width: 360px; max-width: 94vw; background: var(--card); border: 1px solid var(--border-strong); border-radius: var(--radius); box-shadow: var(--shadow); z-index: 40; padding: 18px 20px; }
.modal label { display: block; font-size: 12px; color: var(--muted); margin-top: 10px; }
.modal .in { width: 100%; margin-top: 3px; }
.nw { display: inline-flex; gap: 6px; align-items: center; flex-wrap: nowrap; white-space: nowrap; }
</style>
