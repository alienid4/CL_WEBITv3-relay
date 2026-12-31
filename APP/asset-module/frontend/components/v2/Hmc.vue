<script setup lang="ts">
// 6.2 設備收集「HMC」頁籤（V35，2.048.8 起 V2 原生；取代嵌入的舊頁 pages/hmc.vue）。同一批 API，行為不變（⚠D2）：
// GET /api/hmc/consoles、GET /api/hmc/consoles/{ip}、POST /api/hmc/collect（管理員；後端 ADMIN_WRITE）。
// A 版安全模式照舊：帳密當場輸入、只在記憶體、收完即清、不儲存（或選「收集憑證」裡 storage 類型的一筆）；只跑唯讀查詢指令，不改 HMC 設定。
// 明細在網址：?tab=hmc&hd=<HMC IP>&ht=<分頁>（實體主機＋分頁：分區／虛擬 FC／虛擬網卡／實體卡／設定檔）。
// 2026-12-10 G2／G10～G13：虛擬 FC（client→VIOS、WWPN 已正規化）、CPU 實際用量、共用池、SEA 走哪台 VIOS、韌體、實體卡＋位置碼、設定檔；
// 記憶體／CPU 標「目前／設定檔」（沒啟動的分區讀設定檔）。沒收到的部分照寫「沒收到＋原因」。
// U121（2026-12-17）：測連線＋連線狀況欄（網址 rc=）、收集中顯示已等幾秒、失敗照既有分類寫並留在清單「上次嘗試」、一批有失敗不跳綠色。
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
const ds = useDeviceScope('hmc')
const items = ref<any[]>([])
const total = ref(0)
const done = ref(0)
const unlisted = ref(0)      // U121 R2：補出來的未登記列不算 total；total＋unlisted＝表格列數
const loading = ref(true)
const err = ref('')
const limit = ref<number | null>(null)          // 連上上限秒數（後端常數帶來）
const port = ref<number | null>(null)
const begin = useLatest()
async function load() {
  const isLatest = begin()
  loading.value = true
  try {
    const r = await apiFetch<any>('/api/hmc/consoles')
    if (!isLatest()) return
    items.value = r.items ?? []; total.value = r.total; done.value = r.collected; unlisted.value = Number(r.unlisted ?? 0); err.value = ''; ds.ingest(r)
    limit.value = r.connect_timeout_s ?? null; port.value = r.port ?? null
  } catch (e: any) { if (isLatest()) err.value = `HMC 清單載入失敗：${errMsg(e)}` } finally { if (isLatest()) loading.value = false }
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
  if (!ip) { showToast('先輸入 HMC 的 IP', 'warn'); return }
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
      const r = await apiFetch<any>('/api/hmc/collect', { method: 'POST', body: cCred.value ? { ip, credential: cCred.value } : { ip, username: cUser.value, password: cPass.value } })
      rowStatus.value = { ...rowStatus.value, [ip]: `ok:${r.system_count}/${r.lpar_count}${r.partial?.length ? `（只收到一半：缺 ${r.partial.length} 項，見明細）` : ''}` }; nOk++
    } catch (e: any) { rowStatus.value = { ...rowStatus.value, [ip]: `err:${errMsg(e)}` }; nFail++ }
    prog.value.done++
  }
  el.stop(); cPass.value = ''; running.value = false; manualIp.value = ''      // 收完即清
  await load()
  const sum = batchSummary(nOk, nFail); showToast(sum.text, sum.tone, nFail ? 12000 : 4000)   // 有失敗不跳綠色「收集完成」
}
// R1 M2：手動輸入、沒登記、收失敗補出來的「未登記」列可以移除（只清那筆上次嘗試，不動設備資料；後端留操作紀錄）
async function removeUnlisted(ip: string) {
  if (!window.confirm(`移除未登記的 ${ip}？只清掉這筆收集失敗紀錄，不影響任何設備資料。`)) return
  try {
    await apiFetch(`/api/hmc/consoles/${encodeURIComponent(ip)}/attempt`, { method: 'DELETE' })
    const { [ip]: _gone, ...rest } = rowStatus.value; rowStatus.value = rest
    showToast(`已移除 ${ip}`, 'success'); await load()
  } catch (e: any) { showToast(`移除失敗：${errMsg(e)}`, 'error', 10000) }
}
// 失敗訊息：剛按的優先；沒按過就看清單的「上次嘗試」（重新整理後還在）
const failMsg = (r: any) => { const s = rowStatus.value[r.ip] || ''; return s.startsWith('err') ? s.slice(4) : (!s && r.last_failed ? String(r.last_message || '') : '') }
const stText = (r: any) => {
  const s = rowStatus.value[r.ip] || ''
  if (s === 'running') return '收集中…'
  if (s.startsWith('ok')) return `剛收到 ${s.split(':')[1]}`
  const m = failMsg(r)
  if (m) return `失敗：${failText(m)}`
  return r.collected ? '已收集' : '未收集'
}
const rc = computed(() => (typeof route.query.rc === 'string' ? route.query.rc : ''))
const allRows = computed(() => uncollectedOnly(ds.pick(items.value).map((c: any, i: number) => ({ ...c, __no: i + 1 })), un.value))
const rows = computed(() => byReach(allRows.value, rc.value).map((c: any) => ({ ...c, st: stText(c), reach: reachText(c) })))
const { tbl, pickedIps, reachTargets } = useReachTargets(picked, rows)     // 只送清單上看得到的
const u = (extra: Record<string, string | undefined> = {}) => ({ path: '/v2/collect', query: Object.fromEntries(Object.entries({ tab: 'hmc', sc: typeof route.query.sc === 'string' ? route.query.sc : undefined, un: un.value ? '1' : undefined, ...extra }).filter(([, v]) => v)) })

// ---- 明細 ----
const hd = computed(() => (typeof route.query.hd === 'string' ? route.query.hd : ''))
const det = ref<any>(null)
const detErr = ref('')
const vfcList = ref<any[]>([])
const profOpen = ref('')   // vfcList／profOpen 要在下面 immediate watcher 之前宣告（否則網址帶 hd= 直接開明細會 TDZ 炸掉）
const beginDet = useLatest()
watch(hd, async (ip) => {
  const isLatest = beginDet()
  det.value = null; detErr.value = ''; vfcList.value = []; profOpen.value = ''
  if (!ip) return
  try { const r = await apiFetch<any>(`/api/hmc/consoles/${encodeURIComponent(ip)}`); if (isLatest()) { det.value = r.data; vfcList.value = r.vfc ?? [] } } catch (e: any) { if (isLatest()) detErr.value = `明細載入失敗：${errMsg(e)}` }
}, { immediate: true })
const PART: Record<string, string> = { lpar: '分區清單', proc: 'CPU', mem: '記憶體', fc: '虛擬 FC', nport: 'NPIV 登入', scsi: '虛擬 SCSI', util: 'CPU 實際用量', procpool: '共用處理器池', eth: '虛擬網卡／SEA', lic: '韌體', slot: '實體卡', prof: '設定檔' }
const fmtVios = (s: any) => (s.vios_layer === '未使用' ? '未使用（實體卡直接配給分區）' : s.vios_layer == null ? '沒收到（分區清單）'
  : (s.vios_fc ?? []).map((v: any) => `${v.vios} ${v.fc_cards == null ? 'FC 卡數沒收到' : `FC 卡 ${v.fc_cards}${v.single ? '（單卡）' : ''}`}`).join('、') || '—')
const sysRows = computed(() => (det.value?.systems ?? []).map((s: any, i: number) => ({
  ...s, __no: i + 1, n_lpar: (s.lpars ?? []).length, vios_txt: fmtVios(s), single: (s.vios_fc ?? []).some((v: any) => v.single),
  pools: (s.procpools ?? []).map((p: any) => p.name).filter(Boolean).join('、'),
  miss: [...Object.entries(s.missing ?? {}).map(([k, v]) => `${PART[k] ?? k}：${v}`),
    // U49：這次沒收到、畫面上是上次那份——要講明是哪一次的（不可讓人以為是這次收到的）
    ...Object.entries(s.carried ?? {}).map(([k, at]) => `${PART[k] ?? k}：沿用上次（${String(at ?? '').slice(0, 16).replace('T', ' ')}）`)].join('；') })))
const nrm = (v: any) => (v == null || v === '' ? '' : String(v))
const lparRows = computed(() => (det.value?.systems ?? []).flatMap((s: any) => (s.lpars ?? []).map((lp: any) => ({ ...lp, sys: s.name })))
  .map((x: any, i: number) => ({ ...x, __no: i + 1, rk: `${x.sys}|${x.lpar_id}|${x.name}`,
    mem_txt: x.mem_mb == null ? '' : `${x.mem_mb}${x.mem_src ? `（${x.mem_src}）` : ''}`,
    cpu_txt: x.proc_units == null ? '' : `${x.proc_units}${x.cpu_src ? `（${x.cpu_src}）` : ''}`,
    used_txt: x.cpu_used_units == null ? '' : `${x.cpu_used_units}${x.cpu_used_pct == null ? '' : `（${x.cpu_used_pct}%）`}`,
    share_txt: [nrm(x.proc_mode), nrm(x.sharing_mode), x.uncap_weight != null ? `權重 ${x.uncap_weight}` : '', x.max_proc_units ? `上限 ${x.max_proc_units}` : '', nrm(x.pool_name)].filter(Boolean).join('・') })))
// 虛擬 FC：一列一個 client 虛擬 FC（兩個 WWPN 並排）；VIOS 端（server）不列
const loginOf = (w: string) => { const r = vfcList.value.find((x: any) => x.wwpn === w); return r?.login_status === '1' ? '已登入' : r?.login_status === '0' ? '未登入' : '' }
const vfcRows = computed(() => {
  const out: any[] = []
  for (const s of det.value?.systems ?? []) for (const lp of s.lpars ?? []) for (const f of lp.vfc ?? []) {
    if ((f.adapter_type ?? '').toLowerCase() !== 'client') continue
    out.push({ rk: `${s.name}|${lp.name}|${f.slot}`, sys: s.name, lpar: lp.name, slot: f.slot, vios: f.remote_lpar, vios_slot: f.remote_slot,
      wwpn1: f.wwpns?.[0] ?? '', wwpn2: f.wwpns?.[1] ?? '', login: [loginOf(f.wwpns?.[0]), loginOf(f.wwpns?.[1])].filter(Boolean).join('／') })
  }
  return out.map((x, i) => ({ ...x, __no: i + 1 }))
})
const ethRows = computed(() => (det.value?.systems ?? []).flatMap((s: any) => (s.lpars ?? []).flatMap((lp: any) => (lp.veth ?? []).map((e: any) => ({
  rk: `${s.name}|${lp.name}|${e.slot}`, sys: s.name, lpar: lp.name, slot: e.slot, vlan: e.vlan, addl: e.addl_vlans, vswitch: e.vswitch, mac: e.mac,
  role: e.is_trunk ? `SEA 橋接端（優先 ${e.trunk_priority ?? '?'}）` : '分區網卡', sea: (e.sea_vios ?? []).join('、') }))))
  .map((x: any, i: number) => ({ ...x, __no: i + 1 })))
const slotRows = computed(() => (det.value?.systems ?? []).flatMap((s: any) => (s.slots ?? []).map((x: any) => ({ ...x, sys: s.name, rk: `${s.name}|${x.drc_name}`,
  owner: x.lpar_name && x.lpar_name !== 'null' ? x.lpar_name : '（未配置）', kind: x.is_fc ? 'FC' : '' })))
  .map((x: any, i: number) => ({ ...x, __no: i + 1 })))
const profRows = computed(() => (det.value?.systems ?? []).map((s: any, i: number) => ({ __no: i + 1, sys: s.name, raw: s.prof_raw,
  lines: s.prof_raw ? String(s.prof_raw).split('\n').filter(Boolean).length : null, why: s.missing?.prof ?? '' })))
const HT = [{ k: 'lpar', label: '分區' }, { k: 'vfc', label: '虛擬 FC' }, { k: 'net', label: '虛擬網卡' }, { k: 'slot', label: '實體卡' }, { k: 'prof', label: '設定檔' }]
const ht = computed(() => (typeof route.query.ht === 'string' && HT.some(t => t.k === route.query.ht) ? route.query.ht : 'lpar'))
</script>

<template>
  <div>
    <p v-if="running" class="warn" data-test="running">收集中… {{ prog.done }}/{{ prog.total }}　目前：{{ prog.cur }}・{{ waitText(el.sec.value, limit) }}</p>
    <template v-if="hd">
      <div class="bar"><NuxtLink :to="u()">‹ 返回</NuxtLink><b>{{ hd }}</b>
        <span v-if="det" class="muted">HMC {{ det.hmc_version || '?' }}・{{ det.system_count || 0 }} 系統／{{ det.lpar_count || 0 }} LPAR</span></div>
      <p v-if="detErr" class="err">{{ detErr }}</p>
      <p v-else-if="!det" class="muted">載入中…</p>
      <template v-else>
        <h3 class="h3">實體主機</h3>
        <V2Table :rows="sysRows" prefix="M" row-key="name" unit="台" :export-name="`HMC_${hd}_系統`" empty="沒有實體主機"
                 :cols="[{ k: 'name', label: '系統' }, { k: 'type_model', label: '型號' }, { k: 'serial', label: '序號', mono: true }, { k: 'firmware', label: '韌體' }, { k: 'state', label: '狀態' }, { k: 'n_lpar', label: '分割區數', mono: true },
                         { k: 'vios_txt', label: 'VIOS／FC 卡', tone: (r: any) => (r.single ? 'test' : '') }, { k: 'pools', label: '共用池' },
                         { k: 'miss', label: '沒收到', tone: (r: any) => (r.miss ? 'test' : '') }]" />
        <nav class="tabs" aria-label="HMC 明細分頁">
          <NuxtLink v-for="t in HT" :key="t.k" :to="u({ hd, ht: t.k === 'lpar' ? undefined : t.k })" :class="['tab', { on: ht === t.k }]" :data-test="`ht-${t.k}`">{{ t.label }}</NuxtLink>
          <InfoNote>記憶體／CPU 括號：「目前」＝執行中分區的現值；「設定檔」＝沒啟動的分區，讀它的設定檔（desired），開機後才是這個值。
            CPU 實際用量＝HMC 最近兩筆每小時樣本的差值（處理器單位，括號是佔配給的百分比）。虛擬 FC 的 WWPN 統一成 16 位小寫、無冒號，可直接對 SAN 交換器。
            虛擬網卡「走哪台 VIOS」＝同 VLAN 的 SEA 橋接端（優先 1 主、2 備）。每台 VIOS 實體 FC 卡少於 2 張標「單卡」；沒有 VIOS、實體卡直接配給分區的系統標「未使用」。</InfoNote>
        </nav>
        <V2Table v-if="ht === 'lpar'" :rows="lparRows" prefix="L" row-key="rk" unit="個" :max="200" :export-name="`HMC_${hd}_LPAR`" empty="無 LPAR"
                 :cols="[{ k: 'sys', label: '所屬系統' }, { k: 'name', label: 'LPAR' }, { k: 'lpar_id', label: 'ID', mono: true }, { k: 'env', label: '類型' }, { k: 'state', label: '狀態' }, { k: 'os_version', label: 'OS' },
                         { k: 'cpu_txt', label: 'CPU', mono: true }, { k: 'used_txt', label: 'CPU 實際用量', mono: true }, { k: 'share_txt', label: '共用／權重／上限' },
                         { k: 'mem_txt', label: '記憶體 MB', mono: true }, { k: 'profile_name', label: '設定檔' }]"
                 :export-cols="[{ k: 'curr_mem_mb', label: '目前記憶體 MB' }, { k: 'prof_mem_mb', label: '設定檔記憶體 MB' }, { k: 'curr_proc_units', label: '目前 CPU' }, { k: 'prof_proc_units', label: '設定檔 CPU' }]" />
        <V2Table v-else-if="ht === 'vfc'" :rows="vfcRows" prefix="F" row-key="rk" unit="個" :max="200" :export-name="`HMC_${hd}_虛擬FC`" empty="沒有虛擬 FC（或這部分沒收到，見上表「沒收到」）"
                 :cols="[{ k: 'sys', label: '所屬系統' }, { k: 'lpar', label: '分區' }, { k: 'slot', label: '槽', mono: true }, { k: 'vios', label: 'VIOS' }, { k: 'vios_slot', label: 'VIOS 槽', mono: true },
                         { k: 'wwpn1', label: 'WWPN 1', mono: true }, { k: 'wwpn2', label: 'WWPN 2', mono: true }, { k: 'login', label: 'NPIV 登入' }]" />
        <V2Table v-else-if="ht === 'net'" :rows="ethRows" prefix="N" row-key="rk" unit="張" :max="200" :export-name="`HMC_${hd}_虛擬網卡`" empty="沒有虛擬網卡（或這部分沒收到）"
                 :cols="[{ k: 'sys', label: '所屬系統' }, { k: 'lpar', label: '分區' }, { k: 'slot', label: '槽', mono: true }, { k: 'vlan', label: 'VLAN', mono: true }, { k: 'addl', label: '其他 VLAN', mono: true },
                         { k: 'vswitch', label: '虛擬交換器' }, { k: 'role', label: '角色' }, { k: 'sea', label: '走哪台 VIOS' }, { k: 'mac', label: 'MAC', mono: true }]" />
        <V2Table v-else-if="ht === 'slot'" :rows="slotRows" prefix="P" row-key="rk" unit="槽" :max="300" :export-name="`HMC_${hd}_實體卡`" empty="沒有實體卡資料（或這部分沒收到）"
                 :cols="[{ k: 'sys', label: '所屬系統' }, { k: 'drc_name', label: '位置碼', mono: true }, { k: 'description', label: '卡片' }, { k: 'kind', label: '類型' }, { k: 'owner', label: '配給分區' }]" />
        <template v-else>
          <V2Table :rows="profRows" prefix="S" row-key="sys" unit="台" :export-name="`HMC_${hd}_設定檔`" empty="沒有實體主機"
                   :cols="[{ k: 'sys', label: '所屬系統' }, { k: 'lines', label: '設定檔筆數', mono: true }, { k: 'why', label: '沒收到' }, { k: 'act', label: '原文' }]"
                   :export-cols="[{ k: 'raw', label: '設定檔原文' }]">
            <template #cell-act="{ row }">
              <button v-if="row.raw" type="button" class="lb" @click="profOpen = profOpen === row.sys ? '' : row.sys">{{ profOpen === row.sys ? '收起' : '看原文' }}</button>
            </template>
          </V2Table>
          <pre v-if="profOpen" class="raw" data-test="prof-raw">{{ profRows.find((r: any) => r.sys === profOpen)?.raw }}</pre>
        </template>
      </template>
    </template>
    <template v-else>
      <V2DeviceScopeBar :ds="ds" :unlisted="unlisted" />
      <div class="bar">
        <span v-if="!ds.layered">已收集 <b class="mono">{{ done }}</b>／共 <b class="mono">{{ total }}</b> 台<template v-if="unlisted > 0">・<span data-test="unlisted-n">另有未登記 <b class="mono">{{ unlisted }}</b></span></template></span>
        <span v-else-if="unlisted > 0" data-test="unlisted-n">另有未登記 <NuxtLink :to="ds.scTo('all')"><b class="mono">{{ unlisted }}</b></NuxtLink></span>
        <InfoNote>收 HMC 底下的實體主機與分割區（LPAR）：序號、韌體、CPU／記憶體（目前／設定檔）、CPU 實際用量、OS、虛擬 FC（WWPN）、虛擬網卡／SEA、實體卡、設定檔。
          帳號密碼當場輸入（只在記憶體、收完即清）或選「收集憑證」裡 storage 類的一筆；只跑唯讀查詢指令（lssyscfg／lshwres／lshmc／lslparutil／lslic／lsnportlogin），不改 HMC 任何設定。
          每日自動收在 ⚙ 系統設定 › 收集身分 › HMC 排程收集。
          HMC 常沒登記在資產庫，可直接輸入 IP 收集；手動收過的也算在台數裡。</InfoNote>
        <DeviceUncollectedChip />
        <template v-if="isAdmin">
          <input v-model="manualIp" class="in" placeholder="HMC 管理 IP" aria-label="HMC 管理 IP" @keyup.enter="askManual">
          <button type="button" class="btn2" :disabled="running" @click="askManual">收集此 IP</button>
        </template>
        <span v-else class="muted" data-test="admin-only">收集限管理員</span>
        <V2DeviceScopeBatch :ds="ds" :rows="rows" :picked="picked" />
        <DeviceReachBar kind="hmc" :targets="reachTargets" :picked="!!pickedIps.length" :rows="allRows" :limit="limit" :port="port" :scoped="ds.layered" @done="load" />
      </div>
      <p v-if="err" class="err">{{ err }}</p>
      <p v-else-if="loading && !items.length" class="muted">載入中…</p>
      <V2Table v-else v-model:selected="picked" ref="tbl" prune-hidden :selectable="isAdmin" :rows="rows" prefix="H" row-key="ip" unit="台" :export-name="ds.fileName(un ? 'HMC 未收集' : 'HMC 收集')" :empty="un ? '這個範圍沒有未收集的 HMC' : '資產庫沒有登記 HMC——用上面手動輸入 IP 收集'"
               :row-class="ds.rowClass" :export-cols="ds.exportCols"
               :cols="[{ k: 'hostname', label: '主機名', text: (r: any) => (r.unlisted ? '未登記' : r.hostname), tone: (r: any) => (r.unlisted ? 'test' : '') }, { k: 'ip', label: 'IP', mono: true }, ...ds.cols, { k: 'device_model', label: '型號' }, { k: 'st', label: '狀態', w: 120, tone: (r: any) => (r.st.startsWith('失敗') ? 'bad' : r.st.startsWith('剛收到') || r.st === '已收集' ? 'dr' : '') },
                       { k: 'reach', label: '連線狀況', tone: reachTone },
                       { k: 'system_count', label: '系統', mono: true, link: (r: any) => (r.collected ? u({ hd: r.ip }) : null) },
                       { k: 'lpar_count', label: 'LPAR', mono: true, link: (r: any) => (r.collected ? u({ hd: r.ip }) : null) },
                       { k: 'collected_at', label: '上次收集', mono: true }, { k: 'act', label: '操作', w: 190 }]">
        <template #cell-scope_text="{ row }"><V2DeviceScopeCell :ds="ds" :row="row" /></template>
        <template #cell-st="{ row }">
          <span v-if="!failMsg(row) || rowStatus[row.ip] === 'running'">{{ row.st }}</span>
          <DeviceFail prefix v-else :msg="failMsg(row)" :at="rowStatus[row.ip] ? null : row.last_attempt_at" />
        </template>
        <template #cell-act="{ row }">
          <span class="nw">
          <button v-if="isAdmin" type="button" class="lb" :disabled="running || rowStatus[row.ip] === 'running'" @click="ask(row.ip)">收集</button>
          <NuxtLink v-if="row.collected" :to="u({ hd: row.ip })" class="lb">明細</NuxtLink>
          <button v-if="isAdmin && row.unlisted" type="button" class="lb" data-test="unlisted-remove" :disabled="running" @click="removeUnlisted(row.ip)">移除</button>
          </span>
        </template>
      </V2Table>
    </template>

    <V2DeviceScopeHost :ds="ds" />
    <div v-if="credOpen" class="mask" @click="cancelCred" />
    <div v-if="credOpen" class="modal" role="dialog" aria-label="登入 HMC">
      <h3 class="h3">登入 HMC（{{ cTargets.join('、') }}）</h3>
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
.tabs { display: flex; gap: 4px; align-items: center; flex-wrap: wrap; margin: 14px 0 8px; border-bottom: 1px solid var(--line); }
.tab { padding: 5px 12px; font-size: 13px; color: var(--ink-soft); text-decoration: none; border-bottom: 2px solid transparent; }
.tab.on { color: var(--brand); border-bottom-color: var(--brand); font-weight: 600; }
.raw { max-height: 420px; overflow: auto; background: var(--sub); border: 1px solid var(--border); border-radius: 8px; padding: 10px; font-size: 12px; white-space: pre-wrap; word-break: break-all; }
.mask { position: fixed; inset: 0; background: rgba(0,0,0,.45); z-index: 39; }
.modal { position: fixed; left: 50%; top: 50%; transform: translate(-50%, -50%); width: 360px; max-width: 94vw; background: var(--card); border: 1px solid var(--border-strong); border-radius: var(--radius); box-shadow: var(--shadow); z-index: 40; padding: 18px 20px; }
.modal label { display: block; font-size: 12px; color: var(--muted); margin-top: 10px; }
.modal .in { width: 100%; margin-top: 3px; }
.nw { display: inline-flex; gap: 6px; align-items: center; flex-wrap: nowrap; white-space: nowrap; }
</style>
