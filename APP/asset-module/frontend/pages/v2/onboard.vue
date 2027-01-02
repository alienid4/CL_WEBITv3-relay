<script setup lang="ts">
import { gapCsvQuery, gapInView, gapView } from '~/utils/scanGapViews'
import { useTabModuleOff } from '~/composables/useTabModuleOff'
import AgentPackagePanel from '~/components/AgentPackagePanel.vue'
import { PRECHECK_MAX, canProbe, failMoveRow, levelOrder } from '~/utils/adoptCollect'
import { adoptHashTarget } from '~/utils/v2LegacyMap'
import { lookupPendingMiss } from '~/utils/hostOnboard'
import type { Miss } from '~/utils/hostOnboard'
// 6.1 納管作業（2.x 第三批）：待納管｜納管失敗｜已納管｜新設備上線｜納管進度｜掃描缺口。
// 只是畫面：納管／收集一律呼叫既有 API 與既有元件（OnboardModal、BatchOnboardModal、WinOnboardModal、RevokeModal、
// WinRevokeModal、一鍵批次自動納管頁），不改任何納管後端邏輯。舊版「納入管理」/adopt 的功能批 23（2.058.x）全部搬進來，
// 舊頁不再使用（/adopt 在 PORTED，一律轉到這裡）。
// 數字口徑：「已納管」＝2.1 主機查詢同一份（v2_hosts.machines）；新設備上線、納管進度＝/api/v2/onboard/*（v2_onboard.py）。
const { canSee } = useNavVisibility()   // 2.118.0（W-U100）：連到被選單管理藏起來的頁就不顯示
definePageMeta({ layout: 'v2' })
// 一鍵批次自動納管（V22）：2.048.14 起 V2 原生（V2BatchAuto），API 與安全步驟不變
// 開始收集（V17，批 23 2.058.3 起 V2 原生 V2AdoptCollect；原本嵌入舊頁 /adopt only="collect"）：端點、body、確認句照舊頁
// 2.047.0（V53）：掃描結果改 V2 原生（V2ScanResults），不再嵌入舊頁
// 收集紀錄（2.011.x，舊版散在納入管理／SAN 頁底的 CollectLog）：全部動作的收集／測連線／納管後收集紀錄，點一列看細節或下載給開發者；只讀
const CollectLogPanel = defineAsyncComponent(() => import('~/components/CollectLog.vue'))
const { apiFetch } = useApi()
const tabOff = useTabModuleOff()     // 掃描缺口／掃描結果的模組停用時，不向後端要它的資料
const route = useRoute()
const router = useRouter()
const { exportTable } = useTableExport()
const errMsg = (e: any) => { const d = e?.data?.detail; return typeof d === 'string' ? d : d?.message ?? e?.message ?? '未知錯誤' }
const q = (k: string) => (typeof route.query[k] === 'string' ? String(route.query[k]) : '')
// 連續兩次 go()（例：清篩選＋換收集方式）時網址還沒換好，第二次要疊在第一次上面，不能從舊網址重組
let pendingQ: Record<string, any> | null = null
watch(() => route.query, () => { pendingQ = null }, { flush: 'sync' })
function go(patch: Record<string, string | undefined>) { pendingQ = { ...(pendingQ ?? route.query), ...patch }; router.replace({ query: pendingQ }) }

// ===== 資料（各頁籤第一次打開才載入；頁籤上的數字在資料載入後顯示）=====
const disp = ref<any>(null); const fails = ref<any>(null); const onb = ref<any>(null); const nd = ref<any>(null); const prog = ref<any>(null); const gaps = ref<any>(null)
const err = reactive<Record<string, string>>({})
// U109：同一個頁籤的資料還在抓時再叫一次（例：背景正在抓納管失敗、使用者剛好切到那個頁籤）→ 等同一支，不重複發請求
const inflight: Record<string, Promise<void> | undefined> = {}
function load(k: string, force = false): Promise<void> {
  const cur = inflight[k]
  if (cur && !force) return cur
  const p = loadOnce(k, force).finally(() => { if (inflight[k] === p) inflight[k] = undefined })
  inflight[k] = p
  return p
}
// 逾時（秒）：清單類的大查詢給 90 秒、頁首兩個輕量數字 60 秒。過了就顯示錯誤與「重試」，不讓畫面永遠「載入中」。
// retry: 0＝逾時後不自動再送一次（預設會重送，等待時間會變兩倍、後端也多算一次）。
const LIST_TIMEOUT_S = 90
const HEAD_TIMEOUT_S = 60
const within = (sec: number) => ({ timeout: sec * 1000, retry: 0 })
const isTimeout = (e: any) => /timeout|aborted/i.test(`${e?.cause?.name ?? ''} ${e?.cause?.message ?? ''} ${e?.message ?? ''}`)
const loadErr = (e: any, sec: number) => (isTimeout(e) ? `載入失敗：超過 ${sec} 秒沒有回應` : `載入失敗：${errMsg(e)}`)
async function loadOnce(k: string, force: boolean) {
  const sec = k === 'failed' ? HEAD_TIMEOUT_S : LIST_TIMEOUT_S
  err[k] = ''
  try {
    if (k === 'pending' && (force || !disp.value)) { disp.value = await apiFetch('/api/v2/onboard/pending', within(sec)); loadLastFail() }   // 只回畫面用到的欄位（找碴 C8：原本 4.4 MB）
    if (k === 'failed' && (force || !fails.value)) fails.value = await apiFetch('/api/onboard/failures', within(sec))
    // 不適用納管清單跟待納管同一支回傳（同一套判定，台數才對得起來）
    if (k === 'special' && (force || !disp.value)) disp.value = await apiFetch('/api/v2/onboard/pending', within(sec))
    if (k === 'lists' && (force || !lists.value)) lists.value = await apiFetch('/api/v2/onboard/lists', within(sec))
    if (k === 'onboarded' && (force || !onb.value)) onb.value = await apiFetch('/api/v2/hosts', { query: { tab: 'onboarded', size: 0 }, ...within(sec) })   // size=0：整個頁籤（2.1 改伺服器端分頁後要明講）
    if (k === 'newdev' && (force || !nd.value)) nd.value = await apiFetch('/api/v2/onboard/new-devices', within(sec))
    if (k === 'progress' && (force || !prog.value)) prog.value = await apiFetch('/api/v2/onboard/progress', within(sec))
    if (k === 'gaps' && !tabOff() && (force || !gaps.value)) gaps.value = await apiFetch('/api/reports/scan-gaps', within(sec))
    err[k] = ''
  } catch (e: any) { err[k] = loadErr(e, sec) }
}
function retry(k: string) { void load(k, true) }
// 三份清單匯出（後端限管理員、留操作紀錄）
const lists = ref<any>(null)
function exportList(kind: 'special' | 'network' | 'owner') {
  const base = ((useRuntimeConfig().public as any).apiBase || '') as string
  window.open(`${base}/api/v2/onboard/lists/${kind}/export`, '_blank')
}
async function releaseLock(r: any) {
  if (!confirm(`解除 ${r.ip}（${r.username}）的鎖定？解除後這台可以再用同一組密碼試一次。`)) return
  try {
    await apiFetch('/api/v2/onboard/lists/owner/release', { method: 'POST', body: { ip: r.ip, username: r.username } })
    await load('lists', true)
  } catch (e: any) { showToast(`解除失敗：${errMsg(e)}`, 'error') }
}
const winBlocked = computed(() => (disp.value?.windows_blocked as string | null | undefined) || '')

// ===== 待納管 =====
const NEXT: Record<string, string> = { needs_agent: '安裝 Push Agent', needs_credential: '執行納管', onboard_failed: '納管失敗，檢視原因', failed: '收集失敗，檢視原因',
  needs_winrm_port: '開通 WinRM（5985）', needs_ssh_port: '開通 SSH（22）', win_pending: '勾選後執行 Windows 納管', import_only: '不通，另有收集方式' }
// U95（2.117.0）：收集方式那排＝後端 pending_tabs（SSH／WinRM／Push Agent＋OCP 收集）；OpenShift 節點歸 OCP 收集，下一步是看叢集、不給納管
const pendTabs = computed<string[]>(() => disp.value?.pending_tabs ?? disp.value?.actionable_tabs ?? [])
const ocpTo = (r: any) => `/v2/arch?tab=ocpdetail${r?.ocp?.cluster ? `&cluster=${encodeURIComponent(r.ocp.cluster)}` : ''}`
const pendRows = computed(() => {
  const d = disp.value
  if (!d) return []
  const act = new Set<string>(pendTabs.value)
  return d.results.filter((r: any) => act.has(r.tab) && r.status !== 'collected').map((r: any, i: number) => ({
    ...r, __no: i + 1, route_label: d.tab_label?.[r.tab] ?? r.tab,
    next: r.tab === 'ocp' ? '看叢集' : r.guide ? guideNext(r.guide) : aixLater(r) ? AIX_LATER : (r.status === 'needs_credential' && r.tab === 'winrm') ? '設定 WinRM 憑證' : (NEXT[r.status] ?? r.status),
    name: r.hostname || r.asset_name || '—', at: (r.collected_at || '').slice(0, 16),
    alive_text: aliveText(aliveNow.value[r.ip] ?? r.alive) }))
})
// U95-R1：待納管總數（頁首、「全部」）只算可處理三條路；OCP 收集是另一份清單、另一顆數字，不加進待納管
// U113：大型主機／儲存設備／網路設備也是另一份清單——「全部」與總數只認後端 actionable_tabs（不在前端另背清單）
const actTabs = computed(() => new Set<string>(disp.value?.actionable_tabs ?? []))
const pendAct = computed(() => pendRows.value.filter((r: any) => actTabs.value.has(r.tab)))
// U113：另有收集方式的列（儲存／網路、AS400…）下一步照收集分派的指路原文（summarize 算好的 guide），連到該收集頁
const guideNext = (g: any) => (g?.how ? `走 ${g.how}` : g?.note || '另有收集方式')
// U113-F3：大型主機裡可佈帳號的 AIX（後端算好的 mainframe_onboardable、走 SSH、沒有指路）這頁暫不給勾，下一步指到舊版納入管理
const aixLater = (r: any) => r.tab === 'mainframe' && r.mainframe_onboardable === true && r.route === 'ssh' && !r.guide
const AIX_LATER = '可納管（AIX）：勾選入口尚未開放'      // 純文字、不給連結（/adopt 已翻新會彈回本頁；主機頁單台納管對 AIX 沒驗過）
const guideTo = (r: any) => (r?.guide?.page ?? null)
// 說明欄：畫面摘要、「⋯」展開、匯出同一個值（OCP 列＝OCP 依據；設備列前面帶廠牌判斷）
// W-FIX-U136：排程／批次自動納管會跳過的（作業系統版本不明／未登記）原因放最前面（人工單台納管照常可做）
const pendMsg = (r: any) => r?.ocp?.why || [r?.auto_skip, r?.vendor?.text, r?.message].filter(Boolean).join('。') || ''
// 說明先顯示冒號前那一句（例：「納管失敗（其他）」），全文點「⋯」展開
// U112（使用者：說明寫小一點、點它再看，欄位讓給 OS）：摘要最多 BRIEF_N 個字，全文點「⋯」展開、匯出仍是全文
const BRIEF_N = 12
const briefMsg = (m: string | null | undefined) => { const t = String(m ?? ''); const i = t.search(/[：:。]/); const h = i > 0 ? t.slice(0, i) : t; return h.length > BRIEF_N ? `${h.slice(0, BRIEF_N)}…` : h }
// U112：OS 欄＝後端 os_text（實測／DYN／CIA 同主機頁那支），旁邊標來源；沒有任何 OS＝「未登記」
const OS_SRC_TAG: Record<string, string> = { 實測: '實測', DYN: 'DYN 預估', CIA: 'CIA 預估' }
const osCell = (r: any) => (r?.os_text ? `${r.os_text}（${OS_SRC_TAG[r.os_source] ?? r.os_source}）` : '未登記')
const osPlain = (r: any) => r?.os_text || '未登記'
// 存活（2.007.13）：預設顯示系統已有的最新證據（掃描／收集／偵測存活），「重新偵測」才即時再測勾選的位址
const aliveNow = ref<Record<string, any>>({})
const aliveText = (a: any) => (a ? `${a.state}（${String(a.at || '').slice(5, 16)}・${a.by}）` : '無資料')
const aliveBusy = ref(false)
const { guardedFetch } = useGuardedFetch()
const { isAdmin, isViewer } = useAuth()     // Q91：納管、批次納管、自動納管、Push Agent 安裝包限管理員（後端另外擋）
const { showToast } = useToast()
// Push Agent 安裝包（2.007.61）：沿用既有 /api/collect/agent-package（建立資產與產生腳本的邏輯都在後端）
const pkgOpen = ref(false)
const pkgIp = ref('')
const pkg = ref<any>(null)
const pkgBusy = ref(false)
let pkgSeq = 0
// 關窗就清掉（裡面有金鑰）；還在取得中的回應也不收
function closePkg() { pkgSeq++; pkgOpen.value = false; pkg.value = null }
async function getPkg() {
  if (pkgBusy.value) return
  if (!/^\d{1,3}(\.\d{1,3}){3}$/.test(pkgIp.value.trim())) { showToast('請輸入正確的 IPv4 位址', 'warn'); return }
  pkgBusy.value = true
  const seq = ++pkgSeq
  try { const r = await guardedFetch<any>('/api/collect/agent-package', { method: 'POST', body: { ip: pkgIp.value.trim() } }); if (seq === pkgSeq) pkg.value = r }
  catch (e: any) { showToast(`取得安裝包失敗：${e?.data?.detail ?? e?.message ?? '請稍後重試'}`, 'error') }
  finally { pkgBusy.value = false }
}
async function recheck() {
  const ips = pickedRows.value.map((r: any) => r.ip)
  if (!ips.length) return
  aliveBusy.value = true
  try {
    const r = await guardedFetch<any>('/api/tools/alive-check/batch', { method: 'POST', body: { ips, scope: '6.1 待納管・重新偵測' } })
    const at = new Date().toLocaleString('sv-SE').slice(0, 16)
    const m = { ...aliveNow.value }
    for (const x of r.items) m[x.ip] = { state: x.result === 'alive' ? '通' : x.result === 'no_response' ? '不通' : '無法判斷', at, by: '偵測存活' }
    aliveNow.value = m
    showToast(`偵測 ${r.summary.total} 台：通 ${r.summary.alive}、不通 ${r.summary.no_response}、無法判斷 ${r.summary.unknown}`, 'success')
  } catch (e: any) { showToast(`偵測失敗：${errMsg(e)}`, 'error') } finally { aliveBusy.value = false }
}
const pendTab = computed(() => q('route'))
// 篩選（2.007.48）：IP／網段（10.99.3、10.99.3.0/24、10.99.3.10-50）＋名稱、開放埠、環境。三個一起生效、都在目前的收集方式頁簽內。
const fQ = ref('')
const fPort = ref(q('port'))
const fEnv = ref(q('env'))
const fRoom = ref(q('room'))
const fLevel = ref(q('level'))     // N19：業務系統等級 L1～L3／未分級／未登記
// U112：OS 篩選（跟環境同一種 ref；另外進網址參數 os=，可分享）
const fOs = ref(q('os'))
// X23：環境／埠／機房／等級也寫進網址（env=、port=、room=、level=），重新整理、分享連結不會掉。
// 網址有帶參數＝照網址；沒帶（切頁籤、點站內連結）＝畫面上的篩選照舊留著、再寫回網址。OS 換清單就清掉（U112 原行為）。
const FACETS = [['env', fEnv], ['port', fPort], ['room', fRoom], ['level', fLevel]] as const
watch(() => route.query, (query) => { for (const [k, f] of FACETS) if (typeof query[k] === 'string' && f.value !== q(k)) f.value = q(k) })
watch(() => q('os'), (v) => { if (v !== fOs.value) fOs.value = v })
watch([fEnv, fPort, fRoom, fLevel, fOs, () => route.query], () => {
  if ((route.path && route.path !== '/v2/onboard') || (q('tab') && q('tab') !== 'pending')) return
  const all = [...FACETS, ['os', fOs] as const]
  if (all.some(([k, f]) => (f.value || '') !== q(k) || route.query[k] === '')) go(Object.fromEntries(all.map(([k, f]) => [k, f.value || undefined])))
})
const ipF = computed(() => ipFilter(fQ.value))
const inTab = (r: any) => (pendTab.value ? r.tab === pendTab.value : actTabs.value.has(r.tab)) &&(!q('ip') || r.ip === q('ip'))
const portsOf = (r: any): string[] => String(r.open_ports ?? '').split(',').map(x => x.trim()).filter(Boolean)
// U112：先套 OS 以外的所有篩選（OS 那排的台數就從這份算），再套 OS——台數＝點下去的列數，同一份 computed
const pendBase = computed(() => pendRows.value.filter((r: any) => inTab(r)
  && rowMatches(ipF.value, r.ip, `${r.name} ${r.hostname ?? ''} ${r.asset_name ?? ''} ${r.biz ?? ''}`)
  && (!fPort.value || (fPort.value === '—' ? !portsOf(r).length : portsOf(r).includes(fPort.value)))
  && (!fEnv.value || r.environment === fEnv.value)
  && (!fRoom.value || r.room === fRoom.value)
  && (!fLevel.value || r.biz_level === fLevel.value)))
const osOf = (r: any) => r.os_group || '未登記'
const hasMeasuredOs = computed(() => pendShown.value.some((r: any) => r.os_source === '實測'))
const pendShown = computed(() => pendBase.value.filter((r: any) => !fOs.value || osOf(r) === fOs.value))
// OS 那排：目前收集方式底下（套了其他篩選）的各 OS 群組＋台數；多的排前面、「未登記」最後；預設只顯示前 OS_TOP 個
const OS_TOP = 8
const osOpts = computed(() => {
  const c = new Map<string, number>()
  for (const r of pendBase.value) c.set(osOf(r), (c.get(osOf(r)) ?? 0) + 1)
  return [...c.entries()].sort((a, b) => (a[0] === '未登記' ? 1 : b[0] === '未登記' ? -1 : b[1] - a[1] || a[0].localeCompare(b[0])))
})
// 任何條件（收集方式、環境、機房、等級、埠、搜尋）變到這個 OS 群組沒有了就自動清掉（不留一個看不到的條件把清單篩成空的）；資料沒載完不清
watch(osOpts, (o) => {
  if (fOs.value && disp.value && !o.some(([k]) => k === fOs.value)) fOs.value = ''
})
const osMore = ref(false)
const osShown = computed(() => {
  const all = osOpts.value
  if (osMore.value || all.length <= OS_TOP) return all
  const top = all.slice(0, OS_TOP)
  const sel = all.find(([k]) => k === fOs.value)
  return sel && !top.includes(sel) ? [...top, sel] : top      // 選中的那個就算排在後面也要看得到
})
const osRest = computed(() => Math.max(0, osOpts.value.length - OS_TOP))
// 「全部」篩不到、但在 OCP 收集清單裡：講出來＋直達（不要說成「沒有待納管」）
// W-AGY-FE：OCP 與大型主機／儲存／網路三份設備清單共用同一段——搜到的位址在「目前這份清單以外」的別份清單 → 講出來＋切過去（搜尋字保留）。
// 「全部」＝只看 actTabs 以外的清單；在某頁籤＝其他頁籤。比對沿用清單本身同一支 rowMatches／ipF。
const searchHit = (r: any) => (!q('ip') || r.ip === q('ip')) && rowMatches(ipF.value, r.ip, `${r.name} ${r.hostname ?? ''} ${r.asset_name ?? ''} ${r.biz ?? ''}`)
// 從別的頁籤帶位址跳進來（例：新設備上線的「4 納管」）：之前留著、會擋住那台的條件拿掉
function dropBlocking(r: any) {
  const ps = portsOf(r)
  const drop: Record<string, undefined> = {}
  const hit: Record<string, boolean> = { env: r.environment === fEnv.value, port: fPort.value === '—' ? !ps.length : ps.includes(fPort.value),
    room: r.room === fRoom.value, level: r.biz_level === fLevel.value, os: osOf(r) === fOs.value }
  for (const [key, f] of [...FACETS, ['os', fOs] as const]) if (f.value && !hit[key]) { f.value = ''; drop[key] = undefined }
  if (fQ.value && !searchHit(r)) fQ.value = ''
  if (Object.keys(drop).length) go(drop)
}
watch(() => q('tab') || 'pending', (t, old) => {
  const r = t === 'pending' && old !== 'pending' && q('ip') ? pendRows.value.find((x: any) => x.ip === q('ip')) : null
  if (r) dropBlocking(r)
})
// 同一頁的 Windows 權限面板點位址：人已經在「待納管」、上面那支（看頁籤切換）接不到。網址換好後清同一套
async function pickWinIp(ip: string) {
  await navigateTo({ query: { tab: 'pending', route: 'winrm', ip } })
  const r = pendRows.value.find((x: any) => x.ip === ip)
  if (r) dropBlocking(r)
}
const otherHit = computed<{ tab: string; n: number; label: string } | null>(() => {
  if (pendShown.value.length || !(q('ip') || fQ.value.trim())) return null
  const c = new Map<string, number>()
  for (const r of pendRows.value) if ((pendTab.value ? r.tab !== pendTab.value : !actTabs.value.has(r.tab)) && searchHit(r)) c.set(r.tab, (c.get(r.tab) ?? 0) + 1)
  const top = [...c.entries()].sort((a, b) => b[1] - a[1])[0]
  return top ? { tab: top[0], n: top[1], label: disp.value?.tab_label?.[top[0]] ?? top[0] } : null
})
const pendCount = (t: string) =>pendRows.value.filter((r: any) => r.tab === t).length
// 下拉選項只列「目前頁簽」裡真的有的埠／環境，附台數（選了不會是空的）
const portOpts = computed(() => {
  const c = new Map<string, number>()
  for (const r of pendRows.value.filter(inTab)) { const ps = portsOf(r); for (const p of (ps.length ? ps : ['—'])) c.set(p, (c.get(p) ?? 0) + 1) }
  return [...c.entries()].sort((a, b) => (a[0] === '—' ? 1 : b[0] === '—' ? -1 : Number(a[0]) - Number(b[0])))
})
const ENV_ORDER = ['正式', '備援', '測試']
const envOpts = computed(() => {
  const c = new Map<string, number>()
  for (const r of pendRows.value.filter(inTab)) c.set(r.environment || '未分類', (c.get(r.environment || '未分類') ?? 0) + 1)
  const rank = (k: string) => { const i = ENV_ORDER.indexOf(k); return i >= 0 ? i : k === '未分類' ? 99 : 50 }
  return [...c.entries()].sort((a, b) => rank(a[0]) - rank(b[0]) || a[0].localeCompare(b[0]))
})
const roomOpts = computed(() => {
  const c = new Map<string, number>()
  for (const r of pendRows.value.filter(inTab)) c.set(r.room || '未知', (c.get(r.room || '未知') ?? 0) + 1)
  return [...c.entries()].sort((a, b) => (a[0] === '未知' ? 1 : b[0] === '未知' ? -1 : b[1] - a[1] || a[0].localeCompare(b[0])))
})
const levelOpts = computed(() => {
  const c = new Map<string, number>()
  for (const r of pendRows.value.filter(inTab)) c.set(r.biz_level || '未登記', (c.get(r.biz_level || '未登記') ?? 0) + 1)
  return levelOrder(c.keys()).map(k => [k, c.get(k)!] as [string, number])
})
// 環境／埠／機房／等級：值在目前收集方式的清單裡根本沒有（網址亂填、資料變了）就清掉；資料沒載完、或不在待納管頁籤不清。
// 依據不套「網址帶位址」：只被位址擋掉的條件留著，走下面「被目前的篩選擋掉」那一行講清楚
const validVals = computed(() => {
  const list = pendRows.value.filter((r: any) => (pendTab.value ? r.tab === pendTab.value : actTabs.value.has(r.tab)))
  return { env: new Set(list.map((r: any) => r.environment || '未分類')), port: new Set(list.flatMap((r: any) => (portsOf(r).length ? portsOf(r) : ['—']))),
    room: new Set(list.map((r: any) => r.room || '未知')), level: new Set(list.map((r: any) => r.biz_level || '未登記')) }
})
watch([validVals, fEnv, fPort, fRoom, fLevel], () => {
  if (!disp.value || (route.path && route.path !== '/v2/onboard') || (q('tab') && q('tab') !== 'pending')) return
  const drop: Record<string, undefined> = {}
  for (const [key, f] of FACETS) if (f.value && !validVals.value[key].has(f.value)) { f.value = ''; drop[key] = undefined }
  if (Object.keys(drop).length) go(drop)     // 網址當下一起拿掉，不然舊網址會把剛清掉的值寫回來
})
const levelTone = (r: any) => ({ L1: 'bad', L2: 'test' } as Record<string, string>)[r.biz_level] ?? 'none'
// U70：有業務系統卻一台都沒分級＝「系統類別對照表（第一／二／三類）」多半還沒匯入；講出來並給去匯入的按鈕
const noLevels = computed(() => levelOpts.value.some(([k]) => k === '未分級') && levelOpts.value.every(([k]) => ['未分級', '未登記'].includes(k)))
// 業務系統點下去看那個系統（只有一個系統時直接進；多個系統進第一個＝等級最高的，其餘在系統頁的關聯看得到）
const bizLink = (r: any) => { const s = (r.biz_systems ?? []).find((x: any) => x.found); return s ? `/v2/system/${encodeURIComponent(s.api_id)}` : null }
// N19：勾到 L1 主機要多確認一次（納管會在主機上建帳號，L1 是最重要的系統）
function l1Ok(rows: any[]): boolean {
  const l1 = rows.filter((r: any) => r.biz_level === 'L1')
  if (!l1.length) return true
  const names = l1.slice(0, 10).map((r: any) => `${r.name || r.hostname || r.ip}（${r.ip}・${r.biz}）`).join('\n')
  return window.confirm(`含 L1 主機 ${l1.length} 台：\n${names}${l1.length > 10 ? `\n…另 ${l1.length - 10} 台` : ''}\n\n確定要繼續納管？`)
}
const envTone = (r: any) => ({ 正式: 'prod', 備援: 'dr', 測試: 'test' } as Record<string, string>)[r.environment] ?? 'none'
const fActive = computed(() => !!(fQ.value.trim() || fPort.value || fEnv.value || fRoom.value || fLevel.value || fOs.value))
function fClear() { fQ.value = ''; fPort.value = ''; fEnv.value = ''; fRoom.value = ''; fLevel.value = ''; fOs.value = '' }
const picked = ref<Record<string, boolean>>({})
// 勾選＝只留目前條件下清單裡的列：任何條件一變（收集方式、搜尋、環境、埠、機房、等級、OS、網址帶位址）不在清單上的勾選當下拿掉，
// 之後清掉條件也不復活；離開「待納管」頁籤整批清掉（跟 AdoptManaged 同一個做法）
watch(pendShown, (rs) => {
  const have = new Set(rs.map((r: any) => r.ip))
  picked.value = Object.fromEntries(Object.entries(picked.value).filter(([ip, v]) => v && have.has(ip)))
})
watch(() => q('tab'), (t) => { if (t && t !== 'pending') picked.value = {} })
const pickedRows = computed(() => pendShown.value.filter((r: any) => picked.value[r.ip]))
// 勾了但不在表格目前這一頁的台數（工具列要講出來）
const pendTable = ref<any>(null)
const pickedOff = computed(() => {
  const on = new Set((pendTable.value?.pageRows ?? []).map((r: any) => r.ip))
  return pickedRows.value.filter((r: any) => !on.has(r.ip)).length
})
// 表格回第 1 頁只看篩選條件；「重新偵測存活」只改存活欄，要留在原來那一頁
const pendPageKey = computed(() => JSON.stringify([pendTab.value, q('ip'), fQ.value, fPort.value, fEnv.value, fRoom.value, fLevel.value, fOs.value]))
const sshPicked = computed(() => pickedRows.value.filter((r: any) => r.tab === 'ssh').map((r: any) => r.ip))
const winPicked = computed(() => pickedRows.value.filter((r: any) => r.tab === 'winrm').map((r: any) => ({ ip: r.ip, hostname: r.hostname, opted_in: Boolean(r.win?.opted_in) })))
// U113-F3（主管 12-16）：只有 SSH、WinRM 頁簽可勾——大型主機（AIX、AS400 都一樣）、儲存、網路設備、OCP 一律不可勾，
// 任何批次鈕都拿不到它們；AIX 入口要等批次視窗平台預設、盤中確認、AIX 不佈 sudoers 驗完才開
const canPick = (r: any) => r.tab === 'ssh' || (r.tab === 'winrm' && !winBlocked.value)
// W-U118：待納管表的欄位定義放在這裡（不寫在模板裡）——寫在模板裡每次頁面任何數字變（頁首納管失敗／已納管數字、上次納管紀錄回來）
// 都會產生新的陣列，表格就把 2～3 千列整張重畫一次（合成庫實測每次約 3 秒、進頁重畫 3～4 次）。內容與原本逐字相同。
const PEND_XCOLS = [{ k: 'os_source', label: 'OS 來源' }]
const PEND_COLS = [{ k: 'ip', label: 'IP', mono: true, link: (r: any) => (r.asset_serial ? `/v2/machine/${encodeURIComponent(r.asset_serial)}` : null) }, { k: 'name', label: '主機名稱／資產名稱' }, { k: 'os_text', label: 'OS', text: osCell, xtext: osPlain }, { k: 'biz', label: '業務系統', link: bizLink }, { k: 'biz_level', label: '等級', tone: levelTone }, { k: 'environment', label: '環境', tone: envTone }, { k: 'room', label: '機房', mono: true }, { k: 'route_label', label: '收集方式' }, { k: 'open_ports', label: '開放埠', mono: true }, { k: 'next', label: '下一步', link: (r: any) => (r.tab === 'ocp' ? ocpTo(r) : guideTo(r)) }, { k: 'alive_text', label: '存活' }, { k: 'at', label: '收集時間', mono: true }, { k: 'message', label: '說明', text: pendMsg, brief: (r: any) => briefMsg(pendMsg(r)) }]
// ===== 批次試密碼、預檢（只看不動）、納管前資訊（批 23，V17 舊頁待納管表那三顆；⚠D2 會登入目標機，但不建帳號、不跑腳本）=====
// 能勾哪幾台＝舊頁 canProbe（要「上次納管失敗」短原因：同一支 POST /api/onboard/audit/latest-by-ip，舊頁載入時也這樣查，只讀）。
// 密碼只在共用視窗（BatchProbeModal／PrecheckModal）裡，送出就清；這頁不碰密碼。
const lastFail = ref<Record<string, any>>({})
const lastFailOk = ref(false)     // 讀不到「上次被 VMware 擋下」就不給勾（fail-closed；舊頁讀不到時照樣給勾——這裡收緊）
const lastFailErr = ref('')       // 讀不到的原因留在按鈕旁邊（審查 P2，2.058.8：不只跳一次通知）
async function loadLastFail() {
  lastFailOk.value = false
  lastFailErr.value = ''
  const ips = [...new Set((disp.value?.results ?? []).map((r: any) => r.ip).filter(Boolean))]
  if (!ips.length) { lastFail.value = {}; lastFailOk.value = true; return }
  try { lastFail.value = await apiFetch('/api/onboard/audit/latest-by-ip', { method: 'POST', body: { ips } }); lastFailOk.value = true }
  catch (e: any) { lastFail.value = {}; lastFailOk.value = false; lastFailErr.value = `上次納管紀錄讀取失敗（批次試密碼／預檢先不給勾）：${errMsg(e)}`; showToast(lastFailErr.value, 'warn') }
}
const probeIps = computed(() => (lastFailOk.value ? pickedRows.value : [])
  .filter((r: any) => canProbe({ ...r, last_fail_short: lastFail.value[r.ip]?.fail?.short ?? null })).map((r: any) => r.ip))
const batchProbeIps = ref<string[] | null>(null)
const precheckIps = ref<string[] | null>(null)
const preinfoIp = ref<string | null>(null)
const onboardIp = ref<string | null>(null)
// U45 ②（2.100.0）：6.1 新設備列「4 納管」直接對那一台開單台納管（選憑證→預覽腳本→確認），帶主機名與序號給視窗頂部摘要
const onboardHost = ref<{ hostname?: string | null; serial?: string | null } | null>(null)
const batchIps = ref<string[] | null>(null)
const winRows = ref<any[] | null>(null)
const showAuto = ref(false)
const showProbe = ref(false)
function after(k: string) { picked.value = {}; failPicked.value = {}; load(k, true); if (k !== 'onboarded') { onb.value = null; void loadOnbTotal() } }   // 納管成功會讓已納管變多：頁首數字跟著重算

// 批次視窗跑完、還在自動貼失敗標籤時就能按「關閉」，那次的 done 送不出來 → 納管失敗頁在關閉時一律清勾選＋重載
// （沒開始就取消也會清：分不出有沒有跑過，寧可重勾，不留著對同一批再送一次密碼）
function batchClosed() { batchIps.value = null; if (tab.value === 'failed') after('failed') }

// ===== 納管失敗 =====
const failRows = computed(() => (fails.value?.items ?? []).filter((r: any) => !r.resolved).map((r: any, i: number) => ({ ...r, __no: i + 1, name: r.hostname || '—', last: (r.last_tried_at || '').slice(0, 16),
  room: r.physical_location || '—', unit: r.department || '—', who: r.contact || r.custodian || '—' })))
const failReason = computed(() => q('reason'))
const failCat = computed(() => q('cat'))     // 失敗類別篩選（帳號密碼／防火牆或網路不通／主機設定／其他）
// X17：原始訊息太長時格子裡只放前 40 個字＋「⋯」，點開看全文；匯出一律全文（V2Table 的 brief 欄）
const failBrief = (m: unknown) => { const s = String(m ?? ''); return s.length > 40 ? `${s.slice(0, 40)}…` : '' }
// 搜尋篩在清單來源上（不用表格自帶的搜尋框：那個只改畫面，篩掉的已勾列仍在送出集合裡）
const failQ = ref('')
const failF = computed(() => ipFilter(failQ.value))
const failShown = computed(() => failRows.value.filter((r: any) => (!failReason.value || r.reason === failReason.value) && (!failCat.value || r.category === failCat.value)
  && failHit(r.ip, [`F${r.__no}`, r.ip, r.name, r.os_class, r.room, r.unit, r.who, r.category, r.reason, r.next_step, r.last, isAdmin.value ? r.message : ''].join(' '))))
// 多個字：位址／網段彼此任一符合（貼多個位址找人）、其他文字彼此全部符合（越打越窄），兩組之間是「而且」——
// 勾全頁就會送重新納管，搜尋結果不可以因為多打一個字而變多
function failHit(ip: string, text: string): boolean {
  const f = failF.value
  const t = text.toLowerCase()
  return (!f.ranges || f.ip(ip)) && f.words.every(w => t.includes(w))
}
const failPicked = ref<Record<string, boolean>>({})
// 勾選＝只留目前清單上的列：原因、搜尋、資料重載後不在清單上的當下拿掉（不復活）；離開「納管失敗」整批清掉（跟待納管同一套）
watch(failShown, (rs) => {
  const have = new Set(rs.map((r: any) => r.ip))
  failPicked.value = Object.fromEntries(Object.entries(failPicked.value).filter(([ip, v]) => v && have.has(ip)))
})
watch(() => q('tab'), (t) => { if (t !== 'failed') failPicked.value = {} })
const failPickedRows = computed(() => failShown.value.filter((r: any) => failPicked.value[r.ip]))
const failSsh = computed(() => failPickedRows.value.filter((r: any) => r.platform !== 'windows'))
const failWin = computed(() => failPickedRows.value.filter((r: any) => r.platform === 'windows'))
const failTable = ref<any>(null)
const failOff = computed(() => {
  const on = new Set((failTable.value?.pageRows ?? []).map((r: any) => r.ip))
  return failPickedRows.value.filter((r: any) => !on.has(r.ip)).length
})
const failPageKey = computed(() => JSON.stringify([failReason.value, failCat.value, failQ.value]))
// 失敗清單本身沒有系統等級：用已納管那支唯讀查詢補上，L1 確認才問得出來。查不到就不給按（fail-closed）
const failBiz = ref<Record<string, any> | null>(null)
const failBizErr = ref('')
let failBizFor: any = null
const HOST_INFO_BATCH = 5000      // 後端一次收得下的位址有上限（20,000），分批送
async function loadFailBiz() {
  const src = fails.value
  failBizFor = src
  failBiz.value = null
  failBizErr.value = ''
  const ips = [...new Set(failRows.value.map((r: any) => r.ip).filter(Boolean))]
  if (!ips.length) { failBiz.value = {}; return }
  try {
    const all: Record<string, any> = {}
    for (let i = 0; i < ips.length; i += HOST_INFO_BATCH) {
      const r = await apiFetch<any>('/api/v2/onboard/host-info', { method: 'POST', body: { ips: ips.slice(i, i + HOST_INFO_BATCH) } })
      if (failBizFor !== src) return      // 清單已經重載：這一輪作廢
      Object.assign(all, r ?? {})
    }
    // 有回來但缺資料（少一台、空物件、null、沒有等級欄位）也算查不到：缺的那台可能就是 L1
    const missing = ips.filter(ip => !all[ip]?.biz_level).length
    if (missing) { failBizErr.value = `有 ${missing} 台查不到系統等級（重新納管先不給按）`; return }
    failBiz.value = all                   // 全部回來才解除停用（缺一批就可能漏掉 L1 確認）
  } catch (e: any) { if (failBizFor === src) failBizErr.value = `系統等級讀取失敗（重新納管先不給按）：${errMsg(e)}` }
}
// 送出前自己再守一次（不靠按鈕停用）：有一台沒有等級就整批不送、也不問
function withLevel(list: any[]): any[] | null {
  if (!list.every(r => failBiz.value?.[r.ip]?.biz_level)) return null
  return list.map(r => ({ ...r, ...failBiz.value![r.ip] }))
}
function failRetrySsh() {
  const rows = withLevel(failSsh.value)
  if (rows && l1Ok(rows)) batchIps.value = rows.map((r: any) => r.ip)
}
function failRetryWin() {
  const rows = withLevel(failWin.value)
  if (rows && l1Ok(rows)) winRows.value = rows.map((r: any) => ({ ip: r.ip, hostname: r.hostname, opted_in: true }))
}
// 改分類（批 23，V17 舊頁納管失敗清單每列的「改分類」）：每列一顆、不用勾選（審查 P2：不可以跟「重新納管」共用勾選），同一個視窗、同一支 /api/adopt/move-tab
const failMove = ref<any[] | null>(null)
// 改分類只動那一台：拿掉它的勾選（沒搬成還留在清單上也一樣），其他勾選保留；重載後不在清單上的由上面那支剪裁
function failMoved() {
  const moved = new Set((failMove.value ?? []).map((r: any) => r.ip))
  failPicked.value = Object.fromEntries(Object.entries(failPicked.value).filter(([ip]) => !moved.has(ip)))
  failMove.value = null
  void load('failed', true)
}

// ===== 已納管 =====
const onbRows = computed(() => (onb.value?.rows ?? []).map((r: any) => ({ ...r, win: /windows/i.test(r.type || '') })))
const revoke = ref<any>(null)
// Codex 1019：非 Windows 不一律當 Linux——登記看得出是 AIX 就傳 aix（RevokeModal 對非 Linux 顯示不支援、不送出；後端另外比對登記平台）
const revokePlatform = (r: any) => (/aix|^\d{4}-\d{2}-\d{2}-\d{4}$/i.test(String(r?.os_text || r?.type || '').trim()) ? 'aix' : 'linux')

// ===== 新設備上線 =====
const ndScope = computed(() => q('scope') || 'new')
const ndStep = computed(() => q('step'))
const ndRows = computed(() => (nd.value?.rows ?? []).filter((r: any) => (ndScope.value === 'all' || r.is_new) && (!ndStep.value || r.next === ndStep.value || (ndStep.value === 'done' && !r.next))))
const MARK = (b: boolean) => (b ? '✓' : '✗')
function stepLink(r: any, k: string): string | null {
  if (r.steps[k]) return null
  const u = ({ registered: `/v2/datafix?tab=cia`, racked: `/v2/machine/${encodeURIComponent(r.serial)}`, scanned: '/v2/onboard?tab=gaps',
    onboarded: `/v2/onboard?tab=pending${r.ip ? '&ip=' + encodeURIComponent(r.ip) : ''}`, golive: `/v2/golive/${encodeURIComponent(r.serial)}` } as Record<string, string>)[k]
  return u && canSee(u) ? u : null
}
const ndTable = computed(() => ndRows.value.map((r: any) => ({ ...r, name: r.hostname || r.serial, s1: MARK(r.steps.registered), s2: MARK(r.steps.racked), s3: MARK(r.steps.scanned), s4: MARK(r.steps.onboarded), s5: MARK(r.steps.golive), first: (r.first_seen || '').slice(0, 10) })))
const canNdOnboard = (r: any) => isAdmin.value && !r.steps?.onboarded && !!String(r.ip || '').trim()
function ndOnboard(r: any) {
  // 一筆登記多個 IP（「a, b」）：用第一個；後端仍會再過天條／退役關卡（VMware 一律擋）
  const ip = String(r.ip || '').split(/[,;／/、\s]+/).map((x: string) => x.trim()).filter(Boolean)[0]
  if (!ip) return
  onboardHost.value = { hostname: r.hostname, serial: r.serial }
  onboardIp.value = ip
}
const ndCount = (k: string) => (nd.value?.rows ?? []).filter((r: any) => (ndScope.value === 'all' || r.is_new) && (k === 'done' ? !r.next : r.next === k)).length

// ===== 納管進度 =====
const progRows = computed(() => (prog.value?.rows ?? []).map((r: any) => ({ family: r.family, scope: r.server ? '納入目標' : '另有收集方式', n_all: r.n_all, n_online: r.n_online,
  n_onboarded: r.n_onboarded, n_online_onboarded: r.n_online_onboarded, gap: r.n_online - r.n_online_onboarded, pct: r.pct })))
const drill = ref<any>(null)
watch(() => [q('fam'), q('kind')], async ([f, k]) => {
  if (!f || !k) { drill.value = null; return }
  try { drill.value = await apiFetch('/api/v2/onboard/progress/drill', { query: { family: f, kind: k } }) } catch (e: any) { err.progress = `清單載入失敗：${errMsg(e)}` }
}, { immediate: true })
const dUrl = (fam: string, kind: string) => `/v2/onboard?tab=progress&fam=${encodeURIComponent(fam)}&kind=${kind}`
const obsRows = computed(() => (prog.value?.observed.by_family ?? []).map((r: any) => ({ ...r, missing_n: r.total - r.observed_count, pct: prog.value?.observed.observed_count ? r.pct : '無資料' })))

// ===== 掃描缺口 =====
const gapRows = computed(() => (gaps.value?.rows ?? []).map((r: any, i: number) => ({ ...r, __no: i + 1 })).filter((r: any) => gapInView(r, gapView(q('gk'))) && (q('l3') !== '1' || r.level3_machines > 0))   // 跟 CSV 匯出（後端 view=、level3=）同一個判斷
  .map((r: any) => ({ ...r, loc: r.location || '—', env: r.environment || '—', last_ok: (r.last_ok_scan || '').slice(0, 16) || '—' })))
function exportGaps() {
  // N12／V69：跟舊附件一樣含人工標註、預計台數、備註（申請說明要用）
  exportTable('掃描缺口', ['項次', '網段', '標註', '預計台數', '備註', '機房', '環境', '用途', 'VLAN', '位址數', '狀況', '建議', '登記資產（台）', '最近掃通'],
    gapRows.value.map((r: any) => [`G${r.__no}`, r.cidr, r.note_label ?? '', r.expected_hosts ?? '', r.note ?? '', r.loc, r.env, r.purpose ?? '', r.vlan ?? '', r.addresses, r.kind, r.advice, r.registered_machines, r.last_ok]))
}
// V69：舊版 CSV 申請附件（後端同一支匯出，欄位格式不變；「預期不通」頁籤時一併列）
function exportGapsCsv() {
  const base = ((useRuntimeConfig().public as any).apiBase || '') as string
  const p = new URLSearchParams(gapCsvQuery(q('gk')))
  if (q('l3') === '1') p.set('level3', '1')     // 2.078.0：只看 Level 3＝後端 filter_rows(level3=True)，CSV 列＝畫面列
  window.open(`${base}/api/reports/scan-gaps/export?${p.toString()}`, '_blank')
}
// V69 掃描機看得到哪些環境：2.084.16（三層分離 M16）搬到 ⚙ 系統設定 › 收集 › 掃描可見環境（components/v2/ScanGapVisibility.vue）

const TABS = computed(() => [
  { k: 'collect', label: '開始收集' },
  { k: 'classify', label: '改分類與標籤' },
  { k: 'pending', label: `待納管${disp.value ? ' ' + pendAct.value.length : ''}` },
  { k: 'failed', label: `納管失敗${fails.value ? ' ' + failRows.value.length : ''}` },
  { k: 'onboarded', label: `已納管${onb.value ? ' ' + onb.value.rows.length : ''}` },
  { k: 'newdev', label: '新設備上線' }, { k: 'life', label: '新設備生命週期' }, { k: 'progress', label: '納管進度' }, { k: 'collectlog', label: '收集紀錄' },
  { k: 'gaps', label: `掃描缺口${gaps.value ? ' ' + gaps.value.summary.gap_segments : ''}` },
  { k: 'special', label: `不適用納管${disp.value ? ' ' + (disp.value.special?.length ?? 0) : ''}` },
  { k: 'lists', label: '待辦清單' },
  { k: 'funnel', label: '納管漏斗' }, { k: 'scan', label: '掃描結果' }, { k: 'diag', label: '掃描診斷' }])
const tab = computed({ get: () => (TABS.value.some(t => t.k === q('tab')) ? q('tab') : 'pending'), set: (v: string) => router.replace({ query: { tab: v } }) })
// H5：12 個頁籤收成 6 組（頁籤上限 6）。舊網址 ?tab=xxx 全部照舊可用——tab 還是原本那 12 個值，只是畫面上先選「組」，組內再用小切換。
const GROUPS = [
  { k: 'pending', label: '待納管', subs: ['pending', 'special'] },
  { k: 'failed', label: '納管失敗', subs: ['failed', 'lists'] },
  { k: 'onboarded', label: '已納管', subs: ['onboarded'] },
  { k: 'newdev', label: '新設備', subs: ['newdev', 'life', 'funnel'] },
  { k: 'progress', label: '進度與缺口', subs: ['progress', 'gaps', 'scan', 'diag'] },
  { k: 'tools', label: '收集工具', subs: ['collect', 'classify', 'collectlog'] },
]
const groupOf = (t: string) => GROUPS.find(g => g.subs.includes(t))?.k ?? 'pending'
// 待納管／納管失敗兩組的第二個子頁是清單，組名照舊帶第一個子頁的台數
const groupTabs = computed(() => GROUPS.map(g => ({ k: g.k, label: g.subs.length === 1 || g.k === 'pending' || g.k === 'failed' ? (TABS.value.find(t => t.k === g.subs[0])?.label ?? g.label) : g.label })))
const group = computed({ get: () => groupOf(tab.value), set: (g: string) => { if (g !== group.value) tab.value = GROUPS.find(x => x.k === g)?.subs[0] ?? 'pending' } })
const subTabs = computed(() => (GROUPS.find(g => g.k === group.value)?.subs ?? []).map(k => TABS.value.find(t => t.k === k)!).filter(Boolean))
// 待納管（約 1 萬個位址的收集結果）與新設備上線（約 5 千台）資料量大，只在瀏覽器載入，不塞進伺服器端產生的頁面
const CLIENT_ONLY = ['pending', 'newdev', 'special']
if (!CLIENT_ONLY.includes(tab.value)) await load(tab.value)
// C2（2.083.2）：頁首一行「待納管・納管失敗・已納管」——數字跟各頁籤同一套判定（點了就到那個頁籤）
const onbTotal = ref<number | null>(null)
// 各區塊各自載入：頁首兩個輕量數字（納管失敗、已納管台數）跟目前頁籤同時抓、誰先回來誰先顯示，
// 慢的那一塊不擋其他塊。最重的「待納管」整份清單不是目前頁籤時，等目前頁籤回來才抓（U109：不跟它搶後端）。
async function loadHeadLight() {
  await Promise.all([
    !fails.value && tab.value !== 'failed' ? load('failed') : Promise.resolve(),
    !onb.value && tab.value !== 'onboarded' ? loadOnbTotal() : Promise.resolve(),
  ])
}
// 每週收集一行狀態（V2WeeklyCollectTodo）等目前頁籤載完才打 /api/collect/dispatch/weekly，不跟首屏搶資料庫
const firstLoaded = ref(false)
onMounted(async () => {
  const head = loadHeadLight()
  try { if (CLIENT_ONLY.includes(tab.value)) await load(tab.value) } finally { firstLoaded.value = true }
  if (!disp.value && tab.value !== 'pending') await load('pending')
  await head
})
// W-U118：還在抓顯示「…」、抓失敗才顯示「—」（以前抓的時候就是「—」，看起來像沒有資料）
const onbTotalErr = ref(false)
async function loadOnbTotal() {
  onbTotalErr.value = false
  try { onbTotal.value = (await apiFetch<any>('/api/v2/onboard/onboarded-count', within(HEAD_TIMEOUT_S))).total ?? null } catch { onbTotal.value = null; onbTotalErr.value = true /* 頁首數字拿不到就顯示「—」＋重試 */ }
}
const headOnb = computed(() => (onb.value ? onbRows.value.length : onbTotal.value))
// 舊 /adopt#onboarded 這類書籤：伺服器端轉址看不到 #，瀏覽器帶著 # 落到這裡（沒指定 tab 時）——換成對應的 V2 頁籤（批 23，2.058.9）
onMounted(() => { if (q('tab') || !route.hash) return; const a = adoptHashTarget(route.hash); if (a) navigateTo({ path: a.path, query: a.query }, { replace: true }) })
watch(tab, (t) => load(t))
watch([() => fails.value, tab, isAdmin], () => {
  if (tab.value === 'failed' && isAdmin.value && fails.value && failBizFor !== fails.value) void loadFailBiz()
}, { immediate: true })
// 待納管篩不到時（2.069.3）：這個 IP／主機名其實已納管、或在納管失敗分頁，要講出來（不要只說「沒有待納管的位址」）。
// 判斷＝唯讀查既有 API：GET /api/v2/machine?q=（已納管，同 2.1 主機查詢）、GET /api/onboard/failures（同納管失敗分頁）；見 utils/hostOnboard.lookupPendingMiss
const miss = ref<(Miss & { q: string }) | null>(null)
const missCache: { failures?: any } = {}      // 納管失敗清單同一頁只抓一次（按「重新查詢」才清掉重抓）
const missRetry = ref(0)
function missAgain() { missCache.failures = undefined; missRetry.value++ }
let missTimer: ReturnType<typeof setTimeout> | null = null
let missSeq = 0
// W-U110：搜尋字在「沒套其他篩選」的全部待納管列有符合、但被環境／機房／等級／埠／收集方式擋掉 → 直接講被擋掉（用已載入的資料，不打請求）。
// 比對沿用清單本身同一支 rowMatches／ipF；OCP 另有 ocpHit 提示，不重複算。
// 只算「按清除篩選後真的會出現」的列：在「全部」只算 actTabs 的列；在某頁籤只算該頁籤的列（別份清單的列走 otherHit）。
const blockedN = computed(() => (!pendShown.value.length && (q('ip') || fQ.value.trim())
  ? pendRows.value.filter((r: any) => (pendTab.value ? r.tab === pendTab.value : actTabs.value.has(r.tab)) && searchHit(r)).length : 0))
// 清篩選：人在 OCP／設備頁籤就留在原頁籤；在「全部」／ssh／winrm／agent 照舊（回「全部」）
// 切到別份清單前先清掉環境／機房／等級／埠／OS：這些條件在別份清單裡可能一筆都沒有，帶過去會再看到 0 筆（搜尋字保留）
function clearFacets() { fPort.value = ''; fEnv.value = ''; fRoom.value = ''; fLevel.value = ''; fOs.value = '' }
// 「切到另一份清單」的連結：有套篩選的才在網址帶空值＝清掉（不在點擊時另外改網址，免得蓋掉這次換頁）
const dropFacets = () => Object.fromEntries(([['env', fEnv], ['port', fPort], ['room', fRoom], ['level', fLevel], ['os', fOs]] as const).filter(([, f]) => f.value).map(([k]) => [k, '']))
function unblock() { clearFacets(); if (pendTab.value && actTabs.value.has(pendTab.value)) go({ route: undefined }) }
// 「可到主機頁直接納管」只在上次收集結果明確屬於「走得了主機頁納管」的狀態才寫（判不出來＝不寫，fail-closed；VMware、儲存等另有方式的不寫）
const HOST_ONBOARD_OK = ['待佈身分', '待裝 Agent', '待納管', '納管失敗', '收集失敗', '待開 WinRM', '待開 SSH']
const canHostOnboard = (m: any) => HOST_ONBOARD_OK.includes(String(m?.result ?? ''))
watch([() => tab.value, () => !!disp.value, () => pendShown.value.length, () => (q('ip') || fQ.value).trim(), missRetry, () => blockedN.value + (otherHit.value?.n ?? 0)], ([t, ready, n, text, , blocked]) => {
  if (missTimer) { clearTimeout(missTimer); missTimer = null }
  const seq = ++missSeq
  if (t !== 'pending' || !ready || n > 0 || !text || blocked > 0) { miss.value = null; return }
  missTimer = setTimeout(async () => {
    const r = await lookupPendingMiss(apiFetch, String(text), missCache)
    if (seq === missSeq) miss.value = { ...r, q: String(text) }
  }, 400)
}, { immediate: true })
// ===== 標註網段（2.007.56，舊版「掃描缺口報表 → 人工標註」翻新）：勾選一或多段，選一種標註＋預計台數＋備註，存到既有的 /api/reports/scan-gaps/note =====
const GAP_KINDS = [
  { key: 'unused', label: '目前沒在使用', hint: '網路組先開好、裡面還沒有機器。標了就收起來' },
  { key: 'policy', label: '政策不掃', hint: '例：DMZ，內網不得主動連線。標了就收起來，稽核要問時查得到' },
  { key: 'pending', label: '等開通', hint: '該通、申請中——留在畫面上追蹤' },
  { key: 'watch', label: '盯著', hint: '先不處理但別收起來' },
]
const gapPicked = ref<Record<string, boolean>>({})
// 同一套勾選規則：標註只寫「目前清單上、已勾」的段。頁面搜尋篩表格與勾選；匯出附件／CSV 仍照頁籤（跟以前一樣不受搜尋影響）
const gapQ = ref('')
const gapShown = computed(() => {
  const words = gapQ.value.trim().toLowerCase().split(/\s+/).filter(Boolean)
  if (!words.length) return gapRows.value
  return gapRows.value.filter((r: any) => {
    const hay = [`G${r.__no}`, r.cidr, r.note_label, r.expected_hosts, r.note, r.loc, r.env, r.purpose, r.vlan, r.addresses, r.kind, r.advice, r.registered_machines, r.last_ok].join(' ').toLowerCase()
    return words.every(w => hay.includes(w))
  })
})
watch(gapShown, (rs) => {
  const have = new Set(rs.map((r: any) => r.cidr))
  gapPicked.value = Object.fromEntries(Object.entries(gapPicked.value).filter(([k, v]) => v && have.has(k)))
})
watch(() => q('tab'), (t) => { if (t !== 'gaps') gapPicked.value = {} })
const gapPickedRows = computed(() => gapShown.value.filter((r: any) => gapPicked.value[r.cidr]))
const gapTable = ref<any>(null)
const gapOff = computed(() => {
  const on = new Set((gapTable.value?.pageRows ?? []).map((r: any) => r.cidr))
  return gapPickedRows.value.filter((r: any) => !on.has(r.cidr)).length
})
const gapPageKey = computed(() => JSON.stringify([q('gk'), q('l3'), gapQ.value]))
const gStatus = ref('')
const gExpect = ref('')
const gNote = ref('')
const gBusy = ref(false)
async function saveGapNote() {
  const rows = gapPickedRows.value
  if (!rows.length) { showToast('請先勾選要標註的網段', 'warn'); return }
  if (!gStatus.value && !window.confirm(`沒有選任何標註種類——會「清除」勾選的 ${rows.length} 段的標註，確定？`)) return
  gBusy.value = true
  let ok = 0
  const bad: string[] = []
  for (const r of rows) {
    try {
      await guardedFetch('/api/reports/scan-gaps/note', { method: 'PUT', body: { cidr: r.cidr, status: gStatus.value, note: gNote.value, expected_hosts: gExpect.value === '' ? null : Number(gExpect.value) } })
      ok++
    } catch (e: any) { bad.push(`${r.cidr}：${errMsg(e)}`) }
  }
  showToast(bad.length ? `完成 ${ok} 段、失敗 ${bad.length} 段（${bad[0]}）` : `已標註 ${ok} 段`, bad.length ? 'warn' : 'success')
  gapPicked.value = {}
  gaps.value = await apiFetch('/api/reports/scan-gaps')
  gBusy.value = false
}
</script>

<template>
<div>
  <V2Page v-model="group" :tabs="groupTabs" width="wide">
    <template #title><h1 class="h1">6.1 納管作業</h1></template>
    <template #conclusion>
      <div class="bar" data-test="ob-head">
        <span>待納管 <NuxtLink :to="{ query: { tab: 'pending' } }"><b data-test="ob-head-pending">{{ disp ? pendAct.length : err.pending ? '—' : '…' }}</b></NuxtLink></span>
        <span>・納管失敗 <NuxtLink :to="{ query: { tab: 'failed' } }"><b :class="{ bad: failRows.length }">{{ fails ? failRows.length : err.failed ? '—' : '…' }}</b></NuxtLink></span>
        <span>・已納管 <NuxtLink :to="{ query: { tab: 'onboarded' } }"><b data-test="ob-head-onboarded">{{ headOnb ?? (onbTotalErr || err.onboarded ? '—' : '…') }}</b></NuxtLink></span>
        <InfoNote>本頁的納管、批次納管、Windows 納管、撤銷納管沿用既有功能（同樣的檢查、備份、紀錄）。開始收集（掃網段、自動選路）在「開始收集」頁籤。</InfoNote>
      </div>
      <!-- W-U96b：每週整片收集一行狀態＋要你處理（沒事不展開） -->
      <ClientOnly><V2WeeklyCollectTodo :ready="firstLoaded" /></ClientOnly>
    </template>
    <template #tab="slotArg">
      <div v-if="subTabs.length > 1" class="bar subtabs" data-test="subtabs">
        <button v-for="t in subTabs" :key="t.k" type="button" class="chip" :class="{ on: tab === t.k }" :data-sub="t.k" @click="tab = t.k">{{ t.label }}</button>
      </div>
      <p v-if="err[tab]" class="err" data-test="ob-tab-err">{{ err[tab] }} <button type="button" class="lb" data-test="ob-tab-retry" @click="retry(tab)">重試</button></p>
      <p v-if="tab !== 'pending' && err.pending && !disp" class="err" data-test="ob-head-pending-err">待納管台數{{ err.pending }} <button type="button" class="lb" @click="retry('pending')">重試</button></p>
      <p v-if="tab !== 'failed' && err.failed && !fails" class="err" data-test="ob-head-failed-err">納管失敗台數{{ err.failed }} <button type="button" class="lb" @click="retry('failed')">重試</button></p>
      <p v-if="tab !== 'onboarded' && onbTotalErr && !onb" class="err" data-test="ob-head-onboarded-err">已納管台數讀取失敗 <button type="button" class="lb" @click="loadOnbTotal">重試</button></p>

      <!-- 待納管 -->
      <template v-if="slotArg?.moduleOff" />
      <ClientOnly v-else-if="tab === 'collect'"><V2AdoptCollect /></ClientOnly>
      <ClientOnly v-else-if="tab === 'classify'"><V2AdoptClassify /></ClientOnly>
      <ClientOnly v-else-if="tab === 'collectlog'"><V2Embed><CollectLogPanel title="收集失敗與收集紀錄" :start-open="true" /></V2Embed></ClientOnly>

      <template v-else-if="tab === 'pending' && disp">
        <div class="bar">
          <NuxtLink class="chip" :class="{ on: !pendTab }" to="/v2/onboard?tab=pending" data-test="pend-tab-all">全部 {{ pendAct.length }}</NuxtLink>
          <template v-for="(t, i) in pendTabs" :key="t">
            <span v-if="!actTabs.has(t) && (i === 0 || actTabs.has(pendTabs[i - 1]))" class="route-sep" data-test="pend-sep"><i class="vbar" />另有收集方式</span>
            <NuxtLink class="chip" :class="{ on: pendTab === t }" :data-test="`pend-tab-${t}`" :to="`/v2/onboard?tab=pending&route=${t}`">{{ disp.tab_label[t] }} {{ pendCount(t) }}</NuxtLink>
          </template>
          <span v-if="q('ip')" class="muted">只看 {{ q('ip') }} <NuxtLink to="/v2/onboard?tab=pending">清除</NuxtLink></span>
          <span class="muted">最新收集 {{ (disp.merged?.latest || disp.run?.finished_at || '').slice(0, 16) }}</span>
          <InfoNote>資料是 {{ disp.merged?.run_count ?? 1 }} 次收集合併後的結果。存活＝系統已有的最新證據：網路掃描看到（或該網段之後掃描沒看到＝不通）、收集時有開放埠、或有人按過偵測存活；括號是時間與來源。要即時再測，勾選後按「重新偵測存活」（只測勾選的位址，結果記成偵測報告）。待納管＝所有收集合併後（每個位址取最新一次），走 SSH、WinRM、Push Agent 且還沒收到資料的位址（一個位址一列）；「全部」與頁首的待納管數字只算這三類。大型主機（AIX／AS400）、儲存設備、網路設備各自一份清單、不算進待納管：這三份都不給勾選：AIX 可佈帳號的這頁暫不提供納管，下一步連到舊版納入管理；AS400、儲存、網路設備下一步連到各自的收集頁。VMware（ESXi／vCenter，不論被歸到哪一類）與其他另有收集方式的不列在這裡。OCP 收集＝OpenShift 節點，另一份清單、不算進待納管：不納管、不建帳號、不給勾選，資料經叢集 API 唯讀讀取（⚙ 系統設定 › 外部整合 › OCP 叢集 API）；下一步「看叢集」到該座叢集的逐台明細。疑似設備・待確認：作業系統只有虛擬平台填的泛稱類型、沒有實測（例如 Other Linux (64-bit)），另一份清單、不算進待納管、不給勾選、不給納管，搬移分類也不解除；首頁的作業系統統計仍把它算在 Linux。</InfoNote>
        </div>
        <!-- 17 主項 G1：舊 2-1 WinRM 頁簽上方的「Windows 收集權限」一行（同一個元件、同一支唯讀 API），V2 放在 WinRM 路線 -->
        <div v-if="disp.special?.length || disp.counts?.os_unknown" class="bar">
          <NuxtLink v-if="disp.special?.length" class="lb" to="/v2/onboard?tab=special" data-test="pend-special-link">另有 {{ disp.special.length }} 台不適用納管（特殊系統）</NuxtLink>
          <span v-if="disp.counts?.os_unknown" class="muted" data-test="pend-os-unknown">待納管中 {{ disp.counts.os_unknown }} 台作業系統判不出來</span>
          <InfoNote>只納管 Red Hat、CentOS、Rocky、Debian。其他系統（含 OCP 節點、VMware、設備型 Linux）不列入待納管、不能勾。作業系統欄空白或只寫「Linux」的判不出來，照列在待納管，登入後讀 /etc/os-release 再判，不是這四種就不建帳號。</InfoNote>
        </div>
        <p v-if="winBlocked && (pendTab === 'winrm' || !pendTab)" class="muted" data-test="pend-win-blocked">{{ winBlocked }}</p>
        <ClientOnly v-if="pendTab === 'winrm'"><V2Embed><WinPermPanel @pick-ip="pickWinIp" /></V2Embed></ClientOnly>
        <div class="bar">
          <!-- C2：日常兩顆；SSH 勾 1 台走單台納管（可看逐步），勾多台走批次 -->
          <button v-if="isAdmin" type="button" class="btn" data-test="pend-ssh" :disabled="!sshPicked.length" @click="l1Ok(pickedRows.filter((r: any) => r.tab === 'ssh')) && (sshPicked.length === 1 ? (onboardIp = sshPicked[0]) : (batchIps = sshPicked))">納管 SSH（{{ sshPicked.length }}）</button>
          <button v-if="isAdmin" type="button" class="btn" :disabled="!winPicked.length" @click="l1Ok(pickedRows.filter((r: any) => r.tab === 'winrm')) && (winRows = winPicked)">Windows 納管（{{ winPicked.length }}）</button>
          <button v-if="!isAdmin && !isViewer" type="button" class="btn2" :disabled="!pickedRows.length || aliveBusy" @click="recheck">{{ aliveBusy ? '偵測中…' : `重新偵測存活（${pickedRows.length}）` }}</button>
          <template v-if="pickedRows.length"><span :class="pickedOff ? 'offpage' : 'muted'" data-test="pend-picked">已勾 {{ pickedRows.length }} 台<template v-if="pickedOff">，其中 {{ pickedOff }} 台不在這一頁</template></span><button type="button" class="lb" data-test="pend-picked-clear" @click="picked = {}">全部取消</button></template>
          <InfoNote v-if="isAdmin">納管 SSH：勾 1 台走單台納管（逐步看結果）；勾 2 台以上走批次納管。</InfoNote>
        </div>
        <p v-if="isAdmin && lastFailErr" class="err" data-test="pend-lastfail-err">{{ lastFailErr }}</p>
        <!-- H6：日常只留上面四顆；測試／試探／安裝包類收進「進階工具」（條件、請求、確認句一律原樣） -->
        <details class="adv" data-test="pend-adv">
          <summary>更多</summary>
          <div class="bar">
          <button v-if="isAdmin" type="button" class="btn2" :disabled="!pickedRows.length || aliveBusy" @click="recheck">{{ aliveBusy ? '偵測中…' : `重新偵測存活（${pickedRows.length}）` }}</button>
          <button v-if="isAdmin" type="button" class="btn2" data-test="pend-probe" :disabled="!probeIps.length" @click="batchProbeIps = probeIps">批次試密碼（{{ probeIps.length }}）</button>
          <button v-if="isAdmin" type="button" class="btn2" data-test="pend-precheck" :disabled="!probeIps.length || probeIps.length > PRECHECK_MAX" title="只看不動：唯讀登入一次，不改任何設定" @click="precheckIps = probeIps">預檢 {{ probeIps.length }} 台</button>
          <button type="button" class="btn2" data-test="pend-preinfo" :disabled="pickedRows.length !== 1" @click="preinfoIp = pickedRows[0].ip">納管前資訊</button>
            <InfoNote>批次試密碼：同一個帳號、一兩組候選密碼，回報哪一組登得進去——不建帳號、不跑腳本，密碼用完即清。預檢：唯讀登入一次，用一鍵納管同一份判斷說這台能不能納管，一次最多 {{ PRECHECK_MAX }} 台。兩個都只對「要憑證、走 SSH」的列（VMware／儲存／網路、上次被 VMware 擋下的不給）。納管前資訊：只讀資料庫裡已知的線索，不連線。</InfoNote>
          <button v-if="isAdmin" type="button" class="btn2" @click="showAuto = !showAuto">{{ showAuto ? '收起' : '一鍵批次自動納管（測試環境）' }}</button>
          <button v-if="isAdmin" type="button" class="btn2" @click="pkgOpen = true">Push Agent 安裝包</button>
          <button v-if="isAdmin" type="button" class="btn2" data-test="pend-sshprobe" @click="showProbe = !showProbe">{{ showProbe ? '收起 SSH 測連線' : 'SSH 測連線' }}</button>
          </div>
        </details>
        <ClientOnly><div v-if="showAuto" class="embed"><V2BatchAuto /></div></ClientOnly>
        <!-- H10（2.086.1）：從 9.1 資料品質搬來（納管前測連線，同一個元件） -->
        <ClientOnly><div v-if="isAdmin && showProbe" class="embed" data-test="pend-sshprobe-panel"><SshProbe /></div></ClientOnly>
        <BatchProbeModal v-if="isAdmin && batchProbeIps" :ips="batchProbeIps" @close="batchProbeIps = null" />
        <PrecheckModal v-if="isAdmin && precheckIps" :ips="precheckIps" @close="precheckIps = null" />
        <PreinfoPanel v-if="preinfoIp" :ip="preinfoIp" @close="preinfoIp = null" @pick-tag="(t: string) => { preinfoIp = null; router.replace({ query: { tab: 'classify', ctag: t } }) }" @precheck="(ip: string) => { preinfoIp = null; if (isAdmin) precheckIps = [ip]; else showToast('預檢只給管理員', 'warn') }" />
        <div class="bar">
          <b>環境</b>
          <button type="button" class="chip" :class="{ on: !fEnv }" @click="fEnv = ''">全部</button>
          <button v-for="[e, n] in envOpts" :key="e" type="button" class="chip env" :class="['env-' + envTone({ environment: e }), { on: fEnv === e }]" @click="fEnv = fEnv === e ? '' : e">{{ e }} {{ n }}</button>
        </div>
        <div class="bar" data-test="pend-os-bar">
          <b>OS</b>
          <button type="button" class="chip" :class="{ on: !fOs }" data-test="pend-os-all" @click="fOs = ''">全部</button>
          <button v-for="[o, n] in osShown" :key="o" type="button" class="chip" :class="{ on: fOs === o }" :data-test="`pend-os-${o}`" @click="fOs = fOs === o ? '' : o">{{ o }} {{ n }}</button>
          <button v-if="osRest" type="button" class="lb" data-test="pend-os-more" @click="osMore = !osMore">{{ osMore ? '收起 ▴' : '更多 OS ▾' }}</button>
          <InfoNote v-if="hasMeasuredOs" data-test="pend-measured-note">標「實測」的 OS 可能來自同一台機器的其他位址或帳號盤點，不一定是這個位址自己收到的。</InfoNote>
          <InfoNote>OS：已納管收到的＝實測；還沒收到的先用 DYN（RVTools）預估，沒有再用 CIA 登記預估（登記常是 VMware 設定的類型，例如「(64-bit)」，不是實測）。跟主機頁同一份。台數＝套用上面其他篩選後的列數。</InfoNote>
        </div>
        <div class="bar fbar">
          <input v-model="fQ" class="fin" type="search" placeholder="IP／網段／名稱（例：10.99.3、10.99.3.0/24、10.99.3.10-50）" aria-label="IP／網段／名稱">
          <select v-model="fPort" class="fsel" aria-label="開放埠">
            <option value="">開放埠：全部</option>
            <option v-for="[p, n] in portOpts" :key="p" :value="p">{{ p === '—' ? '沒有開放埠' : `有開 ${p}` }}（{{ n }}）</option>
          </select>
          <select v-model="fRoom" class="fsel" aria-label="機房">
            <option value="">機房：全部</option>
            <option v-for="[m, n] in roomOpts" :key="m" :value="m">{{ m }}（{{ n }}）</option>
          </select>
          <select v-model="fLevel" class="fsel" aria-label="等級">
            <option value="">等級：全部</option>
            <option v-for="[m, n] in levelOpts" :key="m" :value="m">{{ m }}（{{ n }}）</option>
          </select>
          <button v-if="fActive" type="button" class="btn2" @click="fClear">清除篩選</button>
          <span class="muted">符合 {{ pendShown.length }} 筆<template v-if="fActive">／此頁簽共 {{ pendRows.filter(inTab).length }} 筆</template></span>
          <InfoNote>IP／網段欄：打 10.99.3 就是 10.99.3.0～255 整段（不會抓到 10.99.30）；也可以打 10.99.3.0/24、10.99.3.10-50、完整 IP，多段用空白或逗號分開。打的不是 IP 就比對主機名稱／資產名稱。環境、機房：已登記的機器用資產登記的，沒登記的看它落在網段配置表哪一段（取最小那一段）；兩邊都沒有環境就是「未分類」、沒有機房就是「未知」。匯出的是篩完的結果。</InfoNote>
        </div>
        <p v-if="noLevels" class="muted" data-test="pend-nolevel">等級全是「未分級」：分級資料都還沒進來
          <NuxtLink v-if="isAdmin" class="lb" to="/v2/settings?st=import&src=sys_class">去匯入</NuxtLink><span v-else>（請管理員匯入）</span>
          <InfoNote>等級依序看：①業務系統的分級（「⚙ 系統設定 › 資料 › 資料匯入」的「系統類別對照表」，或在 3.1 進某個系統單獨設定）②CIA 登記的系統類別 ③CIA 的「群組名稱」（例：H2-第二類系統設備＝L2） ④最新一份「伺服器資料彙整表」這台 IP 的「系統等級」欄（同一頁匯入）。寫「第一類／S1」＝L1，依此類推；群組名稱不是第幾類的直接寫群組名稱（H4-測試設備→「測試設備」、H9-IT 管理性系統→「IT 管理性系統」）；都沒有才是未分級。業務系統名稱來自「業務系統對照表」，沒匯入時先用 CIA 的資產名稱。</InfoNote></p>
        <p v-if="blockedN" class="muted" data-test="pend-blocked">符合的有 {{ blockedN }} 筆，被目前的篩選擋掉。<button type="button" class="lb" data-test="pend-unblock" @click="unblock">清除篩選</button></p>
        <p v-else-if="otherHit" class="muted" :data-test="otherHit.tab === 'ocp' ? 'pend-ocp-hit' : 'pend-other-hit'">
          <template v-if="otherHit.tab === 'ocp'">符合的 {{ otherHit.n }} 筆是 OpenShift 節點，在 </template><template v-else>符合的 {{ otherHit.n }} 筆在「{{ otherHit.label }}」清單，</template>
          <NuxtLink :to="{ query: { tab: 'pending', route: otherHit.tab, ...(q('ip') ? { ip: q('ip') } : {}), ...dropFacets() } }" data-test="pend-other-go">{{ otherHit.tab === 'ocp' ? 'OCP 收集' : `切到「${otherHit.label}」` }}</NuxtLink></p>
        <p v-else-if="miss" class="muted" data-test="pend-miss">
          <template v-if="miss.state === 'onboarded'">{{ miss.q }} 已納管，不在待納管。<NuxtLink :to="`/v2/machine/${encodeURIComponent(miss.key || miss.q)}`">看主機</NuxtLink>・<NuxtLink to="/v2/onboard?tab=onboarded">已納管清單</NuxtLink></template>
          <template v-else-if="miss.state === 'stale'">{{ miss.q }} 已納管但收集過期（超過 7 天沒連上），不在待納管。請到主機頁按「收集全部」。<NuxtLink :to="`/v2/machine/${encodeURIComponent(miss.key || miss.q)}`">前往主機頁</NuxtLink></template>
          <template v-else-if="miss.state === 'failed'">{{ miss.q }} 在納管失敗分頁<template v-if="miss.reason">（{{ miss.reason }}）</template>，不在待納管。<NuxtLink to="/v2/onboard?tab=failed">前往納管失敗</NuxtLink></template>
          <template v-else-if="miss.state === 'candidates'">「{{ miss.q }}」對到 {{ miss.n }} 筆登記（{{ (miss.names || []).join('、') }}{{ (miss.n || 0) > (miss.names || []).length ? '…' : '' }}），這個條件分不出是哪一台，待納管清單沒有列出它們。<NuxtLink :to="`/v2/hosts?q=${encodeURIComponent(miss.q)}`">到主機查詢看</NuxtLink></template>
          <template v-else-if="miss.state === 'vmware'"><span data-test="pend-miss-vmware">{{ miss.q }} 是 VMware 設備，VMware 設備不納管，不列在這份清單（資料由 vCenter 匯入）。</span><NuxtLink :to="`/v2/machine/${encodeURIComponent(miss.key || miss.q)}`">看主機</NuxtLink></template>
          <template v-else-if="miss.state === 'registered'">資產庫有這台（<NuxtLink :to="`/v2/machine/${encodeURIComponent(miss.key || miss.q)}`">{{ miss.name }}</NuxtLink>），未納管；<template v-if="miss.covErr">不在待納管清單（上次收集結果查詢失敗：{{ miss.covErr }}）。</template><template v-else-if="miss.never">還沒有任何一輪收集探過它<template v-if="miss.ip">（{{ miss.ip }}）</template>。</template><template v-else>上次收集（{{ String(miss.at || '').slice(5, 16) }}<template v-if="miss.covIpGuess || (miss.n || 0) > 1">，位址 {{ miss.ip }}</template>）結果是「{{ miss.result }}」，不屬於待納管。<template v-if="canHostOnboard(miss)">可到主機頁直接納管。</template></template></template>
          <template v-else-if="miss.state === 'hostCount'">主機查詢有 {{ miss.n }} 筆符合「{{ miss.q }}」（<NuxtLink :to="`/v2/hosts?q=${encodeURIComponent(miss.q)}`">到主機查詢看</NuxtLink>）；這份清單只列收集後判定可納管（SSH／WinRM／Push Agent）、還沒納管的位址。</template>
          <template v-else-if="miss.state === 'error'"><span class="err" data-test="pend-miss-err">狀態查詢失敗（{{ miss.err }}），不能確認「{{ miss.q }}」是不是已納管或在納管失敗。</span> <button type="button" class="lb" data-test="pend-miss-retry" @click="missAgain">重新查詢</button></template>
          <template v-else>資產庫沒有登記符合「{{ miss.q }}」的主機；待納管清單也沒有。</template>
          <span v-if="miss.failErr && (miss.state === 'registered' || miss.state === 'candidates')" class="err" data-test="pend-miss-fail-err"> 納管失敗清單查不到（{{ miss.failErr }}），不能確認它是不是在納管失敗。<button type="button" class="lb" data-test="pend-miss-fail-retry" @click="missAgain">重新查詢</button></span>
        </p>
        <V2Table ref="pendTable" v-model:selected="picked" :rows="pendShown" prefix="P" row-key="ip" selectable :can-select="canPick" header-clears-all :max="100" :progressive="200" :search="false" :page-reset-key="pendPageKey" select-all-title="勾選＝本頁全部；取消＝清掉全部勾選（含其他頁）" empty="沒有待納管的位址"
                 :export-cols="PEND_XCOLS" :cols="PEND_COLS">
          <template #cell-biz="{ row }"><V2BizLinks :systems="(row as any).biz_systems" :text="(row as any).biz" /></template>
          <template #cell-name="{ row }">{{ (row as any).name }} <V2OcpTag v-if="(row as any).tab === 'ocp'" :cluster="(row as any).ocp?.cluster" :to="ocpTo(row)" data-test="pend-ocp-tag" /></template>
        </V2Table>
      </template>

      <!-- 納管失敗 -->
      <template v-else-if="tab === 'special' && disp">
        <div class="bar">
          <span class="muted">共 {{ disp.special?.length ?? 0 }} 台，不算進待納管</span>
          <button v-if="isAdmin" type="button" class="btn2" data-test="special-export" @click="exportList('special')">匯出 Excel</button>
        </div>
        <V2Table :rows="(disp.special || []).map((r: any, i: number) => ({ ...r, __no: i + 1 }))" prefix="X" row-key="ip" :max="3000" empty="沒有不適用納管的位址"
                 :cols="[{ k: 'group', label: '分類' }, { k: 'ip', label: 'IP', mono: true, link: (r: any) => `/v2/machine/${encodeURIComponent(r.asset_serial || r.ip)}` }, { k: 'hostname', label: '主機名稱' }, { k: 'os_text', label: '作業系統' }, { k: 'room', label: '機房', mono: true }, { k: 'environment', label: '環境' }, { k: 'why', label: '為什麼不納管', brief: (r: any) => failBrief(r.why) }]" />
      </template>

      <template v-else-if="tab === 'lists' && lists">
        <h3>防火牆待開清單（依網段）</h3>
        <div class="bar">
          <span class="muted">{{ lists.network.length }} 個網段</span>
          <button v-if="isAdmin" type="button" class="btn2" data-test="network-export" @click="exportList('network')">匯出 Excel</button>
        </div>
        <V2Table :rows="lists.network.map((r: any, i: number) => ({ ...r, __no: i + 1 }))" prefix="W" row-key="subnet" :max="3000" empty="目前沒有因網路不通而失敗的紀錄"
                 :cols="[{ k: 'subnet', label: '網段', mono: true }, { k: 'count', label: '台數', mono: true }, { k: 'ports', label: '要開的埠', mono: true }, { k: 'source', label: '來源（收集端）', mono: true }, { k: 'ips', label: '目的位址', brief: (r: any) => failBrief(r.ips) }]" />
        <h3>找負責人清單（密碼已改）</h3>
        <div class="bar">
          <span class="muted">{{ new Set(lists.owner.map((r: any) => r.ip)).size }} 台</span>
          <button v-if="isAdmin" type="button" class="btn2" data-test="owner-export" @click="exportList('owner')">匯出 Excel</button>
          <InfoNote>這些台的密碼被目標機拒絕過；同一組密碼系統不會再試。拿到新密碼後直接輸入納管即可；確定原密碼沒錯才按「解除」。不儲存密碼。</InfoNote>
        </div>
        <V2Table :rows="lists.owner.map((r: any, i: number) => ({ ...r, __no: i + 1, op: '' }))" prefix="M" row-key="ip" :max="3000" empty="沒有密碼被拒的主機"
                 :cols="[{ k: 'ip', label: 'IP', mono: true }, { k: 'username', label: '登入帳號' }, { k: 'hostname', label: '主機名稱' }, { k: 'unit', label: '使用單位' }, { k: 'who', label: '窗口' }, { k: 'state', label: '狀態' }, { k: 'tried', label: '被拒密碼組數', mono: true }, { k: 'first_at', label: '第一次', mono: true }, { k: 'last_at', label: '最後一次', mono: true }, { k: 'op', label: '操作', text: () => '' }]">
          <template #cell-op="{ row }"><button v-if="isAdmin" type="button" class="lb" data-test="owner-release" @click="releaseLock(row)">解除</button></template>
        </V2Table>
      </template>

      <template v-else-if="tab === 'failed' && fails">
        <div class="bar" data-test="fail-cats">
          <span class="muted">失敗類別</span>
          <NuxtLink class="chip" :class="{ on: !failCat && !failReason }" to="/v2/onboard?tab=failed">全部 {{ failRows.length }}</NuxtLink>
          <NuxtLink v-for="(n, k) in fails.summary.by_category" :key="k" class="chip" :class="{ on: failCat === k }" :to="`/v2/onboard?tab=failed&cat=${encodeURIComponent(String(k))}`">{{ k }} {{ failRows.filter((r: any) => r.category === k).length }}</NuxtLink>
        </div>
        <div class="bar">
          <span class="muted">失敗原因</span>
          <NuxtLink v-for="(n, k) in fails.summary.by_reason" :key="k" class="chip" :class="{ on: failReason === k }" :to="`/v2/onboard?tab=failed&reason=${encodeURIComponent(String(k))}`">{{ k }} {{ failRows.filter((r: any) => r.reason === k).length }}</NuxtLink>
          <InfoNote>最近一次納管嘗試失敗、之後尚未成功的主機（任何入口的納管都算）。重新納管會再走一次相同檢查。</InfoNote>
        </div>
        <div class="bar">
          <button v-if="isAdmin" type="button" class="btn" data-test="fail-retry-ssh" :disabled="!failBiz || !failSsh.length" @click="failRetrySsh">重新納管（{{ failSsh.length }}）</button>
          <button v-if="isAdmin" type="button" class="btn" data-test="fail-retry-win" :disabled="!failBiz || !failWin.length || !!winBlocked" :title="winBlocked" @click="failRetryWin">Windows 重新納管（{{ failWin.length }}）</button>
          <span v-if="isAdmin && failBiz === null && !failBizErr" class="muted" data-test="fail-biz-loading">系統等級讀取中…</span>
          <template v-if="failPickedRows.length"><span :class="failOff ? 'offpage' : 'muted'" data-test="fail-picked">已勾 {{ failPickedRows.length }} 台<template v-if="failOff">，其中 {{ failOff }} 台不在這一頁</template></span><button type="button" class="lb" data-test="fail-picked-clear" @click="failPicked = {}">全部取消</button></template>
        </div>
        <p v-if="isAdmin && failBizErr" class="err" data-test="fail-biz-err">{{ failBizErr }} <button type="button" class="lb" data-test="fail-biz-retry" @click="loadFailBiz">重新查詢</button></p>
        <div class="bar fbar">
          <input v-model="failQ" class="fin" type="search" placeholder="IP／網段／名稱／窗口" aria-label="搜尋失敗清單">
          <span class="muted">符合 {{ failShown.length }} 筆</span>
          <InfoNote>位址或網段可一次貼多個（空白或逗號分開），任一符合；其他文字要全部符合；兩種一起打＝兩邊都要符合。</InfoNote>
        </div>
        <V2AdoptMove v-if="failMove" :rows="failMove" @done="failMoved" @close="failMove = null" />
        <V2Table v-model:selected="failPicked" ref="failTable" :rows="failShown" prefix="F" row-key="ip" selectable header-clears-all :max="3000" :search="false" :page-reset-key="failPageKey" select-all-title="勾選＝本頁全部；取消＝清掉全部勾選（含其他頁）" empty="沒有納管失敗"
                 :cols="[{ k: 'ip', label: 'IP', mono: true, link: (r: any) => `/v2/machine/${encodeURIComponent(r.asset_serial || r.ip)}` }, { k: 'name', label: '主機名稱' }, { k: 'os_class', label: '作業系統大類' }, { k: 'room', label: '機房', mono: true }, { k: 'unit', label: '使用單位' }, { k: 'who', label: '窗口' }, { k: 'category', label: '失敗類別' }, { k: 'reason', label: '失敗原因' }, ...(isAdmin ? [{ k: 'message', label: '原始訊息', w: 240, brief: (r: any) => failBrief(r.message) }] : []), { k: 'who_next', label: '下一步找誰', w: 220, brief: (r: any) => failBrief(r.who_next) }, { k: 'next_step', label: '下一步' }, { k: 'fail_count', label: '失敗次數', mono: true }, { k: 'last', label: '最近嘗試', mono: true }, { k: 'op', label: '操作', text: () => '' }]">
          <template #cell-op="{ row }"><button type="button" class="lb" data-test="fail-move" @click="failMove = [failMoveRow(row)]">改分類</button></template>
        </V2Table>
      </template>

      <!-- 已納管（批 23 第 7 片：收集全部、改分類、匯出搬自舊頁「已納管主機」） -->
      <template v-else-if="tab === 'onboarded' && onb">
        <V2AdoptManaged :rows="onbRows" @revoke="(r: any) => { revoke = r }" @changed="after('onboarded')" @onboard="(ip: string) => { onboardIp = ip }" @batch-onboard="(ips: string[]) => { batchIps = ips }" @win-onboard="(rs: any[]) => { winRows = rs }" />
      </template>

      <!-- 新設備上線 -->
      <template v-else-if="tab === 'newdev' && nd">
        <div class="bar">
          <NuxtLink class="chip" :class="{ on: ndScope === 'new' }" :to="`/v2/onboard?tab=newdev&scope=new`">近 {{ nd.new_days }} 天新出現 {{ nd.new_total }}</NuxtLink>
          <NuxtLink class="chip" :class="{ on: ndScope === 'all' }" :to="`/v2/onboard?tab=newdev&scope=all`">全部進行中 {{ nd.total }}</NuxtLink>
          <span class="sep" />
          <NuxtLink class="chip" :class="{ on: !ndStep }" :to="`/v2/onboard?tab=newdev&scope=${ndScope}`">全部步驟</NuxtLink>
          <NuxtLink v-for="s in nd.steps" :key="s.key" class="chip" :class="{ on: ndStep === s.key }" :to="`/v2/onboard?tab=newdev&scope=${ndScope}&step=${s.key}`">停在{{ s.label }} {{ ndCount(s.key) }}</NuxtLink>
          <NuxtLink class="chip" :class="{ on: ndStep === 'done' }" :to="`/v2/onboard?tab=newdev&scope=${ndScope}&step=done`">五步完成 {{ ndCount('done') }}</NuxtLink>
          <InfoNote>每台五步：CIA 登記 → 上架（有機櫃位置，虛擬機免）→ 網路偵測（掃描或收集帳號連線過）→ 納管（收集帳號 7 天內連線成功）→ 上線檢查（上線前檢查表已通過）。✗ 可點，直接到該步驟的處理頁面。新出現＝登記或第一次被掃到在 {{ nd.new_days }} 天內。退役、報廢、豁免設備不列。</InfoNote>
        </div>
        <V2Table :rows="ndTable" prefix="N" :max="3000" empty="沒有符合的設備"
                 :cols="[{ k: 'name', label: '主機名稱', link: (r: any) => `/v2/machine/${encodeURIComponent(r.serial)}` }, { k: 'ip', label: 'IP', mono: true }, { k: 's1', label: '1 CIA 登記', link: (r: any) => stepLink(r, 'registered') }, { k: 's2', label: '2 上架', link: (r: any) => stepLink(r, 'racked') }, { k: 's3', label: '3 網路偵測', link: (r: any) => stepLink(r, 'scanned') }, { k: 's4', label: '4 納管', link: (r: any) => stepLink(r, 'onboarded') }, { k: 's5', label: '5 上線檢查', link: (r: any) => stepLink(r, 'golive') }, { k: 'next_label', label: '下一步' }, { k: 'first', label: '首次出現', mono: true }, { k: 'stuck_days', label: '停留（天）', mono: true }, { k: 'room', label: '機房', mono: true }, { k: 'unit', label: '使用單位' }, { k: 'op', label: '操作', text: () => '' }]">
          <template #cell-op="{ row }"><button v-if="canNdOnboard(row)" type="button" class="lb" data-test="nd-onboard" @click="ndOnboard(row)">4 納管</button></template>
        </V2Table>
      </template>

      <!-- 納管進度 -->
      <template v-else-if="tab === 'progress' && prog">
        <template v-if="drill">
          <div class="bar"><NuxtLink to="/v2/onboard?tab=progress">‹ 返回</NuxtLink><b>{{ drill.label }}</b><span class="muted">{{ drill.rows.length }} 台</span></div>
          <V2Table :rows="drill.rows" prefix="D" :max="5000" empty="這一類沒有主機" :cols="[{ k: 'name', label: '主機名稱', link: (r: any) => `/v2/machine/${encodeURIComponent(r.key)}` }, { k: 'ip', label: 'IP', mono: true }, { k: 'type', label: '類型' }, { k: 'status_label', label: '偵測狀態' }, { k: 'onboarded', label: '已納管' }, { k: 'last_seen', label: '最後偵測', mono: true }, { k: 'system', label: '業務系統' }]" />
        </template>
        <template v-else>
          <dl class="kv">
            <dt>納管覆蓋率</dt><dd><b>{{ prog.server.pct }}%</b><div class="sm">已納管 {{ prog.server.onboarded }}／運作中 {{ prog.server.online }} 台</div></dd>
            <dt>目標</dt><dd>{{ prog.target_pct }}%　尚差 {{ prog.server.gap_to_target }} 台</dd>
            <dt>連線涵蓋率</dt><dd><template v-if="prog.observed.observed_count"><b>{{ prog.observed.pct }}%</b><div class="sm">近 {{ prog.observed.days }} 天有連線 {{ prog.observed.observed_count }}／現役 {{ prog.observed.total }} 台</div></template>
              <template v-else>無資料<InfoNote>近 {{ prog.observed.days }} 天沒有任何一台回報連線觀察（需已納管並收集服務資料）。這是功能還沒有資料，不是涵蓋率 0%。</InfoNote></template></dd>
          </dl>
          <div class="meter"><i :style="{ width: Math.min(100, prog.server.pct) + '%' }" /><span class="tgt" :style="{ left: prog.target_pct + '%' }" /></div>
          <InfoNote label="算法">納管覆蓋率＝運作中（偵測狀態，存在可信度達門檻）的 {{ prog.server_families.join('、') }} 主機中已納管的比例。網路設備、儲存、虛擬化平台、管理介面另有收集方式。目標百分比（目前 {{ prog.target_pct }}%）可在系統設定修改。全部已納管 {{ prog.onboarded_total }} 台在「已納管」頁籤。連線涵蓋率＝連線推論的收集涵蓋率（現役機器近 N 天有連線觀察）。</InfoNote>
          <h3 class="h3">納管覆蓋率（依作業系統大類）</h3>
          <V2Table :rows="progRows" prefix="R" :cols="[{ k: 'family', label: '作業系統大類' }, { k: 'scope', label: '範圍' }, { k: 'n_all', label: '登記（台）', mono: true, link: (r: any) => dUrl(r.family, 'all') }, { k: 'n_online', label: '運作中（台）', mono: true, link: (r: any) => dUrl(r.family, 'online') }, { k: 'n_online_onboarded', label: '運作中已納管（台）', mono: true }, { k: 'gap', label: '運作中未納管（台）', mono: true, link: (r: any) => dUrl(r.family, 'online_not_onboarded') }, { k: 'n_onboarded', label: '已納管（台）', mono: true, link: (r: any) => dUrl(r.family, 'onboarded') }, { k: 'pct', label: '覆蓋率 %', mono: true }]" />
          <h3 class="h3">連線涵蓋率（依作業系統大類）</h3>
          <V2Table :rows="obsRows" prefix="O" :cols="[{ k: 'family', label: '作業系統大類' }, { k: 'total', label: '現役（台）', mono: true }, { k: 'observed_count', label: '有連線觀察（台）', mono: true }, { k: 'missing_n', label: '無連線觀察（台）', mono: true }, { k: 'pct', label: '涵蓋率 %', mono: true }]" />
          <p class="muted small">連線觀察累積 {{ prog.observed.cumulative_days }} 天{{ prog.observed.month_end_crossed ? '・已跨月底' : '・尚未跨月底' }}<InfoNote v-if="!prog.observed.month_end_crossed">月底才跑的批次作業，連線要跨過月底才看得到。</InfoNote></p>
          <details class="more"><summary>更多</summary><NuxtLink v-if="canSee('/v2/incident')" to="/v2/incident?tab=impact" data-test="prog-impact">影響範圍查詢（4.1）</NuxtLink></details>
        </template>
      </template>

      <!-- 掃描缺口 -->
      <!-- 納管漏斗（舊版 /pipeline）與掃描結果（舊版 /scan-results）：直接嵌入既有畫面，寫入動作（就地納管、下線、標非納管）沿用原元件 -->
      <!-- 新設備生命週期（2.043.10，V72：舊版 /lifecycle）：每台停在哪一步、卡多久，資料在瀏覽器載入 -->
      <ClientOnly v-else-if="tab === 'life'"><V2Lifecycle /></ClientOnly>
      <!-- 納管漏斗：2.053.0 起 V2 原生（V2Funnel，V41）；寫入沿用原元件與原 API -->
      <ClientOnly v-else-if="tab === 'funnel'"><V2Funnel /></ClientOnly>
      <ClientOnly v-else-if="tab === 'scan'"><V2ScanResults /></ClientOnly>
      <ClientOnly v-else-if="tab === 'diag'"><V2ScanDiagnosis /></ClientOnly>

      <template v-else-if="tab === 'gaps' && gaps">
        <div class="bar">
          <NuxtLink class="chip" :class="{ on: !q('gk') }" to="/v2/onboard?tab=gaps">掃不到的段 {{ gaps.summary.gap_segments }}</NuxtLink>
          <NuxtLink class="chip" :class="{ on: q('gk') === 'fw' }" to="/v2/onboard?tab=gaps&gk=fw">有登記資產、優先申請開通 {{ gaps.summary.firewall_first }}</NuxtLink>
          <NuxtLink class="chip" :class="{ on: q('gk') === 'all' }" to="/v2/onboard?tab=gaps&gk=all">全部規則內網段 {{ gaps.rows.length }}</NuxtLink>
          <NuxtLink v-if="gaps.visible_environments?.length" class="chip" :class="{ on: q('gk') === 'exp' }" to="/v2/onboard?tab=gaps&gk=exp">預期不通 {{ gaps.summary.expected_unreachable_segments ?? 0 }}</NuxtLink>
          <NuxtLink class="chip" :class="{ on: q('l3') === '1' }" data-testid="gap-l3" :to="{ query: { ...route.query, l3: q('l3') === '1' ? undefined : '1' } }">只看 Level 3（{{ gaps.summary.level3_gap_segments ?? 0 }} 段掃不到）</NuxtLink>
          <span class="muted">最近掃描 {{ (gaps.latest_scan || '').slice(0, 16) }}・段內登記資產 {{ gaps.summary.gap_registered_machines }} 台</span>
          <button type="button" class="btn2" @click="exportGaps">匯出（防火牆申請附件）</button>
          <button type="button" class="btn2" @click="exportGapsCsv">匯出 CSV</button>
          <InfoNote>規則要掃、但最近掃描沒有結果的網段，依原因分類（從沒掃過／掃描失敗／跑完沒有回應／最近一次沒掃到）。有登記資產卻掃不到的段，是申請防火牆開通的第一順位。已標註不用處理的段預設不列。</InfoNote>
        </div>
        <p v-if="gaps.environments?.length" class="muted" data-test="gap-env-link">掃描機看得到的環境：{{ gaps.visible_environments?.length ? gaps.visible_environments.join('、') : '未設定' }}<template v-if="!isViewer">・<NuxtLink to="/v2/settings?st=gapenv">⚙ 設定</NuxtLink></template></p>
        <form v-if="!isViewer && gapPickedRows.length" class="gapnote" @submit.prevent="saveGapNote">
          <span>勾選 <b>{{ gapPickedRows.length }}</b> 段<span v-if="gapOff" class="offpage" data-test="gap-off">其中 {{ gapOff }} 段不在這一頁</span><button type="button" class="lb" data-test="gap-picked-clear" @click="gapPicked = {}">全部取消</button>，標註為</span>
          <button v-for="k in GAP_KINDS" :key="k.key" type="button" class="chip" :class="{ on: gStatus === k.key }" :title="k.hint" @click="gStatus = gStatus === k.key ? '' : k.key">{{ k.label }}</button>
          <input v-model="gExpect" class="gnum" type="number" min="0" placeholder="預計台數" aria-label="預計台數">
          <input v-model="gNote" class="gtxt" placeholder="備註：為什麼這樣標（誰說的、哪份規範、什麼時候開通…）" aria-label="備註">
          <button type="submit" class="btn" :disabled="gBusy || !gapPickedRows.length">{{ gBusy ? '存檔中…' : '儲存標註' }}</button>
          <InfoNote>「目前沒在使用」「政策不掃」標了就從缺口清單收起來（稽核要問時查得到）；「等開通」「盯著」留在畫面上追蹤。不選任何一種再儲存＝清除標註。預計台數是這段預期會有幾台，拿來判斷掃描結果合不合理。可以一次勾多段、套同一個標註。</InfoNote>
        </form>
        <div class="bar fbar">
          <input v-model="gapQ" class="fin" type="search" placeholder="網段／機房／備註" aria-label="搜尋掃描缺口">
          <span class="muted">符合 {{ gapShown.length }} 段</span>
        </div>
        <V2Table v-model:selected="gapPicked" ref="gapTable" :rows="gapShown" row-key="cidr" selectable header-clears-all prefix="G" :max="2000" :search="false" :page-reset-key="gapPageKey" select-all-title="勾選＝本頁全部；取消＝清掉全部勾選（含其他頁）" empty="沒有掃描缺口"
                 :cols="[{ k: 'cidr', label: '網段', mono: true }, { k: 'note_label', label: '標註' }, { k: 'expected_hosts', label: '預計台數', mono: true }, { k: 'note', label: '備註', min: 140 }, { k: 'loc', label: '機房' }, { k: 'env', label: '環境' }, { k: 'purpose', label: '用途' }, { k: 'vlan', label: 'VLAN', mono: true }, { k: 'addresses', label: '位址數', mono: true }, { k: 'kind', label: '狀況' }, { k: 'advice', label: '建議', min: 260 }, { k: 'registered_machines', label: '登記資產（台）', mono: true }, { k: 'last_ok', label: '最近掃通', mono: true }]" />
      </template>
      <!-- W-U118：待納管還在抓時先畫骨架（清單按鈕、表頭、載入中），不留白讓人以為是 0 或沒資料 -->
      <div v-else-if="tab === 'pending' && !err.pending" class="skel" data-test="pend-loading" aria-busy="true">
        <div class="bar"><span class="skc" aria-disabled="true">全部 …</span><span class="skc" aria-disabled="true">收集方式 …</span><span class="muted">載入中…</span></div>
        <div class="skt" role="presentation"><div class="skh"><span>項次</span><span v-for="c in PEND_COLS" :key="c.k">{{ c.label }}</span></div>
          <div class="skb muted">載入中…</div></div>
      </div>
      <p v-else-if="!err[tab]" class="muted">載入中…</p>
    </template>
  </V2Page>

  <div v-if="pkgOpen" class="pkgmask" @click.self="closePkg">
    <div class="pkgbox">
      <div class="bar"><b>Push Agent 安裝包<template v-if="pkg"> — {{ pkg.ip }}</template></b>
        <InfoNote>系統進不去的主機（22、445 都不通），改由主機自己每天回報。輸入那台的 IP，取得安裝腳本與兩個資料檔，交給對方用 root 照步驟執行。只適用 Linux／Unix；這台若還沒登記，會自動建立一筆資產（業務欄位之後補）。</InfoNote></div>
      <form class="bar" @submit.prevent="getPkg">
        <input v-model="pkgIp" class="in" placeholder="主機 IP" aria-label="主機 IP">
        <button type="submit" class="btn" :disabled="pkgBusy || !pkgIp.trim()">{{ pkgBusy ? '取得中…' : '取得安裝包' }}</button>
        <button type="button" class="btn2" @click="closePkg">關閉</button>
        <span class="pkgwarn" data-test="pkg-rekey">按下即換發，舊金鑰立即失效</span>
        <InfoNote>同一個位址每取得一次就發一把新金鑰；已經在回報的主機要重新放新的金鑰檔，否則停止回報。只是想看步驟也會換發。</InfoNote>
      </form>
      <AgentPackagePanel v-if="pkg" :pkg="pkg" />
    </div>
  </div>
  <OnboardModal v-if="onboardIp" :ip="onboardIp" :hostname="onboardHost?.hostname" :serial="onboardHost?.serial" @done="after(tab)" @close="onboardIp = null; onboardHost = null" />
  <BatchOnboardModal v-if="batchIps" :ips="batchIps" @done="after(tab)" @close="batchClosed" />
  <WinOnboardModal v-if="winRows" :rows="winRows" @done="after(tab)" @close="winRows = null" />
  <RevokeModal v-if="revoke && !revoke.win" :ip="revoke.ip" :platform="revokePlatform(revoke)" @done="revoke = null; after('onboarded')" @close="revoke = null" />
  <WinRevokeModal v-if="revoke && revoke.win" :ip="revoke.ip" :hostname="revoke.name" @done="revoke = null; after('onboarded')" @close="revoke = null" />
</div>
</template>

<style scoped>
.bad { color: var(--bad); }
.lb { background: none; border: 0; color: var(--link); cursor: pointer; font-family: inherit; font-size: 12px; padding: 0; }
.h1 { margin: 0; font-size: 22px; font-weight: 700; }
.h3 { margin: 16px 0 6px; font-size: 15px; }
.bar { display: flex; gap: 8px; align-items: center; flex-wrap: wrap; margin-bottom: 8px; font-size: 13px; }
.sep { width: 12px; }
.fin { font-family: inherit; font-size: 13px; padding: 5px 10px; border: 1px solid var(--border-strong); border-radius: 8px; background: var(--card); color: var(--ink); min-width: 340px; flex: 1 1 340px; max-width: 520px; }
.route-sep { display: inline-flex; align-items: center; gap: 8px; margin-left: 8px; font-size: 12px; color: var(--muted); white-space: nowrap; }
.route-sep .vbar { display: inline-block; width: 1px; height: 18px; background: var(--border-strong); }
.chip.env { font-weight: 700; }
.chip.env-prod { border-color: var(--brand); color: var(--brand-dark); }
.chip.env-test { border-color: var(--warn); color: var(--warn-text); }
.chip.env-prod.on { background: var(--brand); color: var(--type-on); }
.chip.env-test.on { background: var(--warn-soft); color: var(--warn-text); }
.fsel { font-family: inherit; font-size: 13px; padding: 5px 8px; border: 1px solid var(--border-strong); border-radius: 8px; background: var(--card); color: var(--ink); }
.chip { font-family: inherit; font-size: 12px; padding: 3px 10px; border-radius: 16px; border: 1px solid var(--border-strong); background: var(--card); color: var(--ink-aux); cursor: pointer; text-decoration: none; }
.adv { margin: 0 0 8px; font-size: 13px; } .adv > summary { cursor: pointer; color: var(--ink-aux); margin-bottom: 6px; }
.subtabs { padding-bottom: 4px; border-bottom: 1px solid var(--line); }
.skc { display: inline-block; padding: 3px 10px; border: 1px dashed var(--border); border-radius: 999px; color: var(--muted); font-size: 13px; cursor: default; user-select: none; pointer-events: none; }
.skt { width: 100%; font-size: 13px; overflow: hidden; }
.skh { display: flex; gap: 16px; padding: 6px 8px; border-bottom: 1px solid var(--border); color: var(--ink-soft); font-weight: 600; white-space: nowrap; }
.skb { padding: 14px 8px; }
.gapnote { display: flex; gap: 8px; align-items: center; flex-wrap: wrap; margin-bottom: 8px; padding: 8px 10px; border: 1px solid var(--border); border-radius: 8px; background: var(--sub); font-size: 13px; }
.gnum { width: 100px; font-family: inherit; font-size: 13px; padding: 4px 8px; border: 1px solid var(--border-strong); border-radius: 6px; }
.gtxt { width: 300px; max-width: 100%; font-family: inherit; font-size: 13px; padding: 4px 8px; border: 1px solid var(--border-strong); border-radius: 6px; }
.chip.on { border-color: var(--brand); color: var(--brand-dark); background: var(--mint); }
.btn { border: 1px solid var(--brand); background: var(--brand); color: var(--type-on); border-radius: 8px; padding: 5px 12px; font-size: 13px; font-family: inherit; cursor: pointer; }
.btn:disabled, .btn2:disabled { opacity: .45; cursor: default; }
.btn2 { border: 1px solid var(--border-strong); background: var(--card); color: var(--ink); border-radius: 8px; padding: 4px 12px; font-size: 13px; font-family: inherit; text-decoration: none; cursor: pointer; }
.embed { border: 1px solid var(--border); border-radius: var(--radius); padding: 12px; margin-bottom: 12px; background: var(--sub); }
.kv { display: grid; grid-template-columns: 120px minmax(0, 1fr); gap: 6px 16px; margin: 0 0 8px; font-size: 14px; }
.kv dt { color: var(--ink-aux); } .kv dd { margin: 0; }
.meter { position: relative; height: 10px; border-radius: 6px; background: var(--sub); border: 1px solid var(--border); margin: 4px 0 12px; max-width: 520px; }
.meter i { position: absolute; left: 0; top: 0; bottom: 0; background: var(--brand); border-radius: 6px; }
.meter .tgt { position: absolute; top: -4px; bottom: -4px; width: 2px; background: var(--ink); }
.offpage { color: var(--warn-text); background: var(--warn-soft); border-radius: var(--radius); padding: 2px 8px; font-size: 13px; }
.muted { color: var(--muted); font-size: 13px; } .small { font-size: 12px; }
.err { color: var(--bad); }
.sm { color: var(--ink-aux); font-size: 12px; }
.more { margin-top: 6px; font-size: 13px; } .more summary { cursor: pointer; color: var(--ink-aux); }
.pkgwarn { font-size: 12px; color: var(--warn-text); }
.pkgmask { position: fixed; inset: 0; background: rgba(0,0,0,.4); display: flex; align-items: center; justify-content: center; z-index: 60; }
.pkgbox { background: var(--card); border-radius: 14px; padding: 16px 18px; width: min(760px, 94vw); max-height: 90vh; overflow: auto; }
.cmdbox { width: 100%; font-family: Consolas, monospace; font-size: 12px; border: 1px solid var(--border-strong); border-radius: 8px; padding: 8px; background: var(--sub); color: var(--ink); }
</style>
