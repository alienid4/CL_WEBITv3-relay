<script setup lang="ts">
import { inRackDiff, rackDiffStatus } from '~/utils/rackDiffFilter'
import { collectEntry, gateTodo, type CovStatus } from '~/utils/coverageGate'
// 7 盤點作業的共用流程（2.x 第二批）：盤點任務 → 盤點結果 → 差異處理 → 盤點報告（＋各盤點自己的頁籤）。
// 機櫃、帳號、軟體、服務四種盤點共用這一個元件與同一組 API（/api/v2/inv/{kind}/…，後端 inventory_flow.py）。
// 機櫃特有的動作（開始盤點選機櫃、下載／上傳盤點檔、一鍵處理差異）用 slot 或 kind 判斷，其餘完全相同。
// recordTabs：收進「紀錄與報告」頁籤的子切換（盤點報告固定排第一）；todos：各頁自己的「要你處理」（排在共用的後面）。
interface FlowTodo { text: string; label: string; to?: any; fn?: () => void }
const props = withDefaults(defineProps<{ kind: 'rack' | 'account' | 'software' | 'service'; no: string; title: string
  extraTabs?: { k: string; label: string }[]; moreTabs?: { k: string; label: string }[]; recordTabs?: { k: string; label: string }[]
  todos?: FlowTodo[]; itemLabel?: string }>(), { extraTabs: () => [], moreTabs: () => [], recordTabs: () => [], todos: () => [], itemLabel: '項目' })
const { apiFetch } = useApi()
const { guardedFetch } = useGuardedFetch()
const { showToast } = useToast()
const { canSee } = useNavVisibility()
const { isViewer } = useAuth()     // Q91：只能看的帳號不顯示寫入按鈕（後端另外擋）
const route = useRoute()
const router = useRouter()
const apiBase = ((useRuntimeConfig().public as any).apiBase || '') as string
const errMsg = (e: any) => { const d = e?.data?.detail; return typeof d === 'string' ? d : d?.message ?? e?.message ?? '未知錯誤' }
const base = computed(() => `/api/v2/inv/${props.kind}`)

const tasks = ref<any[]>([])
const canEdit = ref(false)
const err = ref('')
// U206①：開始盤點凍結的是各台「最後一次收到」的資料——按之前就看得到最舊與最新一筆是什麼時候收的
const dataTime = ref<{ oldest: string; newest: string } | null>(null)
async function loadTasks() {
  try { const r = await apiFetch<any>(`${base.value}/tasks`); tasks.value = r.items; canEdit.value = r.can_edit; dataTime.value = r.data_time ?? null; err.value = '' } catch (e: any) { err.value = `盤點任務載入失敗：${errMsg(e)}` }
}
// 「有沒有盤點任務」只有這一個判斷（W-U140-1）：結論列、要你處理、各頁籤的空狀態、頁籤列全部讀它。
//   讀取失敗＝尚未確認（不當成沒有）；有任務＝tasks 這支 API 回了至少一筆。網址帶了不存在的 ?task= 也不算有。
const taskState = computed<'error' | 'none' | 'some'>(() => (err.value ? 'error' : tasks.value.length ? 'some' : 'none'))
const hasTasks = computed(() => taskState.value === 'some')
const tid = computed(() => (hasTasks.value ? Number(route.query.task) || tasks.value[0]?.id || null : null))
function pickTask(id: number, next = 'result') { router.replace({ query: { ...route.query, task: String(id), tab: next, host: undefined } }) }
// defineExpose 一定要在第一個 top-level await 之前（Codex 745）：async setup 時父層 ref 在 await 之前就綁上，
// 正式 build 的 <script setup> 不把內部函式掛在 proxy 上，expose 晚了父層拿到的 flow.loadTasks 是 undefined
// → 機櫃盤點上傳成功後誤報「上傳失敗：loadTasks is not a function」。test_v2_codex_tickets_2063 守門。
// W-U102C：帳號／軟體／服務盤點每個頁籤主表上方都放同一條「已收 N 台／應收 M 台」（機櫃盤點不是收集資料，不放）；
// 狀態（沒收到／有收到／讀取失敗）用 slot 的 cov 交給各頁的空表文字用，收集完要重讀就叫 reloadCov
const cov = ref<CovStatus | null>(null)
const covEl = ref<any>(null)
const reloadCov = () => covEl.value?.reload?.()
function onCov(s: CovStatus) { cov.value = s }
defineExpose({ loadTasks, tid, pickTask, reloadCov })
await loadTasks()
// 頁籤列只放這次盤點要用的；低頻的（例如機櫃盤點的搬遷包、搬遷盤點）收在頁籤列下方的「更多」，網址 ?tab= 照舊能直接開（三層分離第 3 批）。
// 驗收 C2（2026-12-05）：頁籤最多 6 個。報告、紀錄類併成一個「紀錄與報告」（內用子切換：盤點報告＋各頁的 recordTabs）。
// 子切換沿用原本的 tab 鍵（report／photo／print／matrix／changes…），所以舊網址 ?tab=report 等不用轉址就會落在「紀錄與報告」裡的那一格；?tab=records＝盤點報告。
// W-U140-1：還沒有盤點任務時，盤點結果／差異處理／盤點報告都沒有東西可看，不各擺一句「還沒有盤點任務」，
// 頁籤直接收起來，下一步只剩「盤點任務」頁籤裡「要你處理」的「開始盤點」；網址 ?tab=result／diffs／report 會落回「盤點任務」。
// 「紀錄與報告」只在有任務或這一頁自己有紀錄類頁籤（機櫃的照片對帳、帳號的合規矩陣…）時才留。
const BASE_TABS = computed(() => [{ k: 'tasks', label: `盤點任務 ${tasks.value.length}` }, ...(hasTasks.value ? [{ k: 'result', label: '盤點結果' }, { k: 'diffs', label: '差異處理' }] : []),
  ...props.extraTabs, ...(hasTasks.value || props.recordTabs.length ? [{ k: 'records', label: '紀錄與報告' }] : [])])
const SUBS = computed(() => [...(hasTasks.value ? [{ k: 'report', label: '盤點報告' }] : []), ...props.recordTabs])
const moreOn = computed(() => props.moreTabs.find(t => t.k === route.query.tab) ?? null)
const TABS = computed(() => [...BASE_TABS.value, ...(moreOn.value ? [moreOn.value] : [])])     // 正在看「更多」裡的頁籤時，列上暫時多一格，才知道自己在哪
// tab＝實際顯示哪一塊內容（子切換的鍵也算）；topTab＝頁籤列上亮哪一格
const tab = computed({ get: () => {
  const q = String(route.query.tab ?? '')
  if (q === 'records') return SUBS.value[0]?.k ?? 'tasks'
  return TABS.value.some(t => t.k === q) || SUBS.value.some(t => t.k === q) ? q : 'tasks'
}, set: (v: string) => router.replace({ query: { ...route.query, tab: v === 'records' ? (SUBS.value[0]?.k ?? 'tasks') : v, host: undefined, rk: undefined, dk: undefined } }) })
// 沒有盤點任務時 ?tab=records 的第一格是各頁自己的紀錄頁籤（例如軟體的 ?tab=changes，載入動作看網址），把網址換成那一格，不只換畫面
onMounted(() => watch(() => [route.query.tab, hasTasks.value], () => { if (!hasTasks.value && route.query.tab === 'records' && SUBS.value[0]) tab.value = SUBS.value[0].k }, { immediate: true }))
const topTab = computed({ get: () => (SUBS.value.some(t => t.k === tab.value) ? 'records' : tab.value), set: (v: string) => { tab.value = v } })
const task = computed(() => tasks.value.find(t => t.id === tid.value) || null)

// ===== 一行結論＋要你處理（驗收 D1，照 1.5 每日檢查樣板）：只用 tasks 這支 API 已有的欄位 =====
const latest = computed(() => tasks.value[0] ?? null)       // 後端依建立時間新到舊
// 機櫃盤點的 scope 是「x／y 櫃已盤」；拆不出來就不寫完成度（不猜）
const rackProg = (t: any) => { const m = /(\d+)\s*／\s*(\d+)/.exec(String(t?.scope ?? '')); return m ? { done: Number(m[1]), total: Number(m[2]) } : null }
const progText = computed(() => {
  const t = latest.value
  if (!t) return ''
  if (props.kind === 'rack') { const p = rackProg(t); return p ? `完成 ${p.done}／${p.total} 櫃（${p.total ? Math.round(p.done * 100 / p.total) : 0}%）` : t.scope }
  return `${t.scope}・${t.size ?? 0} 筆${props.itemLabel}`
})
const todos = computed<FlowTodo[]>(() => {
  const t: FlowTodo[] = []
  if (taskState.value === 'none' && canEdit.value && !isViewer.value) {
    t.push(props.kind === 'rack' ? { text: '還沒有盤點任務', label: '去選機房', to: { query: { tab: 'tasks' } } } : { text: '還沒有盤點任務', label: '開始盤點', fn: createSnapshot })
  }
  if (props.kind === 'rack') {
    for (const x of tasks.value.filter(x => x.status === '進行中')) {
      const p = rackProg(x)
      if (p && p.done < p.total) t.push({ text: `盤點 #${x.id} ${x.title}：還有 ${p.total - p.done} 櫃沒盤`, label: '看各櫃進度', to: { query: { tab: 'racks', task: String(x.id) } } })
    }
  }
  for (const x of tasks.value.filter(x => Number(x.diff_open) > 0)) t.push({ text: `盤點 #${x.id} ${x.title}：差異待處理 ${x.diff_open} 筆`, label: '去處理', to: { query: { tab: 'diffs', task: String(x.id) } } })
  // 涵蓋台數：一台都沒收到／讀不到時，「要你處理」不可寫「沒有要你處理的事」（還在讀時先不加，避免閃一下）
  if (props.kind !== 'rack' && (cov.value?.k === 'none' || cov.value?.k === 'error')) {
    const g = gateTodo(cov.value, collectEntry(canSee))
    if (g) t.unshift({ text: g.text, label: g.label, to: g.to ?? undefined })
  }
  return [...t, ...props.todos]
})

// ===== 盤點任務 =====
const taskRows = computed(() => tasks.value.map(t => ({ ...t, cur: t.id === tid.value ? '✓' : '' })))
const creating = ref(false)
async function createSnapshot() {
  const when = dataTime.value ? `\n資料收集時間：最舊 ${dataTime.value.oldest}，最新 ${dataTime.value.newest}` : ''
  if (!window.confirm(`以各台最後一次收到的${props.itemLabel}資料開始一次${props.title}（凍結成一份紀錄，並與上一次比較）？${when}`)) return
  creating.value = true
  try {
    const r = await guardedFetch<any>(`${base.value}/tasks`, { method: 'POST', body: {} })
    showToast(`已開始盤點 #${r.id}：${r.hosts} 台主機、${r.rows} 筆${props.itemLabel}、差異 ${r.diff_count} 筆`, 'success')
    await loadTasks()
    pickTask(r.id, 'diffs')
  } catch (e: any) { showToast(`建立失敗：${errMsg(e)}`, 'error') } finally { creating.value = false }
}

// ===== 盤點結果 =====
const result = ref<any>(null)
// C4：頁首搜尋＝到「盤點結果」頁籤、用同一張表的搜尋框篩（網址帶 ?q=，可分享）
const fq = ref(String(route.query.q ?? ''))
const fqApplied = computed(() => String(route.query.q ?? ''))
function flowSearch() { const t = fq.value.trim(); navigateTo({ query: { ...route.query, tab: 'result', q: t || undefined, host: undefined } }) }   // 搜整次盤點，不限在剛才點進的那台
watch(fqApplied, (v) => { fq.value = v })   // 上一頁／下一頁時搜尋欄跟著網址
const host = computed(() => (route.query.host ? String(route.query.host) : ''))
// W-U135b／c：第一層（每台主機一列）與第二層（點進某台）都由後端依搜尋字篩，兩層用同一份比對；機櫃盤點與特權帳號清單不送（機櫃照舊在表格裡篩）
const searchQ = computed(() => (props.kind !== 'rack' && host.value !== '*priv' ? fqApplied.value.trim() : ''))
async function loadResult() {
  if (!tid.value) { result.value = null; return }
  try { result.value = await apiFetch<any>(`${base.value}/tasks/${tid.value}/result`, { query: { host: host.value || undefined, q: searchQ.value || undefined } }) } catch (e: any) { showToast(`盤點結果載入失敗：${errMsg(e)}`, 'error') }
}
// ===== 作業系統分類篩選（U135）：帳號／軟體／服務盤點的「每台主機一列」與跨主機清單才有；選項來自這次盤點實際出現的分類 =====
// OS 分類＝同 6.1 已納管的口徑（/api/manage-state 的 os_type，依 IP 對）；對不到的列寫「未填」。網址 ?os=、匯出的是篩選後的列。
const osByIp = ref<Record<string, string>>({})
const osErr = ref('')
let osLoaded = false
async function loadOsClass() {
  if (osLoaded || props.kind === 'rack') return
  osLoaded = true
  try {
    const m: Record<string, string> = {}
    for (const state of ['已納管', '已納管但失聯']) {
      const r = await apiFetch<{ items: { ip?: string | null; os_type?: string | null }[] }>('/api/manage-state', { params: { state } })
      for (const x of r.items || []) if (x.ip) m[x.ip] = x.os_type || '未填'
    }
    osByIp.value = m; osErr.value = ''
  } catch (e: any) { osLoaded = false; osErr.value = `OS 分類讀取失敗（不能依作業系統分類篩選）：${errMsg(e)}` }
}
const hasOsCol = computed(() => props.kind !== 'rack' && !!result.value && (result.value.level === 'unit' || !!result.value.multi_host))
const osQ = computed(() => (typeof route.query.os === 'string' ? route.query.os : ''))
// 符合的項目（帶搜尋字時後端才回 match_count／match_items）：「數字（前幾個名稱）」；名稱沒列完的接「…」
const matchText = (x: any) => (x.match_count ? `${x.match_count}（${(x.match_items ?? []).join('、')}${x.match_count > (x.match_items?.length ?? 0) ? '…' : ''}）` : '')
const withOs = computed(() => (!result.value ? [] : hasOsCol.value ? result.value.rows.map((x: any) => ({ ...x, os_class: osByIp.value[x.host] || '未填', ...(x.match_items ? { match_text: matchText(x) } : {}) })) : result.value.rows))
const osOptions = computed(() => {
  const c: Record<string, number> = {}
  if (hasOsCol.value) for (const x of withOs.value) c[x.os_class] = (c[x.os_class] || 0) + 1
  return Object.entries(c).sort((a, b) => b[1] - a[1])
})
const resultRows = computed(() => (hasOsCol.value && osQ.value ? withOs.value.filter((x: any) => x.os_class === osQ.value) : withOs.value))
function setOs(v: string) { router.replace({ query: { ...route.query, os: v || undefined } }) }
const resultCols = computed(() => {
  const r = result.value
  if (!r) return []
  if (r.level === 'item') {
    const c = [{ k: 'item', label: r.item_label }, ...r.fields.map((f: any) => ({ k: f.k, label: f.label }))]
    // 跨主機清單（帳號盤點的特權帳號）：前面加主機
    return r.multi_host ? [{ k: 'name', label: '主機', link: (x: any) => `?tab=result&task=${tid.value}&host=${encodeURIComponent(x.host)}` }, { k: 'host', label: 'IP', mono: true }, { k: 'os_class', label: 'OS 分類' }, ...c] : c
  }
  // 機櫃：點櫃名或台數 → 那一櫃每一箱的帳上與現場結果（host＝「機房:機櫃」）
  // 帶著搜尋字進第二層，只剩符合的項目；只有主機名／位址符合（底下沒有項目符合）時不帶，免得第二層被篩成空的
  const drill = (x: any) => `?tab=result&task=${tid.value}&host=${encodeURIComponent(props.kind === 'rack' ? x.key : x.host)}${props.kind !== 'rack' && x.match_count ? '&q=' + encodeURIComponent(searchQ.value) : ''}`
  const c: any[] = [{ k: 'name', label: r.unit_label, link: drill }, { k: 'count', label: r.count_label, mono: true, link: drill }]
  if (props.kind === 'rack') c.push({ k: 'done', label: '狀態' }, { k: 'counted_by', label: '盤點人' }, { k: 'counted_on', label: '盤點日期', mono: true }, { k: 'diff_open', label: '差異待處理', mono: true })
  else c.splice(1, 0, { k: 'host', label: 'IP', mono: true }, { k: 'os_class', label: 'OS 分類' })
  if (props.kind !== 'rack' && r.rows?.some((x: any) => 'match_items' in x)) c.splice(4, 0, { k: 'match_text', label: `符合的${props.itemLabel}`, link: drill })
  if (r.rows?.some((x: any) => 'collected_at' in x)) c.push({ k: 'collected_at', label: '收集時間', mono: true })
  return c
})

// ===== 差異處理 =====
const diffs = ref<any>(null)
// 各櫃進度的數字點過來帶 rk（機櫃）＋dk（哪一格）：只列那一櫃那一類（GPT 審查 5）
const dRk = computed(() => (props.kind === 'rack' && typeof route.query.rk === 'string' ? route.query.rk : ''))
const dDk = computed(() => (props.kind === 'rack' && typeof route.query.dk === 'string' ? route.query.dk : ''))
const dFilter = ref(rackDiffStatus(dDk.value))
watch(dDk, (v) => { dFilter.value = rackDiffStatus(v) })
function clearRackDiff() { router.replace({ query: { ...route.query, rk: undefined, dk: undefined } }) }
async function loadDiffs() {
  if (!tid.value) { diffs.value = null; return }
  try { diffs.value = await apiFetch<any>(`${base.value}/tasks/${tid.value}/diffs`) } catch (e: any) { showToast(`差異載入失敗：${errMsg(e)}`, 'error') }
}
const diffRows = computed(() => (diffs.value?.rows ?? []).map((d: any, i: number) => ({ ...d, no: i + 1, who: props.kind === 'rack' ? d.host : d.name, what: props.kind === 'rack' ? d.name : (d.item || '—') }))
  .filter((d: any) => (!dFilter.value || d.status === dFilter.value) && inRackDiff(d, dRk.value, dDk.value)))
const { sortKey: dKey, sortDir: dDir, toggle: dToggle, sorted: dSorted } = useSort(diffRows, 'no')
// 可編輯的差異表不是共用 V2Table（每列有狀態按鈕），匯出另做：目前篩選＋排序後的全部列，欄位同畫面
const { exportTable: _xt, busy: dExporting } = useTableExport()
const _xname = useV2ExportName()
function exportDiffs() {
  const who = props.kind === 'rack' ? '機櫃' : '主機'
  _xt(_xname('差異'), ['項次', who, props.kind === 'rack' ? '設備' : props.itemLabel, '種類', props.kind === 'rack' ? '帳上' : '上次',
    props.kind === 'rack' ? '現場' : '這次', '下一步', ...(props.kind === 'rack' ? ['天數', '補登期限', '逾期', '盤點期間異動'] : []), '狀態', '處理人', '處理時間', '原因'],
  dSorted.value.map((d: any) => [`D${d.no}`, d.who, d.what, d.kind, d.before, d.after, d.next_step, ...(props.kind === 'rack' ? [d.aging_days ?? '', d.due || '', d.overdue ? '是' : '', (d.during_change || []).join('；')] : []), d.status, d.status_by || '', (d.status_at || '').slice(0, 16), d.reason || '']))
}
async function setStatus(d: any, status: string) {
  let reason: string | null = null
  if (status === '不處理') { reason = window.prompt('不處理的原因（必填）', ''); if (!reason) return }
  if (status === '已處理') { reason = window.prompt('處理說明（可空）', ''); if (reason === null) return }
  try { await guardedFetch(`${base.value}/tasks/${tid.value}/diffs/status`, { method: 'POST', body: { diff_key: d.diff_key, status, reason } }); await loadDiffs(); loadTasks() } catch (e: any) { showToast(`更新失敗：${errMsg(e)}`, 'error') }
}
async function act(d: any) {
  const what = d.action === 'mark_removed' ? `將「${d.name}」整箱標記已不在櫃上` : `將「${d.name}」整箱更正位置到 ${d.after}`
  if (!window.confirm(`${what}？`)) return
  try { const r = await guardedFetch<any>(`/api/rack-audits/${tid.value}/diffs/act`, { method: 'POST', body: { diff_key: d.diff_key, action: d.action } }); showToast(r.done, 'success'); await loadDiffs(); loadTasks() } catch (e: any) { showToast(`處理失敗：${errMsg(e)}`, 'error') }
}

// ===== 結案（機櫃盤點，舊 /rack-audit 的「結案」；沿用 POST /api/rack-audits/{id}/close，後端記稽核）=====
const closing = ref(false)
const canClose = computed(() => props.kind === 'rack' && canEdit.value && !isViewer.value && task.value?.status === '進行中')
async function closeTask() {
  if (!task.value || closing.value) return
  if (!window.confirm(`結案「#${task.value.id} ${task.value.title}」？
結案後不能再交盤點結果（差異仍可處理），無法重新開啟。`)) return
  closing.value = true
  try {
    await guardedFetch(`/api/rack-audits/${task.value.id}/close`, { method: 'POST' })
    showToast(`已結案 #${task.value.id}`, 'success')
    await loadTasks()
  } catch (e: any) { showToast(`結案失敗：${errMsg(e)}`, 'error') } finally { closing.value = false }
}

// ===== 盤點報告 =====
const rep = ref<any>(null)
async function loadReport() {
  if (!tid.value) { rep.value = null; return }
  try { rep.value = await apiFetch<any>(`${base.value}/tasks/${tid.value}/report`) } catch (e: any) { showToast(`報告載入失敗：${errMsg(e)}`, 'error') }
}
// 明細只在瀏覽器抓（驗收 A3）：伺服器端如果也抓、又剛好在輸出前抓完，伺服器畫出表格、瀏覽器 hydration 時還是「載入中」→ mismatch
onMounted(() => watch([tab, tid, host, searchQ], () => {
  if (tab.value === 'result') { loadResult(); loadOsClass() }
  else if (tab.value === 'diffs') loadDiffs()
  else if (tab.value === 'report') loadReport()
}, { immediate: true }))
</script>

<template>
  <V2Page v-model="topTab" :tabs="TABS">
    <template #title><h1 class="h1">{{ no }} {{ title }}</h1></template>
    <template #conclusion>
      <span data-testid="flow-conclusion"><template v-if="latest">上次盤點 {{ latest.created_at?.slice(0, 10) }}（#{{ latest.id }}）・{{ progText }}・差異待處理 {{ latest.diff_open ?? 0 }} 筆</template><template v-else-if="taskState === 'error'">盤點任務讀取失敗</template><template v-else>還沒有盤點任務</template>・要你處理 {{ todos.length }} 件</span>
      <span v-if="task && latest && task.id !== latest.id" class="muted small">・目前看 #{{ task.id }} {{ task.title }}</span>
      <button v-if="canClose" type="button" class="btn close-btn" :disabled="closing" @click="closeTask">{{ closing ? '結案中…' : '結案' }}</button>
      <span v-else-if="kind === 'rack' && task?.status === '已結案'" class="muted closed-tag">已結案・不能再交盤點結果</span>
      <slot name="aside" />
    </template>
    <!-- C4（2.083.2）：7.1～7.4 頁首工具同一個位置、同一個順序：搜尋 → 更多（有低頻頁籤才有）→ 各頁自己的按鈕 -->
    <template #actions>
      <div class="flowtools" data-testid="flow-tools">
        <slot name="search">
          <form class="sf" data-testid="flow-search" @submit.prevent="flowSearch">
            <input v-model="fq" class="inp" type="search" :placeholder="kind === 'rack' ? `搜尋機櫃（點進機櫃後可搜${itemLabel}）` : `搜尋主機、位址、${itemLabel}`" :aria-label="`搜尋主機、位址、${itemLabel}`">
            <button type="submit" class="btn2">搜尋</button>
          </form>
        </slot>
        <details v-if="moreTabs.length" class="moretabs" :open="!!moreOn" data-testid="flow-more-tabs">
          <summary>更多<template v-if="moreOn">：{{ moreOn.label }}</template></summary>
          <button v-for="t in moreTabs" :key="t.k" type="button" class="mt" :class="{ on: tab === t.k }" @click="tab = t.k">{{ t.label }}</button>
        </details>
        <slot name="actions" />
      </div>
    </template>
    <template #tab>
      <p v-if="err" class="err">{{ err }}</p>
      <V2Coverage v-if="kind !== 'rack'" ref="covEl" :kind="kind" @state="onCov" />
      <nav v-if="topTab === 'records'" class="subs" aria-label="紀錄與報告" data-testid="flow-record-subs">
        <button v-for="s in SUBS" :key="s.k" type="button" class="mt" :class="{ on: tab === s.k }" @click="tab = s.k">{{ s.label }}</button>
      </nav>
      <template v-if="tab === 'tasks'">
        <div class="todo" :class="{ ok: !todos.length }" data-testid="flow-todo">
          <b v-if="todos.length">要你處理（{{ todos.length }} 件）</b><b v-else>沒有要你處理的事</b>
          <div v-for="(t, i) in todos" :key="i" class="it">
            <span class="n mono">{{ i + 1 }}</span><span>{{ t.text }}</span><span class="sp" />
            <NuxtLink v-if="t.to" class="btn" :to="t.to">{{ t.label }}</NuxtLink>
            <button v-else-if="t.fn" type="button" class="btn" :disabled="creating" @click="t.fn()">{{ t.label }}</button>
          </div>
        </div>
        <div class="bar">
          <slot name="create" :can-edit="canEdit">
            <!-- 第一次（還沒有任務）只留「要你處理」那一顆，不要同頁兩顆一樣的按鈕（2026-12-05 介面盤點） -->
            <button v-if="canEdit && tasks.length" type="button" class="btn" :disabled="creating" @click="createSnapshot">{{ creating ? '盤點中…' : '開始盤點' }}</button>
          </slot>
          <span v-if="kind !== 'rack' && dataTime" class="muted" data-testid="flow-data-time">資料收集時間　最舊 <b>{{ dataTime.oldest }}</b>・最新 <b>{{ dataTime.newest }}</b></span>
          <InfoNote v-if="kind !== 'rack'">開始盤點＝把各台最後一次收到的{{ itemLabel }}資料凍結成一份紀錄，並與上一次的盤點任務比較。只比較兩次都有收集到的主機；這次沒收集到的主機列一筆「主機未收集」，不會把它的每一筆都當成移除。</InfoNote>
        </div>
        <p v-if="taskState === 'none' && !(canEdit && !isViewer)" class="muted" data-testid="flow-no-task">還沒有盤點任務。</p>
        <V2Table v-else-if="hasTasks" :rows="taskRows" prefix="T" empty="還沒有盤點任務" :cols="[{ k: 'title', label: '盤點任務', link: (r: any) => `?tab=result&task=${r.id}` }, { k: 'created_at', label: '建立時間', mono: true }, { k: 'created_by', label: '建立者' }, { k: 'scope', label: '範圍' }, { k: 'size', label: kind === 'rack' ? '帳上台數' : `${itemLabel}數`, mono: true }, { k: 'diff_count', label: '差異', mono: true, link: (r: any) => `?tab=diffs&task=${r.id}` }, { k: 'diff_open', label: '待處理', mono: true, link: (r: any) => `?tab=diffs&task=${r.id}` }, { k: 'status', label: '狀態' }, { k: 'cur', label: '目前選擇' }]" />
      </template>
      <template v-else-if="tab === 'result'">
        <p v-if="!tid" class="muted">還沒有盤點任務。<NuxtLink to="?tab=tasks" class="lnk">開始第一次盤點</NuxtLink></p>
        <template v-else-if="result">
          <slot name="result-actions" :task="task" />
          <div v-if="result.level === 'item'" class="bar"><NuxtLink :to="`?tab=result&task=${tid}${fqApplied ? '&q=' + encodeURIComponent(fqApplied) : ''}${osQ ? '&os=' + encodeURIComponent(osQ) : ''}`" class="lnk">‹ 全部{{ kind === 'rack' ? '機櫃' : '主機' }}</NuxtLink><b>{{ result.name }}</b><span v-if="result.host && kind !== 'rack'" class="muted mono">{{ result.host }}</span><span v-if="searchQ" class="muted" data-testid="flow-item-filter">只顯示符合「{{ searchQ }}」的 {{ result.total }} 筆</span><NuxtLink v-if="searchQ" :to="`?tab=result&task=${tid}&host=${encodeURIComponent(result.host)}`" class="lnk" data-testid="flow-item-all">看這台全部</NuxtLink><span v-else class="muted">{{ result.total }} {{ kind === 'rack' ? '台' : '筆' }}</span><span v-if="kind === 'rack'" class="muted">{{ result.done ? `已盤・${result.counted_by || '—'} ${result.counted_on || ''}` : '未盤' }}</span></div>
          <p v-if="kind === 'rack' && result.level === 'item' && !result.done" class="muted small">以下為帳上設備</p>
          <div v-if="kind === 'account' && result.level !== 'item'" class="bar"><NuxtLink :to="`?tab=result&task=${tid}&host=*priv`" class="lnk">特權帳號清單（管理員權限或 UID 0）</NuxtLink></div>
          <p v-if="result.level !== 'item'" class="muted">共 {{ result.rows.length }} {{ result.unit_label === '機櫃' ? '櫃' : '台' }}、{{ result.total }} {{ kind === 'rack' ? '台' : '筆' }}。點數字看明細。</p>
          <div v-if="osOptions.length" class="bar" data-testid="flow-os-filter">
            <label>OS 分類 <select :value="osQ" aria-label="依作業系統分類篩選" @change="setOs(($event.target as HTMLSelectElement).value)"><option value="">全部（{{ withOs.length }}）</option><option v-for="[k, n] in osOptions" :key="k" :value="k">{{ k }}（{{ n }}）</option></select></label>
            <span v-if="osQ" class="muted">符合 {{ resultRows.length }} 筆</span>
          </div>
          <p v-if="osErr" class="err">{{ osErr }}</p>
          <V2Table :rows="resultRows" :prefix="result.level === 'item' ? 'I' : 'U'" :max="2000" :cols="resultCols" :search="true" :initial-q="kind !== 'rack' && host !== '*priv' ? '' : fqApplied" :empty="searchQ && result.level === 'unit' ? `找不到符合「${searchQ}」的主機` : '無資料'" :table-id="`flow-${kind}-${result.level}`" />
        </template>
      </template>
      <template v-else-if="tab === 'diffs'">
        <p v-if="!tid" class="muted">還沒有盤點任務。<NuxtLink to="?tab=tasks" class="lnk">開始第一次盤點</NuxtLink></p>
        <template v-else-if="diffs">
          <p v-if="diffs.note" class="muted">{{ diffs.note }}</p>
          <div class="bar">
            <button v-for="s in ['待處理', '已處理', '不處理', '']" :key="s" type="button" class="chip" :class="{ on: dFilter === s }" @click="dFilter = s">{{ s || '全部' }} {{ (diffs.rows || []).filter((d: any) => (!s || d.status === s) && inRackDiff(d, dRk, dDk)).length }}</button>
            <button v-if="dRk || dDk" type="button" class="chip on" @click="clearRackDiff">只看 {{ dRk }}{{ dDk ? '・' + ({ gone: '不在', bad: '不符', extra: '沒登記', open: '待處理' } as Record<string, string>)[dDk] : '' }} ✕</button>
          </div>
          <div class="bar"><button type="button" class="chip" :disabled="dExporting || !diffRows.length" @click="exportDiffs">{{ dExporting ? '匯出中…' : `匯出（${diffRows.length} 筆）` }}</button></div>
          <table class="t">
            <thead><tr>
              <SortTh k="no" :active="dKey" :dir="dDir" @sort="dToggle">項次</SortTh><SortTh k="who" :active="dKey" :dir="dDir" @sort="dToggle">{{ kind === 'rack' ? '機櫃' : '主機' }}</SortTh>
              <SortTh k="what" :active="dKey" :dir="dDir" @sort="dToggle">{{ kind === 'rack' ? '設備' : itemLabel }}</SortTh><SortTh k="kind" :active="dKey" :dir="dDir" @sort="dToggle">種類</SortTh>
              <SortTh k="before" :active="dKey" :dir="dDir" @sort="dToggle">{{ kind === 'rack' ? '帳上' : '上次' }}</SortTh><SortTh k="after" :active="dKey" :dir="dDir" @sort="dToggle">{{ kind === 'rack' ? '現場' : '這次' }}</SortTh>
              <SortTh k="next_step" :active="dKey" :dir="dDir" @sort="dToggle">下一步</SortTh><SortTh v-if="kind === 'rack'" k="aging_days" :active="dKey" :dir="dDir" @sort="dToggle">天數／期限</SortTh><SortTh k="status" :active="dKey" :dir="dDir" @sort="dToggle">狀態</SortTh></tr></thead>
            <tbody>
              <tr v-for="d in dSorted.slice(0, 2000)" :key="d.diff_key">
                <td class="mono">D{{ d.no }}</td>
                <td :title="d.who">{{ d.who }}<div v-if="kind !== 'rack'" class="muted mono small">{{ d.host }}</div></td>
                <td :title="d.what">{{ d.what }}</td><td class="keep">{{ d.kind }}<span v-if="d.during_change?.length" class="flag" data-test="during-change" :title="d.during_change.join('；')">盤點期間異動</span></td><td class="small" :title="d.before">{{ d.before }}</td><td class="small" :title="d.after">{{ d.after }}</td>
                <td class="small keep">{{ d.next_step }}<button v-if="canEdit && d.action && d.status === '待處理'" type="button" class="chip on" @click="act(d)">{{ d.action === 'mark_removed' ? '標記已不在櫃上' : '位置更正' }}</button></td>
                <td v-if="kind === 'rack'" class="mono keep" :class="{ bad: d.overdue }"><b>{{ d.aging_days ?? '' }}</b><span v-if="d.overdue" class="tg bad">逾期</span><div v-if="d.due" class="muted small">期限 {{ d.due }}</div></td>
                <td class="keep">{{ d.status }}<div v-if="d.status_by" class="muted small">{{ d.status_by }} {{ (d.status_at || '').slice(0, 16) }}{{ d.reason ? '：' + d.reason : '' }}</div>
                  <div v-if="canEdit" class="small"><button v-for="s in ['待處理', '已處理', '不處理'].filter(x => x !== d.status)" :key="s" type="button" class="lb" @click="setStatus(d, s)">{{ s }}</button></div></td>
              </tr>
              <tr v-if="!diffRows.length"><td :colspan="kind === 'rack' ? 9 : 8" class="muted">沒有符合的差異</td></tr>
            </tbody>
          </table>
        </template>
      </template>
      <template v-else-if="tab === 'report'">
        <p v-if="!tid" class="muted">還沒有盤點任務。<NuxtLink to="?tab=tasks" class="lnk">開始第一次盤點</NuxtLink></p>
        <template v-else-if="rep">
          <div class="bar"><a class="btn" :href="`${apiBase}${base}/tasks/${tid}/report.xlsx`">匯出盤點報告</a></div>
          <dl class="kv"><template v-for="x in rep.lines" :key="x.k"><dt>{{ x.k }}</dt><dd>{{ x.v }}</dd></template></dl>
          <V2Table :rows="Object.entries(rep.by_kind).map(([k, v]: any) => ({ kind: k, ...v }))" prefix="K" empty="沒有差異"
                   :cols="[{ k: 'kind', label: '差異種類' }, { k: 'total', label: '總數', mono: true, link: () => `?tab=diffs&task=${tid}` }, { k: '待處理', label: '待處理', mono: true }, { k: '已處理', label: '已處理', mono: true }, { k: '不處理', label: '不處理', mono: true }]" />
        </template>
      </template>
      <slot v-else name="extra" :tab="tab" :task="task" :cov="cov" />
    </template>
  </V2Page>
</template>

<style scoped>
.flowtools { display: flex; gap: 10px; align-items: flex-start; flex-wrap: wrap; justify-content: flex-end; }
.flowtools :deep(.sf) { display: flex; gap: 6px; align-items: center; }
.flowtools :deep(.inp) { font-family: inherit; font-size: 13px; padding: 5px 10px; border: 1px solid var(--border-strong); border-radius: 8px; background: var(--card); color: var(--ink); width: 220px; }
.flowtools :deep(.btn2) { border: 1px solid var(--border-strong); background: var(--card); color: var(--ink); border-radius: 8px; padding: 5px 12px; font-size: 13px; font-family: inherit; cursor: pointer; }
.moretabs { font-size: 13px; padding-top: 6px; }
.moretabs summary { cursor: pointer; color: var(--ink-soft); }
.moretabs .mt { margin: 6px 6px 0 0; border: 1px solid var(--border); background: var(--card); color: var(--ink); border-radius: 999px; padding: 4px 12px; font-size: 13px; font-family: inherit; cursor: pointer; }
.moretabs .mt.on { border-color: var(--brand); background: var(--brand); color: var(--type-on); }
.subs { display: flex; gap: 6px; flex-wrap: wrap; font-size: 13px; }
.subs .mt { border: 1px solid var(--border); background: var(--card); color: var(--ink); border-radius: 999px; padding: 3px 12px; font-size: 13px; font-family: inherit; cursor: pointer; }
.subs .mt.on { border-color: var(--brand); color: var(--brand-dark); background: var(--mint); }
.todo { display: flex; flex-direction: column; gap: 4px; padding: 10px 14px; margin-bottom: 12px; background: var(--card); border: 1px solid var(--border); border-left: 5px solid var(--warn); border-radius: var(--radius); font-size: 13.5px; }
.todo.ok { border-left-color: var(--good); }
.todo .it { display: flex; gap: 10px; align-items: center; padding: 4px 0; border-top: 1px solid var(--line); }
.todo .n { font-weight: 700; white-space: nowrap; }
.todo .sp { flex: 1; }
a.btn { display: inline-block; }
.h1 { margin: 0; font-size: 22px; font-weight: 700; }
.bar { display: flex; gap: 8px; align-items: center; flex-wrap: wrap; margin-bottom: 8px; font-size: 13px; }
.btn { border: 1px solid var(--brand); background: var(--brand); color: var(--type-on); border-radius: 8px; padding: 5px 12px; font-size: 13px; font-family: inherit; text-decoration: none; cursor: pointer; }
.btn:disabled { opacity: .5; }
.chip { font-family: inherit; font-size: 12px; padding: 3px 10px; border-radius: 16px; border: 1px solid var(--border-strong); background: var(--card); color: var(--ink-aux); cursor: pointer; margin-left: 4px; }
.chip.on { border-color: var(--brand); color: var(--brand-dark); background: var(--mint); }
.t { width: 100%; border-collapse: collapse; font-size: 13px; }
.t th { text-align: left; font-size: 12px; color: var(--ink-aux); padding: 6px 8px; border-bottom: 1px solid var(--border); background: var(--sub); }
.t td { padding: 6px 8px; border-bottom: 1px solid var(--line); vertical-align: top; color: var(--ink-soft); max-width: 260px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }   /* 一格一行（W-U138）：超出用「…」、全文在 title；有按鈕或多行說明的格（.keep）照舊折行 */
.t td.keep { max-width: none; overflow: visible; white-space: normal; }
.kv { display: grid; grid-template-columns: 160px minmax(0, 1fr); gap: 6px 16px; margin: 0 0 12px; font-size: 14px; }
.kv dt { color: var(--ink-aux); } .kv dd { margin: 0; }
.lb { background: none; border: 0; padding: 0 6px 0 0; color: var(--link); cursor: pointer; font: inherit; text-decoration: underline; }
.lnk { color: var(--link); }
.mono { font-family: var(--disp); } .small { font-size: 12px; }
.muted { color: var(--muted); font-size: 13px; }
.err { color: var(--bad); }
.bad { color: var(--bad); font-weight: 600; }
.flag { margin-left: 6px; padding: 0 6px; border-radius: 8px; font-size: 12px; background: var(--warn-soft); color: var(--warn-text); cursor: help; }
.tg { display: inline-block; margin-left: 6px; padding: 0 8px; border-radius: 10px; font-size: 12px; font-weight: 400; }
.tg.bad { background: var(--bad-soft); color: var(--bad); }
.close-btn { margin-left: 8px; }
.closed-tag { margin-left: 8px; }
</style>
