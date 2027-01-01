<script setup lang="ts">
// 2.1 主機查詢（2.x 藍圖）：合併舊 2-2 資產查詢（逐筆）、2-3 主機清單（一台一列）、2-4 掃描結果、8-7 來源對照。
// 預設一台一列，「顯示每筆登記」切換成逐筆。頁籤（2026-11-15 畫面重看：最多 6 個）：全部登記台數｜實體設備｜虛擬機｜逾期未偵測｜未登錄 CIA｜更多；
// 「更多」裡是管理口、核心系統、未偵測到、已納管與附加頁籤（逐筆登記、批次查詢、重複登記、掃到未登記、偵測存活），網址 ?tab= 照舊可直接開。
// 實體設備／虛擬機／管理口的單位與數字＝對帳橋試算（跟 1.1、9.2 同一份，2.003.1），一列＝對帳橋算一台的那個單位。
// 批次作業：批次納管（沿用 BatchOnboardModal，每台走 /api/onboard）、標記下線／報廢（沿用 OfflineMarkModal，原因必填、
// 記 CIA 待異動）、加入盤點（以所選主機所在機櫃開始一次機櫃盤點）、匯出。資料：/api/v2/hosts（v2_hosts.py）。
import { l1Confirm, l1Rows } from '~/utils/l1Confirm'
const { canSee } = useNavVisibility()   // 2.118.0（W-U100）：連到被選單管理藏起來的頁就不顯示
definePageMeta({ layout: 'v2' })
const { isViewer, isAdmin } = useAuth()     // Q91：只能看的帳號不顯示寫入按鈕（後端另外擋，這裡只是別讓人白按）
// 2.006.4：伺服器端分頁／排序（每頁 100 筆，找碴 C7／C8），只回畫面用到的欄位；項次＝伺服器給的固定編號 no（C19）；
// 資料不完整的列（括號名稱、名稱就是 IP、類型系統位置全無資料）排在最後（C6）。
interface Row { uid: string; no: number; role_label?: string; unit_records?: number; key: string; name: string; ip: string | null; serial: string; type: string; system: string; where: string; u_text?: string; room: string | null; rack: string | null; status_label: string; onboarded: boolean; has_cia: boolean; records: number; vmware?: boolean; ocp?: boolean }
interface Res { tabs: { key: string; label: string; count: number }[]; tab: string; rows: Row[]; total: number; page: number; size: number; per_record: boolean; records?: any[]; bridge_tab: boolean; not_in_bridge_tabs: { role: string; label: string; rows: number }[]; bridge_rows: number; bridge_machines: number; facets?: { sites: string[]; envs: string[] }; filter?: { os_source: string | null; os_class: string | null; label: string }; filter_rows?: any[]; filter_total?: number }
const { apiFetch } = useApi()
const { guardedFetch } = useGuardedFetch()
const { showToast } = useToast()
const route = useRoute()
const router = useRouter()
const tab = computed({ get: () => String(route.query.tab || 'all'), set: (v: string) => router.replace({ query: { ...route.query, tab: v } }) })
const perRecord = computed({ get: () => route.query.per === '1', set: (v: boolean) => router.replace({ query: { ...route.query, per: v ? '1' : undefined } }) })
const q = ref(String(route.query.q || ''))
const res = ref<Res | null>(null)
const err = ref('')
const loading = ref(false)
const page = computed(() => Number(route.query.page) || 1)
const size = computed(() => Number(route.query.size) || 100)
const sortKey = computed(() => String(route.query.sort || 'no'))
const sortDir = computed<'asc' | 'desc'>(() => (route.query.desc === '1' ? 'desc' : 'asc'))
// 對帳頁 OS 那幾列下鑽（?os_source=facts|guessed|unknown、?os_class=…）：改列逐筆登記，筆數＝對帳頁該列數字
const osSource = computed(() => String(route.query.os_source || ''))
const osClass = computed(() => String(route.query.os_class || ''))
const filtering = computed(() => !!(osSource.value || osClass.value))
// 批次查詢、重複登記是前端附加的頁籤（2.041.84，唯讀）：不是 /api/v2/hosts 的頁籤，請求時一律用 all（頁籤筆數照常取得）
// 2.057.0／2.057.1（V61）：逐筆登記（原舊 /assets 資產查詢）、掃到未登記（原舊 /assets「網路上發現尚未登記的主機」）
const EXTRA_TABS = [{ k: 'records', label: '逐筆登記' }, { k: 'batch', label: '批次查詢' }, { k: 'dups', label: '重複登記' }, { k: 'unreg', label: '掃到未登記' }, { k: 'alive', label: '偵測存活' }]
// 'more'＝「更多」頁籤本身（只列選項），請求一樣用 all
const extraTab = computed(() => (tab.value === 'more' || EXTRA_TABS.some(t => t.k === tab.value) ? tab.value : ''))
const MAIN_TABS = ['all', 'physical', 'vm', 'stale', 'no_cia']
const MORE_HOST_TABS = ['mgmt', 'core', 'missing', 'onboarded', 'vip']
const countOf = (k: string) => res.value?.tabs.find(t => t.key === k)?.count ?? 0
const MORE = computed(() => [...(res.value?.tabs ?? []).filter(t => MORE_HOST_TABS.includes(t.key)).map(t => ({ k: t.key, label: t.label, n: t.count as number | null })),
  ...EXTRA_TABS.map(t => ({ k: t.k, label: t.label, n: null as number | null }))])
const inMore = computed(() => tab.value === 'more' || MORE_HOST_TABS.includes(tab.value) || EXTRA_TABS.some(t => t.k === tab.value))
const shownTab = computed({ get: () => (inMore.value ? 'more' : tab.value), set: (v: string) => { tab.value = v } })
// 要你處理：逾期未偵測、未偵測到、未登錄 CIA（數字＝該頁籤筆數）
const TODO = [{ k: 'stale', text: '台逾期未偵測' }, { k: 'missing', text: '台未偵測到' }, { k: 'no_cia', text: '台沒登錄 CIA' }]
const todo = computed(() => TODO.map(t => ({ ...t, n: countOf(t.k) })).filter(t => t.n > 0))
const concl = computed(() => (res.value ? [`共 ${countOf('all').toLocaleString()} 台`, ...todo.value.map(t => `${t.n.toLocaleString()} ${t.text}`)].join('・') : ''))
// 格子：主值＋灰字（「Linux（虛擬機）」→ 主值 Linux、灰字 虛擬機；排序與匯出仍用原值）
const mainOf = (t: any) => String(t ?? '').replace(/（[^（）]*）$/, '')
const subOf = (t: any) => String(t ?? '').match(/（([^（）]*)）$/)?.[1] ?? ''
const TONE: Record<string, string> = { 運作中: 'good', 逾期未偵測: 'warn', 未偵測到: 'bad' }
const HOST_COLS = [{ k: 'name', label: '主機' }, { k: 'type', label: '類型' }, { k: 'system', label: '業務系統' }, { k: 'where', label: '位置' }, { k: 'status_label', label: '偵測狀態' }, { k: 'onb', label: '納管' }]
const BRIDGE_COLS = [{ k: 'name', label: '主機' }, { k: 'role_label', label: '分類' }, ...HOST_COLS.slice(1)]
// 逐筆登記（OS 下鑽、顯示每筆登記）：6 欄，資產編號／IP 進灰字，機櫃欄只在匯出
const REC_COLS = [{ k: 'machine', label: '主機' }, { k: 'source', label: '來源' }, { k: 'hostname', label: '登記名稱' }, { k: 'os', label: '作業系統' }, { k: 'status', label: '資產狀態' }, { k: 'api_id', label: '業務系統', mono: true }]
const REC_XCOLS = [{ k: 'serial', label: '資產編號' }, { k: 'ip', label: '登記 IP' }, { k: 'rack', label: '機櫃欄' }]
const hostQuery = (extra: Record<string, any> = {}) => ({ tab: extraTab.value ? 'all' : tab.value, per_record: perRecord.value, q: String(route.query.q || '') || undefined,
  os_source: osSource.value || undefined, os_class: osClass.value || undefined,
  sites: String(route.query.sites || '') || undefined, envs: String(route.query.envs || '') || undefined, multi: route.query.multi === '1' || undefined,
  page: page.value, size: size.value, sort: sortKey.value, desc: sortDir.value === 'desc', ...extra })
async function load() {
  loading.value = true
  try {
    res.value = await apiFetch<Res>('/api/v2/hosts', { query: hostQuery() })
    err.value = ''
  } catch (e: any) { err.value = `主機清單載入失敗：${e?.data?.detail ?? e?.message ?? '未知錯誤'}` } finally { loading.value = false }
}
await load()
watch(() => [route.query.tab, route.query.per, route.query.q], () => { selected.value = {}; picked.value = {} })
watch(() => [route.query.tab, route.query.per, route.query.q, route.query.page, route.query.size, route.query.sort, route.query.desc, route.query.os_source, route.query.os_class, route.query.sites, route.query.envs, route.query.multi], load)
// N13（2.043.6）：舊 /hosts 的機房／環境複選、只看多筆登記（網址 ?sites=&envs=&multi=1，可分享；伺服器端篩，分頁與匯出同一份）
const listOf = (k: string) => String(route.query[k] || '').split(',').filter(Boolean)
function togFacet(k: 'sites' | 'envs', v: string) {
  const s = new Set(listOf(k)); s.has(v) ? s.delete(v) : s.add(v)
  router.replace({ query: { ...route.query, [k]: [...s].join(',') || undefined, page: undefined } })
}
const togMulti = () => router.replace({ query: { ...route.query, multi: route.query.multi === '1' ? undefined : '1', page: undefined } })
const facetOn = computed(() => !!(route.query.sites || route.query.envs || route.query.multi))
const clearFacets = () => router.replace({ query: { ...route.query, sites: undefined, envs: undefined, multi: undefined, page: undefined } })
// 機房分三層（使用者 11-04）：主要機房直接成 chip；分公司收進「分公司」下拉；其餘收進「其他」下拉。環境獨立一行。
const MAIN_SITE = /內湖|板橋|敦南|高雄/
const siteGroups = computed(() => {
  const all = res.value?.facets?.sites ?? []
  const main = all.filter(x => MAIN_SITE.test(x))
  const branch = all.filter(x => !main.includes(x) && x.startsWith('分公司'))
  const other = all.filter(x => !main.includes(x) && !branch.includes(x))
  return { main, branch, other }
})
const pickedIn = (xs: string[]) => listOf('sites').filter(x => xs.includes(x))
function pickSite(ev: Event) {
  const el = ev.target as HTMLSelectElement
  if (el.value) togFacet('sites', el.value)
  el.value = ''
}
function search() { router.replace({ query: { ...route.query, q: q.value.trim() || undefined, page: undefined } }) }
function onSort(k: string) {
  const key = k === '__no' ? 'no' : k
  const desc = key === sortKey.value && sortDir.value === 'asc'
  router.replace({ query: { ...route.query, sort: key === 'no' ? undefined : key, desc: desc ? '1' : undefined, page: undefined } })
}
function onPage(p: number, s: number) { router.replace({ query: { ...route.query, page: p > 1 ? String(p) : undefined, size: s !== 100 ? String(s) : undefined } }) }
const server = computed(() => (res.value ? { total: filtering.value ? (res.value.filter_total ?? 0) : res.value.total, page: res.value.page, size: res.value.size, sortKey: sortKey.value === 'no' ? '__no' : sortKey.value, sortDir: sortDir.value } : null))
const TABS = computed(() => [...(res.value?.tabs ?? []).filter(t => MAIN_TABS.includes(t.key)).map(t => ({ k: t.key, label: `${t.label} ${t.count.toLocaleString()}` })),
  { k: 'more', label: tab.value !== 'more' && inMore.value ? `更多：${MORE.value.find(t => t.k === tab.value)?.label ?? ''}` : '更多' }])
const hostXcols = computed(() => [{ k: 'ip', label: 'IP' }, ...(res.value?.bridge_tab ? [{ k: 'unit_records', label: '登記筆數' }, { k: 'u_text', label: 'U 位' }] : [{ k: 'cia', label: 'CIA' }, { k: 'records', label: '登記筆數' }]), ...DETAIL_COLS])
const hasFacet = computed(() => !!(String(route.query.q || '') || facetOn.value))
const clearAllFilters = () => { q.value = ''; router.replace({ query: { ...route.query, q: undefined, sites: undefined, envs: undefined, multi: undefined, page: undefined } }) }
// 位置沒填：後端寫「未填」，畫面與匯出跟其他空欄一樣寫「—」（U140 X23：同一張表兩種寫法）
const deco = (r: Row) => ({ ...r, where: r.where === '未填' ? '' : r.where, u_text: r.u_text === '未填' ? '' : r.u_text, __no: r.no, onb: r.onboarded ? '已納管' : '未納管', cia: r.has_cia ? '已登錄' : '未登錄 CIA' })
const rows = computed(() => (res.value?.rows ?? []).map(deco))
const filterRows = computed(() => (res.value?.filter_rows ?? []).map((r: any) => ({ ...r, __no: r.no })))
const exportFilterRows = async () => ((await apiFetch<Res>('/api/v2/hosts', { query: hostQuery({ page: 1, size: 0 }) })).filter_rows ?? []).map((r: any) => ({ ...r, __no: r.no }))
function clearFilter() { router.replace({ query: { ...route.query, os_source: undefined, os_class: undefined, page: undefined } }) }
const recRows = computed(() => (res.value?.records ?? []).map((r: any) => ({ ...r, __no: r.no })))
const selected = ref<Record<string, boolean>>({})
// 換頁後仍記得勾過的列（伺服器端分頁：其他頁的列不在 rows 裡）
const picked = ref<Record<string, any>>({})
watch([selected, rows], () => {
  const n = { ...picked.value }
  for (const r of rows.value) { if (selected.value[r.uid]) n[r.uid] = r; else delete n[r.uid] }
  picked.value = n
}, { deep: true })
const pickedRows = computed<any[]>(() => Object.values(picked.value))
const host = (r: any) => `/v2/machine/${encodeURIComponent(r.key)}`

// 批次作業
const showOnboard = ref(false)
const showOffline = ref(false)
// VMware 設備（ESXi／vCenter）不可納管（天條）：不送進批次納管，按鈕旁講出排除了幾台（後端 batch_onboard 也會擋）
const vmwarePicked = computed(() => pickedRows.value.filter(r => r.vmware).length)
// U93：OpenShift 節點也不送進批次納管（後端同樣會擋），按鈕旁講出排除了幾台
const ocpPicked = computed(() => pickedRows.value.filter(r => r.ocp && !r.vmware).length)
// 批次納管只送「這一頁看得到、而且勾著」的列（納管會連主機建帳號；別頁／換條件後看不到的勾選不送）
const shownPicked = computed<any[]>(() => (filtering.value || perRecord.value) ? [] : rows.value.filter(r => selected.value[r.uid]))
const onboardIps = computed(() => shownPicked.value.filter(r => !r.vmware && !r.ocp).map(r => (r.ip || '').split(/[,，\s]+/)[0]).filter(Boolean))
// 同一組條件重新讀清單後，原本在這一頁、現在不在的列：勾選剪掉，之後再出現也不復活
let lastPage = { query: '', uids: [] as string[] }
watch(res, () => {
  const query = JSON.stringify(route.query)
  const uids = rows.value.map(r => r.uid)
  if (query === lastPage.query) {
    const gone = lastPage.uids.filter(u => !uids.includes(u))
    if (gone.length) {
      const drop = (o: Record<string, any>) => Object.fromEntries(Object.entries(o).filter(([k]) => !gone.includes(k)))
      picked.value = drop(picked.value); selected.value = drop(selected.value)
    }
  }
  lastPage = { query, uids }
}, { immediate: true })
// 按批次納管：先過 L1 確認，確認過的那一份位址才進納管視窗
const sendIps = ref<string[]>([])
const asking = ref(false)
async function askOnboard() {
  const ips = [...onboardIps.value]
  if (!ips.length || asking.value) return
  asking.value = true
  try {
    const list = await l1Rows(apiFetch, ips, new Map(shownPicked.value.map(r => [(r.ip || '').split(/[,，\s]+/)[0], r.name])))
    if (ips.join() !== onboardIps.value.join()) { showToast('查等級的時候勾選變了，請再按一次', 'warn'); return }
    if (!l1Confirm(list, '納管')) return
    sendIps.value = ips
    showOnboard.value = true
  } finally { asking.value = false }
}
const offlineSerials = computed(() => pickedRows.value.map(r => r.serial))
// 批次偵測存活（2.041.97）：換到「偵測存活」頁籤前先把勾選的序號留下來（換頁籤會清掉勾選）；只傳資產序號，能不能偵測由伺服器決定
const aliveSerials = ref<string[]>([])
const aliveVmware = ref(0)
// 逐筆登記頁籤勾選後「批次偵測存活」：直接帶序號過去（VMware 設備由伺服器排除）
function goAliveSerials(serials: string[]) {
  aliveSerials.value = [...new Set(serials)]
  aliveVmware.value = 0
  router.replace({ query: { tab: 'alive' } })
}
function goAlive() {
  // 偵測存活會連主機：跟批次納管一樣，只帶這一頁看得到的勾選
  aliveSerials.value = [...new Set(shownPicked.value.map(r => r.serial).filter(Boolean))] as string[]
  aliveVmware.value = shownPicked.value.filter(r => r.vmware).length
  tab.value = 'alive'
}
async function addAudit() {
  const racks = [...new Map(pickedRows.value.filter(r => r.room && r.rack).map(r => [`${r.room}|${r.rack}`, { room: r.room, rack: r.rack }])).values()]
  const skip = pickedRows.value.length - pickedRows.value.filter(r => r.room && r.rack).length
  if (!racks.length) { showToast('所選主機都沒有機櫃位置，無法加入機櫃盤點', 'warn'); return }
  if (!window.confirm(`以所選主機所在的 ${racks.length} 個機櫃開始一次機櫃盤點？${skip ? `\n（${skip} 台沒有機櫃位置，不列入）` : ''}`)) return
  try {
    const r = await guardedFetch<{ id: number; racks: number; boxes: number }>('/api/v2/inv/rack/tasks', { method: 'POST', body: { racks } })
    showToast(`已開始機櫃盤點 #${r.id}：${r.racks} 櫃、${r.boxes} 台`, 'success')
    navigateTo({ path: '/v2/inventory/rack', query: { task: String(r.id), tab: 'result' } })
  } catch (e: any) { showToast(`開始盤點失敗：${e?.data?.detail ?? e?.message ?? '未知錯誤'}`, 'error') }
}
function csvCell(v: any) {
  let s = v == null ? '' : String(v)
  if (typeof v === 'string' && /^[=+\-@\t\r]/.test(s)) s = "'" + s   // 防公式注入（審查 B1）：= + - @ Tab CR 開頭的一律當文字
  return /[",\n]/.test(s) ? `"${s.replace(/"/g, '""')}"` : s
}
// 表格的「匯出」：同一支 API、同樣的頁籤／篩選／排序，size=0 拿全部（不只這一頁）；detail=1 另附舊 /hosts 13 欄要的欄（N13）
const exportAllRows = async () => ((await apiFetch<Res>('/api/v2/hosts', { query: hostQuery({ per_record: false, page: 1, size: 0, detail: true }) })).rows ?? []).map(deco)
// N13：舊 /hosts 匯出 13 欄＝主機名、IP、機房、環境、虛實、OS、系統數、VIP、服務、帳號、登記筆數、系統(AP ID)、多重登記(序號｜名稱)；
// 畫面已有的欄照畫面，其餘只在匯出時接在後面
const DETAIL_COLS = [{ k: 'site', label: '機房' }, { k: 'env', label: '環境' }, { k: 'vm_text', label: '虛實' }, { k: 'os', label: 'OS' },
  { k: 'system_count', label: '系統數' }, { k: 'vip_count', label: 'VIP' }, { k: 'service_count', label: '服務' }, { k: 'account_count', label: '帳號' },
  { k: 'api_text', label: '系統(AP ID)' }, { k: 'regs_text', label: '多重登記(序號｜名稱)' }]
const exporting = ref(false)
async function exportCsv() {
  // 項次沿用畫面上的固定編號（找碴 C19）；沒勾選＝整個頁籤（向後端拿全部，不只這一頁）
  // 所選的列也要附 13 欄的明細（N13）：同條件拿全部（detail=1）後只留勾選的（勾選可能跨頁）
  const want = new Set(pickedRows.value.map(r => r.uid))
  let list: any[]
  exporting.value = true
  try { list = await exportAllRows() } catch (e: any) { showToast(`匯出失敗：${e?.data?.detail ?? e?.message ?? '未知錯誤'}`, 'error'); return } finally { exporting.value = false }
  if (want.size) list = list.filter(r => want.has(r.uid))
  list = [...list].sort((a, b) => a.no - b.no)
  const pre = res.value?.bridge_tab ? (({ physical: 'P', vm: 'V', mgmt: 'M' } as Record<string, string>)[tab.value] || 'H') : 'H'
  const head = ['項次', '主機名稱', 'IP', '類型', '業務系統', '位置', '偵測狀態', '納管', 'CIA', '登記筆數', '資產編號', ...DETAIL_COLS.map(c => c.label)]
  const lines = [head.join(',')].concat(list.map(r => [`${pre}${r.no}`, r.name, r.ip, r.type, r.system, r.where, r.status_label, r.onb, r.cia, r.records, r.serial, ...DETAIL_COLS.map(c => r[c.k])].map(csvCell).join(',')))
  const blob = new Blob(['﻿' + lines.join('\n')], { type: 'text/csv;charset=utf-8' })
  const a = document.createElement('a')
  a.href = URL.createObjectURL(blob)
  a.download = `主機查詢_${tab.value}_${new Date().toISOString().slice(0, 10)}.csv`
  a.click()
  URL.revokeObjectURL(a.href)
}
</script>

<template>
  <V2Page v-model="shownTab" :tabs="TABS">
    <template #title><h1 class="h1">2.1 主機查詢</h1></template>
    <template #conclusion>
      <span v-if="res" data-testid="hosts-concl">{{ concl }}</span>
      <InfoNote>一台一列，同一台的多筆登記合併。全部登記台數不等於實體設備＋虛擬機＋管理口，算法見 9.2 數量對帳。</InfoNote>
    </template>
    <template #actions>
      <NuxtLink v-if="isAdmin" :to="{ query: { ...route.query, new: '1' } }" class="btn">新增主機</NuxtLink>
    </template>
    <div v-if="res" class="todo" data-testid="hosts-todo"><b>要你處理<template v-if="todo.length">（{{ todo.length }} 件）</template></b>
      <span v-for="t in todo" :key="t.k" class="it"><span class="sp">{{ t.n.toLocaleString() }} {{ t.text }}</span><NuxtLink class="pbtn" :to="{ query: { tab: t.k } }">查看</NuxtLink></span>
      <span v-if="!todo.length" class="it muted">沒有要你處理的事</span></div>
    <template #tab>
      <!-- 新增主機（V21，2.048.25 起 V2 原生 components/v2/AssetNew.vue）：手動新增、網段掃描納入；三個寫入都是 ADMIN_WRITE，按鈕只給管理員 -->
      <div v-if="route.query.new === '1'" class="newbox">
        <div class="bar"><b>新增主機</b><NuxtLink :to="{ query: { ...route.query, new: undefined } }" class="btn2">收起</NuxtLink></div>
        <ClientOnly><V2AssetNew /></ClientOnly>
      </div>
      <!-- 人員、軟體不另開分頁（待決定 6）。N20：CIA 人員表／軟體表、任意欄位同值＝「逐筆登記」頁籤的條件列（網址 person／software／filter_field） -->
      <div v-if="inMore" class="more" data-testid="hosts-more">
        <NuxtLink v-for="m in MORE" :key="m.k" class="chip" :class="{ on: tab === m.k }" :to="{ query: { tab: m.k } }">{{ m.label }}<i v-if="m.n !== null"> {{ m.n.toLocaleString() }}</i></NuxtLink>
        <span class="sp" />
        <NuxtLink to="/v2/inventory/account" class="lk">帳號盤點</NuxtLink><NuxtLink to="/v2/inventory/software" class="lk">軟體盤點</NuxtLink>
      </div>
      <p v-if="tab === 'more'" class="muted">選上面一項，或<NuxtLink :to="{ query: { tab: 'records' } }">依人員／軟體／欄位值找登記</NuxtLink></p>
      <V2HostBatchLookup v-else-if="extraTab === 'batch'" />
      <V2AssetRecords v-else-if="extraTab === 'records'" @alive="goAliveSerials" />
      <V2HostDuplicates v-else-if="extraTab === 'dups'" />
      <V2HostUnregistered v-else-if="extraTab === 'unreg'" />
      <V2HostAlive v-else-if="extraTab === 'alive'" :serials="aliveSerials" :vmware="aliveVmware" />
      <template v-else>
      <div class="bar">
        <input v-model="q" class="in" placeholder="搜尋主機、IP、資產編號、業務系統、位置" @keydown.enter="search">
        <button type="button" class="btn2" @click="search">搜尋</button>
        <label class="chk"><input v-model="perRecord" type="checkbox"> 顯示每筆登記</label>
        <span class="sp" />
        <span class="muted">已選 {{ pickedRows.length }} 台</span>
        <!-- 三層分離第 4 批（L4）：四顆批次鈕收成一個「批次操作」選單（勾了才有意義），動作本身與送出的內容不變 -->
        <details v-if="!isViewer" class="bmenu" data-testid="hosts-batch-menu">
          <summary class="btn2">批次操作<template v-if="pickedRows.length">（{{ pickedRows.length }} 台）</template></summary>
          <div class="bmenu-in">
            <button v-if="!isViewer" type="button" class="btn2" :disabled="!onboardIps.length || asking" @click="askOnboard">批次納管</button>
            <button v-if="!isViewer" type="button" class="btn2" :disabled="!offlineSerials.length" @click="showOffline = true">標記下線／報廢</button>
            <button v-if="!isViewer && canSee('/v2/inventory/rack')" type="button" class="btn2" :disabled="!pickedRows.length" @click="addAudit">加入盤點</button>
            <button v-if="!isViewer" type="button" class="btn2" :disabled="!shownPicked.length" @click="goAlive">批次偵測存活</button>
          </div>
        </details>
        <span v-if="vmwarePicked" class="warn">VMware 設備 {{ vmwarePicked }} 台不可納管，已排除</span>
        <span v-if="ocpPicked" class="warn" data-test="hosts-ocp-picked">OCP 節點 {{ ocpPicked }} 台不走納管，已排除</span>
        <button v-if="pickedRows.length" type="button" class="btn2" :disabled="exporting" @click="exportCsv">{{ exporting ? '匯出中…' : '匯出所選' }}</button>
        <InfoNote>VMware 設備、OCP 節點（OpenShift）不可納管，勾了也不送出；OCP 節點的資料經叢集 API 讀。標記下線／報廢只記一筆 CIA 待異動，不改台數。加入盤點＝以所選主機的機櫃開始機櫃盤點。偵測存活只試連線、不登入。</InfoNote>
      </div>
      <div v-if="res && !err && !res.bridge_tab && res.facets" class="facets" data-testid="hosts-facets">
      <div class="bar facet">
        <span class="muted flab">機房</span>
        <button v-for="ms in siteGroups.main" :key="'s' + ms" type="button" class="chip" :class="{ on: listOf('sites').includes(ms) }" @click="togFacet('sites', ms)">{{ ms }}</button>
        <select v-if="siteGroups.branch.length" class="fsel" :class="{ on: pickedIn(siteGroups.branch).length }" aria-label="分公司" @change="pickSite">
          <option value="">分公司{{ pickedIn(siteGroups.branch).length ? `（已選 ${pickedIn(siteGroups.branch).length}）` : '' }} ▾</option>
          <option v-for="bs in siteGroups.branch" :key="'b' + bs" :value="bs">{{ listOf('sites').includes(bs) ? '✓ ' : '' }}{{ bs.replace(/^分公司-/, '') }}</option>
        </select>
        <select v-if="siteGroups.other.length" class="fsel" :class="{ on: pickedIn(siteGroups.other).length }" aria-label="其他據點" @change="pickSite">
          <option value="">其他{{ pickedIn(siteGroups.other).length ? `（已選 ${pickedIn(siteGroups.other).length}）` : '' }} ▾</option>
          <option v-for="os in siteGroups.other" :key="'o' + os" :value="os">{{ listOf('sites').includes(os) ? '✓ ' : '' }}{{ os }}</option>
        </select>
        <button v-for="ps in pickedIn([...siteGroups.branch, ...siteGroups.other])" :key="'p' + ps" type="button" class="chip on" :title="'取消 ' + ps" @click="togFacet('sites', ps)">{{ ps }} ✕</button>
      </div>
      <div class="bar facet">
        <span class="muted flab">環境</span>
        <button v-for="e in res.facets.envs" :key="'e' + e" type="button" class="chip" :class="{ on: listOf('envs').includes(e) }" @click="togFacet('envs', e)">{{ e }}</button>
        <button type="button" class="chip" :class="{ on: route.query.multi === '1' }" @click="togMulti">只看多筆登記</button>
        <button v-if="facetOn" type="button" class="chip" @click="clearFacets">✕ 清除條件</button>
      </div>
      </div>
      <p v-if="err" class="err">{{ err }}</p>
      <p v-else-if="loading && !res" class="muted">載入中…</p>
      <template v-else-if="filtering">
        <div class="bar"><b>只看：{{ res?.filter?.label }}（{{ (res?.filter_total ?? 0).toLocaleString() }} 筆）</b>
          <button type="button" class="btn2" @click="clearFilter">清除</button>
          <InfoNote>筆數＝點進來的那個數字（9.2 數量對帳的 OS 各列、資料匯入的非 CIA 來源）；一列是一筆登記。OS 空白、非 CIA 來源含退役登記。</InfoNote></div>
        <V2Table :rows="filterRows" prefix="R" :server="server" unit="筆" :export-all="exportFilterRows" :export-cols="REC_XCOLS" empty="沒有符合的登記" @sort="onSort" @page="onPage" :cols="REC_COLS">
          <template #cell-machine="{ row }"><NuxtLink :to="host(row)"><b>{{ row.machine }}</b></NuxtLink><div class="sm">{{ row.serial }}</div></template>
          <template #cell-hostname="{ row }">{{ row.hostname || '—' }}<div v-if="row.ip" class="sm">{{ row.ip }}</div></template>
        </V2Table>
      </template>
      <template v-else-if="!perRecord">
        <div v-if="res && !res.rows.length && hasFacet" class="empty">沒有符合的主機 <button type="button" class="btn2" @click="clearAllFilters">清除條件</button></div>
        <V2Table v-model:selected="selected" :rows="rows" :prefix="res?.bridge_tab ? (({ physical: 'P', vm: 'V', mgmt: 'M' } as Record<string, string>)[tab] || 'H') : 'H'" selectable row-key="uid" :server="server" unit="台" :export-all="exportAllRows" :export-cols="hostXcols" empty="沒有主機"
                 @sort="onSort" @page="onPage" :cols="res?.bridge_tab ? BRIDGE_COLS : HOST_COLS">
          <template #cell-name="{ row }"><NuxtLink :to="host(row)"><b>{{ row.name }}</b></NuxtLink> <V2OcpTag v-if="row.ocp && !row.vmware" /><div class="sm">{{ row.ip || '—' }}<template v-if="row.records > 1">・{{ row.records }} 筆登記</template></div></template>
          <template #cell-type="{ row }">{{ mainOf(row.type) || '—' }}<div v-if="subOf(row.type)" class="sm">{{ subOf(row.type) }}</div></template>
          <template #cell-where="{ row }">{{ row.where || '—' }}<div v-if="row.u_text && row.u_text !== '未填'" class="sm">{{ row.u_text }}</div></template>
          <template #cell-status_label="{ row }"><span class="tg" :class="TONE[row.status_label] || 'none'" :title="subOf(row.status_label)">{{ mainOf(row.status_label) }}</span></template>
          <template #cell-onb="{ row }">{{ row.onb }}<div v-if="!row.has_cia && !res?.bridge_tab" class="sm">未登錄 CIA</div></template>
        </V2Table>
      </template>
      <V2Table v-else :rows="recRows" prefix="R" :max="500" :export-cols="REC_XCOLS" empty="沒有登記" :cols="REC_COLS">
        <template #cell-machine="{ row }"><NuxtLink :to="host(row)"><b>{{ row.machine }}</b></NuxtLink><div class="sm">{{ row.serial }}</div></template>
        <template #cell-hostname="{ row }">{{ row.hostname || '—' }}<div v-if="row.ip" class="sm">{{ row.ip }}</div></template>
      </V2Table>
      <BatchOnboardModal v-if="showOnboard" :ips="sendIps" @close="showOnboard = false" @done="showOnboard = false; load()" />
      <OfflineMarkModal v-if="showOffline" :serials="offlineSerials" :who="pickedRows.length === 1 ? pickedRows[0].name : ''" @close="showOffline = false" @done="showOffline = false; load()" />
      </template>
    </template>
  </V2Page>
</template>

<style scoped>
.h1 { margin: 0; font-size: 22px; font-weight: 700; }
.chip { font-family: inherit; font-size: 12px; padding: 2px 9px; border-radius: 999px; border: 1px solid var(--border-strong); background: var(--card); color: var(--ink); cursor: pointer; }
.chip.on { background: var(--mint); border-color: var(--brand); color: var(--brand-dark); }
.flab { min-width: 2.5em; }
.fsel { font: inherit; font-size: 12px; padding: 2px 8px; border-radius: 999px; border: 1px solid var(--border-strong); background: var(--card); color: var(--ink); cursor: pointer; }
.fsel.on { background: var(--mint); border-color: var(--brand); color: var(--brand-dark); }
.bar { display: flex; gap: 8px; align-items: center; flex-wrap: wrap; margin-bottom: 10px; font-size: 13px; }
.in { font-family: inherit; font-size: 13px; padding: 5px 10px; border: 1px solid var(--border-strong); border-radius: 8px; min-width: 320px; }
.chk { display: inline-flex; gap: 4px; align-items: center; }
.sp { flex: 1; }
.btn { font-family: inherit; font-size: 14px; padding: 8px 14px; border-radius: 10px; border: 1px solid var(--brand); background: var(--brand); color: var(--type-on); text-decoration: none; }
.btn2 { font-family: inherit; font-size: 13px; padding: 4px 12px; border-radius: 8px; border: 1px solid var(--border-strong); background: var(--card); color: var(--ink); cursor: pointer; }
.btn2:disabled { opacity: .5; cursor: default; }
.muted { color: var(--muted); }
.err { color: var(--bad); }
.warn { color: var(--warn-text); }
.todo { background: var(--card); border: 1px solid var(--border); border-left: 4px solid var(--warn); border-radius: 12px; padding: 6px 12px; font-size: 14px; display: flex; flex-wrap: wrap; gap: 4px 22px; align-items: center; }
.todo .it { display: inline-flex; gap: 8px; align-items: center; }
.facets { display: flex; flex-wrap: wrap; column-gap: 28px; margin-bottom: 10px; }
.facets .bar { margin-bottom: 4px; }
.pbtn { font-size: 13px; padding: 4px 12px; border-radius: 8px; border: 1px solid var(--border-strong); background: var(--card); color: var(--link); text-decoration: none; }
.sm { color: var(--ink-aux); font-size: 12px; }
.tg { display: inline-block; padding: 0 8px; border-radius: 10px; font-size: 12px; background: var(--sub); color: var(--ink-soft); }
.tg.good { background: var(--good-soft); color: var(--brand-dark); }
.tg.warn { background: var(--warn-soft); color: var(--warn-text); }
.tg.bad { background: var(--bad-soft); color: var(--bad); }
.more { display: flex; gap: 6px; align-items: center; flex-wrap: wrap; margin-bottom: 10px; }
.more .chip { text-decoration: none; font-size: 13px; padding: 3px 10px; }
.more .chip i { font-style: normal; color: var(--ink-aux); }
.lk { font-size: 13px; color: var(--link); margin-left: 10px; }
.empty { display: flex; gap: 10px; align-items: center; margin-bottom: 8px; font-size: 13px; color: var(--ink-aux); }
.newbox { border: 1px solid var(--border); border-radius: 12px; background: var(--sub); padding: 10px 14px; margin-bottom: 12px; }
.bmenu { position: relative; display: inline-block; }
.bmenu > summary { cursor: pointer; list-style: none; display: inline-block; }
.bmenu > summary::-webkit-details-marker { display: none; }
.bmenu-in { position: absolute; z-index: 20; top: 100%; left: 0; margin-top: 4px; display: flex; flex-direction: column; gap: 6px; padding: 8px; background: var(--card); border: 1px solid var(--border-strong); border-radius: 10px; box-shadow: var(--shadow); min-width: 150px; }
</style>
