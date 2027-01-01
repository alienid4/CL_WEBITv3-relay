<script setup lang="ts">
import { onBeforeUnmount, onMounted, useSlots } from 'vue'   // 明確匯入：測試只替身 ref／computed／watch，掛這個表的各頁測試才不會因分批畫而壞
// 2.x 表格（全站同一個）：點標題排序、再點反向；每列有項次；空格一律寫「—」不留白。link(row) 有回值的欄位可以點；
// text(row) 可以讓畫面文字跟排序值分開（例：數量 null 顯示「無資料」、照數字排）。
// selectable＝每列前面一個勾選框（批次動作用），勾選結果用 v-model:selected（{ rowKey 值: true }）；canSelect(row) 可以讓某些列不能勾。
//
// 項次（找碴 C19，2.006.3）：列上有 __no 就用它（頁面在篩選前先編好、或伺服器給的固定編號），沒有才用目前清單的順序。
// 所以篩選、換排序、換頁之後，同一筆還是同一個號碼；頁面匯出也用同一個 __no。
// 分頁（找碴 C7）：超過一頁（max，預設 100）就出現分頁列「第 x／y 頁」，不再「先列 N 筆、點標題排序看其他」。
// server＝伺服器端分頁／排序（2.1 主機查詢）：表格不自己排、不自己切頁，只送出 sort／page 事件。
// cell-<欄代號> 具名插槽（Q91）：欄位要放下拉選單／按鈕時用（例：帳號權限表的「等級」下拉）；匯出仍用 text(r)／欄位原值。
// 匯出（2.007.7，使用者：「我要說一次你才幫我加一次」→ 全站預設）：每張表都有「匯出」，匯出目前這份清單的全部列
// （篩選、排序後、不只這一頁；伺服器端分頁的表由 exportAll 向同一支 API 拿全部），項次、欄名、顯示文字跟畫面一樣。
// 檔名＝頁名＋頁籤＋日期（useV2ExportName）。
// 搜尋（2.059.13，使用者 11-10：「數量多都要有搜尋」）：本機分頁的表滿 SEARCH_MIN 列就自動出現搜尋框（search=false 可關、true 可強制開）；
// 比對每一欄畫面上的文字（含項次），空白分隔的關鍵字要全部符合；項次是篩選前編的，篩過還是同一個號碼；匯出＝目前搜尋結果。
// 伺服器端分頁（server）的表不在這裡篩（只看得到這一頁），由頁面自己做。
// mono 欄（IP、數字、時間）不換行（2.007.13 使用者：「IP 的欄位太窄」）。
// tone(row)＝把這格畫成有顏色的標籤（回 'prod'｜'dr'｜'test'｜'bad'｜'none'，沒回值就是一般文字；例：環境「正式／測試」要一眼看得出來）；排序與匯出仍是原文字。
// brief(row)＝長說明先顯示一句短的＋「⋯」，點了才展開全文（使用者：「說明不用一次全部顯示…太佔版面」）；匯出一律是全文。
// xtext(row)＝只給匯出用的文字（畫面是操作字樣、例如「設為例外」時，匯出改寫資料本身；U22 裁判）。
// 一列一行（W-U138，使用者：「盡量一行就好，超出的用點點，或是可讓 USER 自己拉寬」）：
// 每格預設單行、超出用「…」截斷、滑鼠移上去（title）看全文；欄寬可以拖拉標題右邊的把手（也可用鍵盤 ←／→ 調，雙擊還原那一欄），
// 寬度記在這台瀏覽器（localStorage，鍵＝頁面路徑＋表格代號＋欄），表格旁有「還原欄寬」；表格比版面寬就在表格內橫向捲動。
// 欄位定義：w＝預設寬度（px，沒給就依前 60 列的內容長度估）、wrap＝明確允許折行（備註、要人讀完的原因才用）；
// brief 欄收起來時也是單行（短句＋永遠看得到的「⋯」），點開才折行；「有具名插槽又沒給 w」的欄維持舊行為（可折行），避免按鈕被截掉按不到。
// 具名插槽格（td.slot，W-FIX-B）不論有沒有給 w 都不截斷（放不下就換行）：插槽放的是按鈕／下拉／輸入框，截掉就點不到；
// 想一行就要元件自己收（例：標籤、業務系統只放第一個＋「+N」）。
// 匯出一律是全文，不受截斷影響。
interface Col { k: string; label: string; min?: number; w?: number; wrap?: boolean; mono?: boolean; link?: (r: any) => string | null; text?: (r: any) => any; xtext?: (r: any) => any; brief?: (r: any) => string; tone?: (r: any) => string; note?: string }
interface Server { total: number; page: number; size: number; sortKey: string; sortDir: 'asc' | 'desc' }
const props = withDefaults(defineProps<{
  rows: Record<string, any>[]; cols: Col[]
  prefix?: string; empty?: string; max?: number
  selectable?: boolean; rowKey?: string; selected?: Record<string, boolean>; canSelect?: (r: any) => boolean
  /** 表頭取消勾選＝清掉全部勾選（含別頁）；預設只清本頁。批次寫入（例：依序納管）用，看不到的列不可以留著被送出（2.055.1） */
  headerClearsAll?: boolean
  server?: Server | null; unit?: string
  exportName?: string; exportAll?: (() => Promise<Record<string, any>[]>) | null; noExport?: boolean
  /** 只在匯出時接在後面的欄（畫面放不下、但舊 Excel 有的欄；2.058.11） */
  exportCols?: Col[]
  /** 搜尋框：null＝自動（本機分頁且滿 SEARCH_MIN 列才出現）、true 強制、false 關掉 */
  search?: boolean | null
  /** 搜尋框初值（2.083.2 C4：7.1～7.4 頁首搜尋帶過來）；變了就跟著換 */
  initialQ?: string
  /** 預設排序欄（沒給＝項次）。項次本身不變，只改一開始的列順序（2.060.x：每日檢查依判定分組排） */
  defaultSort?: string
  /** 空表旁的連結（例：「沒收到」旁邊的「去納管／收集」）；呼叫端要先用 canSee 判斷過，被藏起來就不要傳（W-U102C） */
  emptyTo?: string | null; emptyLinkLabel?: string
  /** 分批畫（W-U118）：>0＝這一頁先畫前 N 列、之後每一格畫面再補 N 列，直到整頁畫完；排序、勾選（含「全選本頁」）、匯出、搜尋一律照整頁的資料，
   *  只有畫到畫面上的時間分開。0／不給＝一次畫完（原本行為）。給一頁好幾千列、每列有連結的表用（6.1 待納管：一次畫 2,947 列要 3 秒多） */
  progressive?: number
  /** 換頁回第 1 頁的依據。null（預設）＝列一換就回第 1 頁（原行為）；給了字串＝只有它變了才回第 1 頁，列重算（例：原地更新某一欄）留在原頁、頁數變少才退到最後一頁 */
  pageResetKey?: string | null
  /** 勾選只留目前清單上看得到的列（2.128.3，勾選結果會連主機／設備的表用）：列一變或表格搜尋把列篩掉，那些列的勾選當下拿掉（發 update:selected），清掉搜尋不復活。
   *  預設 false＝勾選原樣不動（原行為）。伺服器端分頁的表不適用 */
  pruneHidden?: boolean
  /** 表頭勾選框的提示字（預設「全選本頁」） */
  selectAllTitle?: string
  /** 欄寬記憶用的表格代號（同一頁有兩張以上同前綴的表才需要給；沒給就用 prefix、再沒有用 exportName） */
  tableId?: string
  /** 整列的額外樣式（回傳 'faint'＝淡底色，例：6.2「疑似沒在用」；只改底色，不改字色；U139） */
  rowClass?: (r: any) => string
}>(), { search: null, prefix: '', empty: '無資料', max: 100, selectable: false, rowKey: 'key', selected: () => ({}), server: null, unit: '筆', exportAll: null, headerClearsAll: false, pageResetKey: null, selectAllTitle: '全選本頁', pruneHidden: false })
const emit = defineEmits<{ 'update:selected': [v: Record<string, boolean>]; sort: [k: string]; page: [p: number, size: number] }>()
const numbered = computed(() => props.rows.map((r, i) => ({ ...r, __no: typeof r.__no === 'number' ? r.__no : i + 1 })))
// val／cell 要放在 filtered 之前：一進來就帶搜尋字（?q=）時，setup 裡 watch(shown, immediate) 會馬上算 filtered，
// 放在後面會踩到「Cannot access 'cell' before initialization」整張表掛掉（W-U138 補搜尋時發現）
const val = (v: any) => (v === null || v === undefined || v === '' ? '—' : Array.isArray(v) ? v.join('、') || '—' : v)
const cell = (c: Col, r: any) => val(c.text ? c.text(r) : r[c.k])
const SEARCH_MIN = 20
const showSearch = computed(() => !props.server && (props.search ?? props.rows.length >= SEARCH_MIN))
const q = ref(props.initialQ ?? '')
watch(() => props.initialQ, (v) => { if (v !== undefined) q.value = v })
const words = computed(() => q.value.trim().toLowerCase().split(/\s+/).filter(Boolean))
const filtered = computed(() => {
  if (!showSearch.value || !words.value.length) return numbered.value
  return numbered.value.filter((r) => {
    const hay = [`${props.prefix}${r.__no}`, ...props.cols.map(c => String(cell(c, r)))].join(' ').toLowerCase()
    return words.value.every(w => hay.includes(w))
  })
})
watch([filtered, () => props.selected], () => {
  if (!props.pruneHidden || props.server) return
  const have = new Set(filtered.value.filter(r => !props.canSelect || props.canSelect(r)).map(r => String(r[props.rowKey])))
  const on = Object.keys(props.selected).filter(k => props.selected[k])
  const keep = on.filter(k => have.has(k))
  if (keep.length !== on.length) emit('update:selected', Object.fromEntries(keep.map(k => [k, true])))
}, { immediate: true })
const { sortKey, sortDir, toggle, sorted } = useSort(filtered, props.defaultSort || '__no')
const size = ref(props.max)
const page = ref(1)
watch(() => props.rows, () => { if (!props.server) page.value = props.pageResetKey === null ? 1 : Math.min(page.value, pages.value) })
watch(() => props.pageResetKey, () => { if (!props.server) page.value = 1 })
watch([sortKey, sortDir, q], () => { page.value = 1 })
const total = computed(() => (props.server ? props.server.total : filtered.value.length))
const curSize = computed(() => (props.server ? props.server.size : size.value))
const curPage = computed(() => (props.server ? props.server.page : page.value))
const pages = computed(() => Math.max(1, Math.ceil(total.value / Math.max(1, curSize.value))))
const shown = computed(() => (props.server ? numbered.value : sorted.value.slice((page.value - 1) * size.value, page.value * size.value)))
// 分批畫（progressive）：drawn＝目前畫到畫面上的列（shown 的前段）；shown 換了（換頁、排序、篩選、資料重抓）就從第一批重新畫
const drawnN = ref(0)
let growT: ReturnType<typeof setTimeout> | null = null
function stopGrow() {
  if (growT) { clearTimeout(growT); growT = null }
}
// 每批之間用計時器讓出主執行緒（瀏覽器在批與批之間畫出畫面、接得到點擊）；不用 requestAnimationFrame——分頁不在前景時它會停住，表就畫不完
function growNext() {
  growT = null
  if (drawnN.value >= shown.value.length) return
  drawnN.value += props.progressive || 0
  growT = setTimeout(growNext, 0)
}
// W-U118-R1：資料換掉（納管後重新載入、切篩選）會從第一批重畫；為了不讓捲在第 1,500 列的人畫面跳回上面，
// 還沒畫的列用一列等高的空白撐住（高度＝還沒畫的列數 × 上一次量到的平均列高），整張表的高度幾乎不變、捲動位置就不會動。
// 平均列高在換資料的當下（畫面還是舊的）量一次；第一次載入沒有舊的可量＝不撐（那時候也還沒有人捲下去）。
const tbodyEl = ref<HTMLElement | null>(null)
const rowH = ref(0)
function measureRowH() {
  const tb = tbodyEl.value
  if (!tb) return
  const n = tb.querySelectorAll(':scope > tr[data-r]').length
  const sp = tb.querySelector(':scope > tr.spacer') as HTMLElement | null
  if (n) rowH.value = (tb.offsetHeight - (sp ? sp.offsetHeight : 0)) / n
}
watch(shown, () => {
  if (!props.progressive) return
  stopGrow()
  measureRowH()
  drawnN.value = props.progressive
  if (typeof window !== 'undefined') growT = setTimeout(growNext, 0)   // 伺服器端算畫面時不排計時器（沒有人在看，也不會被清掉）
}, { immediate: true })
onBeforeUnmount(stopGrow)
const drawn = computed(() => (props.progressive && drawnN.value < shown.value.length ? shown.value.slice(0, drawnN.value) : shown.value))
const spacerPx = computed(() => (props.progressive && rowH.value ? Math.round((shown.value.length - drawn.value.length) * rowH.value) : 0))
// 分批畫時，已經畫好的列只在「這一列自己的資料、勾選、能不能勾、展開狀態、欄位定義」變了才重畫（v-memo）——不然每補一批就把前面幾千列全部重畫一次
// （合成庫實測：2,947 列分批畫完要 12 秒）。所以用 progressive 的表，欄位的 text／link／tone／brief 只能看「這一列」的值。
// 沒開 progressive：每次給一個新的物件＝永遠視為變了＝照原本每次都重畫，行為不變。
// 展開狀態只放「這一列自己的」（各欄展開旗標串成字串）：放整個 opened 物件的話，點任何一列的「⋯」都會換掉物件、幾千列全部重畫（2.122.0 出版前檢核）
const rowOpened = (r: any) => props.cols.map(c => (opened.value[`${r.__no}:${c.k}`] ? '1' : '0')).join('')
const rowMemo = (r: any) => (props.progressive
  ? [r, props.rowClass ? props.rowClass(r) : '', !!props.selected[String(r[props.rowKey])], props.selectable && ok(r), rowOpened(r), props.cols, props.prefix]
  : [{}])
const activeKey = computed(() => (props.server ? props.server.sortKey : sortKey.value))
const activeDir = computed(() => (props.server ? props.server.sortDir : sortDir.value))
function onSort(k: string) { if (props.server) emit('sort', k); else toggle(k) }
function go(p: number, s = curSize.value) {
  const n = Math.min(Math.max(1, p), Math.max(1, Math.ceil(total.value / Math.max(1, s))))
  if (props.server) emit('page', n, s)
  else { size.value = s; page.value = n }
}
const SIZES = computed(() => [...new Set([props.max, 100, 500].filter(n => n > 0))].sort((a, b) => a - b))

// ===== 欄寬（W-U138）=====
const slots = useSlots()
const SEL_W = 32      // 勾選欄
const NO_W = 60       // 項次欄
const MIN_W = 48      // 拖拉時最窄
const MAX_W = 1200    // 拖拉時最寬
const AUTO_MAX = 240  // 依內容估的預設寬度上限（超過的用「…」，要看全文移上去或拖寬）
const AUTO_MAX_MONO = 180
const SAMPLE = 60     // 估寬度只看前幾列（幾千列的表不逐列量）
const slotCol = (c: Col) => !!slots['cell-' + c.k]
const wrapCol = (c: Col) => !!c.wrap || (slotCol(c) && !c.w)   // brief 欄：收起來時單行（短句＋⋯），點「⋯」展開才折行
// 粗估字寬：全形（中日韓）13px、其他 7.5px；加左右留白
const textPx = (s: string, em: number) => { let n = 0; for (const ch of s) n += ch.charCodeAt(0) > 0x2e80 ? em : em * 0.58; return Math.ceil(n) }
function autoW(c: Col): number {
  if (c.w) return c.w
  const head = textPx(c.label, 12) + 36 + (c.note ? 18 : 0)
  let body = 0
  for (const r of numbered.value.slice(0, SAMPLE)) body = Math.max(body, textPx(String(cell(c, r)), 13))
  const floor = Math.max(c.min ?? 0, c.brief ? 200 : 0)
  return Math.max(head, Math.min(body + 20, c.mono ? AUTO_MAX_MONO : AUTO_MAX), floor, MIN_W)
}
const widths = ref<Record<string, number>>({})
// 預設寬度算一次就好（只隨資料與欄位定義重算）；每次畫面更新都重量會多呼叫欄位的 text()，也拖慢幾千列的表
const autoWidths = computed(() => { const o: Record<string, number> = {}; for (const c of props.cols) o[c.k] = autoW(c); return o })
const colW = (c: Col) => widths.value[c.k] ?? autoWidths.value[c.k] ?? MIN_W
const tableW = computed(() => (props.selectable ? SEL_W : 0) + NO_W + props.cols.reduce((a, c) => a + colW(c), 0))
const hasCustom = computed(() => props.cols.some(c => widths.value[c.k] !== undefined))
const storeKey = () => `webit3.tw:${typeof location !== 'undefined' ? location.pathname : ''}|${props.tableId || props.prefix || props.exportName || 'table'}`
function loadWidths() {
  try {
    const raw = typeof localStorage !== 'undefined' ? localStorage.getItem(storeKey()) : null
    const o = raw ? JSON.parse(raw) : {}
    const out: Record<string, number> = {}
    for (const [k, v] of Object.entries(o)) if (typeof v === 'number' && v >= MIN_W && v <= MAX_W) out[k] = v
    widths.value = out
  } catch { widths.value = {} /* 壞掉的記憶＝當沒存過，用預設寬度 */ }
}
function saveWidths() {
  try {
    if (typeof localStorage === 'undefined') return
    if (Object.keys(widths.value).length) localStorage.setItem(storeKey(), JSON.stringify(widths.value))
    else localStorage.removeItem(storeKey())
  } catch { /* 瀏覽器不讓存（無痕、滿了）：這次拉的寬度只在這一頁有效 */ }
}
function setW(c: Col, w: number) { widths.value = { ...widths.value, [c.k]: Math.round(Math.min(MAX_W, Math.max(MIN_W, w))) } }
function resetOne(c: Col) { const n = { ...widths.value }; delete n[c.k]; widths.value = n; saveWidths() }
function resetWidths() { widths.value = {}; saveWidths() }
function nudge(c: Col, d: number) { setW(c, colW(c) + d); saveWidths() }
function startDrag(e: MouseEvent, c: Col) {
  const th = (e.currentTarget as HTMLElement | null)?.closest('th')
  const w0 = th ? th.getBoundingClientRect().width || colW(c) : colW(c)
  const x0 = e.clientX
  const move = (ev: MouseEvent) => setW(c, w0 + ev.clientX - x0)
  const up = () => { window.removeEventListener('mousemove', move); window.removeEventListener('mouseup', up); saveWidths() }
  window.addEventListener('mousemove', move)
  window.addEventListener('mouseup', up)
}
const titleOf = (c: Col, r: any) => { const t = String(cell(c, r)); return t && t !== '—' ? t : undefined }
onMounted(loadWidths)
const { exportTable, busy: exporting } = useTableExport()
const { showToast } = useToast()
const exportName = useV2ExportName()
const { isViewer } = useAuth()     // Q91：只能看的帳號不能匯出（後端另外擋；這裡不放按鈕）
async function doExport() {
  try {
    let list: any[]
    if (props.exportAll) {
      list = (await props.exportAll()).map((r, i) => ({ ...r, __no: typeof r.__no === 'number' ? r.__no : i + 1 }))
      // 2.047.1（GPT 審查 P2-5）：拿回來的全部筆數照畫面目前的排序排（伺服器端排序的表由後端排好，不動）
      if (!props.server) list = sortRows(list, sortKey.value, sortDir.value)
    } else {
      list = sorted.value
    }
    const xc = props.exportCols ?? []     // 只在匯出時接在後面的欄（欄名＝畫面欄名在前，這幾欄在後）
    const head = ['項次', ...props.cols.map(c => c.label), ...xc.map(c => c.label)]
    const one = (c: Col, r: any) => { const v = c.xtext ? c.xtext(r) : c.text ? c.text(r) : r[c.k]; return v === null || v === undefined ? '' : Array.isArray(v) ? v.join('、') : v }
    const body = list.map(r => [`${props.prefix}${r.__no}`, ...props.cols.map(c => one(c, r)), ...xc.map(c => one(c, r))])
    await exportTable(props.exportName || exportName(), head, body)
  } catch (e: any) { showToast(`匯出失敗：${e?.data?.detail ?? e?.message ?? '未知錯誤'}`, 'error') }
}
const opened = ref<Record<string, boolean>>({})
const longText = (c: Col, r: any) => { const full = String(cell(c, r)); const b = c.brief ? c.brief(r) : ''; return b && b !== full ? b : '' }
const ok = (r: any) => (props.canSelect ? props.canSelect(r) : true)
function setOne(r: any, v: boolean) { emit('update:selected', { ...props.selected, [String(r[props.rowKey])]: v }) }
// 沒有任何可勾選的列時（例如整頁都是 canSelect 擋掉的列）表頭全選框不可顯示已勾（空集合 every 為真）
const allOn = computed(() => { const sel = shown.value.filter(ok); return sel.length > 0 && sel.every(r => props.selected[String(r[props.rowKey])]) })
function setAll(v: boolean) {
  if (!v && props.headerClearsAll) { emit('update:selected', {}); return }
  const n = { ...props.selected }
  for (const r of shown.value) if (ok(r)) n[String(r[props.rowKey])] = v
  emit('update:selected', n)
}
// pageRows＝目前這一頁的列（講「勾了幾台不在這一頁」用）；filteredRows＝表格搜尋後剩下的全部列（沒勾就「整份清單」送出的動作用）
defineExpose({ pageRows: shown, filteredRows: filtered })
</script>

<template>
  <div class="tw">
    <div v-if="showSearch || hasCustom || (!isViewer && !noExport && (rows.length || (server && server.total)))" class="xbar">
      <input v-if="showSearch" v-model="q" class="qbox" type="search" :placeholder="`搜尋這 ${rows.length.toLocaleString()} ${unit}（主機名、IP、人名…）`">
      <span v-if="showSearch && words.length" class="qhit">符合 {{ filtered.length.toLocaleString() }} {{ unit }}</span>
      <button v-if="hasCustom" type="button" class="xbtn" data-test="reset-widths" @click="resetWidths">還原欄寬</button>
      <button v-if="!isViewer && !noExport && (rows.length || (server && server.total))" type="button" class="xbtn" data-test="export" :disabled="exporting" @click="doExport">{{ exporting ? '匯出中…' : `匯出（${total.toLocaleString()} ${unit}）` }}</button></div>
    <table class="t" :style="{ minWidth: tableW + 'px' }">
      <colgroup>
        <col v-if="selectable" :style="{ width: SEL_W + 'px' }">
        <col :style="{ width: NO_W + 'px' }">
        <col v-for="c in cols" :key="c.k" :style="{ width: colW(c) + 'px' }" data-col>
      </colgroup>
      <thead><tr>
        <th v-if="selectable" class="cb"><input type="checkbox" :checked="allOn" :title="selectAllTitle" @change="setAll(($event.target as HTMLInputElement).checked)"></th>
        <SortTh k="__no" :active="activeKey" :dir="activeDir" @sort="onSort">項次</SortTh>
        <SortTh v-for="c in cols" :key="c.k" :k="c.k" :active="activeKey" :dir="activeDir" :class="{ hasnote: !!c.note }" :title="c.label" @sort="onSort">{{ c.label }}<InfoNote v-if="c.note">{{ c.note }}</InfoNote><span class="rz" role="separator" aria-orientation="vertical" tabindex="0" :aria-label="`調整「${c.label}」欄寬（左右鍵調整、按兩下還原）`" data-test="rz" @mousedown.prevent.stop="startDrag($event, c)" @click.stop @dblclick.stop="resetOne(c)" @keydown.left.stop.prevent="nudge(c, -16)" @keydown.right.stop.prevent="nudge(c, 16)" /></SortTh>
      </tr></thead>
      <tbody ref="tbodyEl">
        <tr v-for="r in drawn" :key="r.__no" v-memo="rowMemo(r)" data-r :class="[{ sel: selectable && selected[String(r[rowKey])] }, rowClass ? rowClass(r) : '']">
          <td v-if="selectable" class="cb"><input type="checkbox" :disabled="!ok(r)" :checked="!!selected[String(r[rowKey])]" @change="setOne(r, ($event.target as HTMLInputElement).checked)"></td>
          <td class="mono">{{ prefix }}{{ r.__no }}</td>
          <td v-for="c in cols" :key="c.k" :class="{ mono: c.mono, brief: !!c.brief, wrap: wrapCol(c) || (!!c.brief && !!opened[`${r.__no}:${c.k}`]), slot: slotCol(c) }" :title="titleOf(c, r)">
            <slot v-if="$slots['cell-' + c.k]" :name="'cell-' + c.k" :row="r" />
            <NuxtLink v-else-if="c.link && c.link(r)" :to="c.link(r)!">{{ cell(c, r) }}</NuxtLink>
            <span v-else-if="longText(c, r) && !opened[`${r.__no}:${c.k}`]" class="bf"><span class="cut">{{ longText(c, r) }}</span><button type="button" class="more" title="看詳細" @click="opened = { ...opened, [`${r.__no}:${c.k}`]: true }">⋯</button></span>
            <template v-else-if="longText(c, r)">{{ cell(c, r) }} <button type="button" class="more" title="收起" @click="opened = { ...opened, [`${r.__no}:${c.k}`]: false }">收起</button></template>
            <span v-else-if="c.tone && c.tone(r)" class="tag" :class="'tag-' + c.tone(r)">{{ cell(c, r) }}</span>
            <template v-else>{{ cell(c, r) }}</template>
          </td>
        </tr>
        <tr v-if="spacerPx > 0" class="spacer" aria-hidden="true"><td :colspan="cols.length + (selectable ? 2 : 1)" :style="{ height: spacerPx + 'px', padding: 0, border: 0 }" /></tr>
        <tr v-if="!rows.length"><td :colspan="cols.length + (selectable ? 2 : 1)" class="muted">{{ empty }}<NuxtLink v-if="emptyTo" :to="emptyTo" class="elk" data-test="empty-link">{{ emptyLinkLabel || '前往' }}</NuxtLink></td></tr>
        <tr v-else-if="!filtered.length"><td :colspan="cols.length + (selectable ? 2 : 1)" class="muted">找不到符合「{{ q.trim() }}」的資料</td></tr>
      </tbody>
    </table>
    <div v-if="total > curSize" class="pager">
      <button type="button" :disabled="curPage <= 1" @click="go(1)">«</button>
      <button type="button" :disabled="curPage <= 1" @click="go(curPage - 1)">‹ 上一頁</button>
      <span>第 {{ curPage }}／{{ pages }} 頁・共 {{ total.toLocaleString() }} {{ unit }}</span>
      <button type="button" :disabled="curPage >= pages" @click="go(curPage + 1)">下一頁 ›</button>
      <button type="button" :disabled="curPage >= pages" @click="go(pages)">»</button>
      <label>每頁 <select :value="curSize" @change="go(1, Number(($event.target as HTMLSelectElement).value))"><option v-for="n in SIZES" :key="n" :value="n">{{ n }}</option></select> 筆</label>
    </div>
  </div>
</template>

<style scoped>
.tw { overflow-x: auto; max-width: 100%; min-width: 0; }
.t { width: 100%; table-layout: fixed; border-collapse: collapse; font-size: 13px; }
.t :deep(th) { position: relative; text-align: left; font-size: 12px; color: var(--ink-aux); padding: 6px 8px; border-bottom: 1px solid var(--border); background: var(--sub); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.t :deep(th.hasnote) { overflow: visible; }
.rz { position: absolute; top: 0; right: 0; width: 7px; height: 100%; cursor: col-resize; border-right: 1px solid var(--line); }
.rz:hover, .rz:focus-visible, .rz:active { border-right: 2px solid var(--brand); outline: none; }
/* 一格一行：超出用「…」，全文在 title；td.wrap（明確宣告可折行）維持舊的折行行為 */
.t td { padding: 6px 8px; border-bottom: 1px solid var(--line); color: var(--ink-soft); vertical-align: top; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.t td.wrap { white-space: pre-line; overflow-wrap: anywhere; text-overflow: clip; }
/* 具名插槽格（按鈕、下拉、輸入框、可點的標籤）：不管有沒有給 w 都不截斷——放不下就換行，絕不把可操作的東西裁到點不到（W-FIX-B） */
.t td.mono { white-space: nowrap; }
/* 必須排在 td.mono 之後：具名插槽的等寬字格也要換行，長字串（無空白）用 anywhere 在格內斷開，不畫到隔壁欄 */
.t td.slot { white-space: normal; overflow: visible; text-overflow: clip; overflow-wrap: anywhere; }
.t tr.faint td { background: var(--sub); }
.t tr.sel td { background: var(--mint); }
.cb { width: 28px; }
.t a { color: var(--link); }
.mono { font-family: var(--disp); }
.bf { display: flex; align-items: baseline; gap: 2px; }
.cut { flex: 1 1 auto; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.more { flex: none; font-family: inherit; font-size: 12px; padding: 0 6px; margin-left: 2px; border-radius: 6px; border: 1px solid var(--border-strong); background: var(--card); color: var(--link); cursor: pointer; }
.t td.muted { white-space: normal; overflow: visible; }
.muted { color: var(--muted); font-size: 13px; }
.elk { margin-left: 12px; color: var(--link); }
.tag { display: inline-block; font-size: 12px; font-weight: 700; padding: 1px 9px; border-radius: 10px; white-space: nowrap; }
.tag-prod { background: var(--brand); color: var(--type-on); }
.tag-dr { background: var(--mint-deep); color: var(--brand-dark); box-shadow: inset 0 0 0 1px var(--brand); }
.tag-test { background: var(--warn-soft); color: var(--warn-text); box-shadow: inset 0 0 0 1px var(--warn); }
.tag-none { background: var(--sub); color: var(--muted); font-weight: 400; }
.tag-bad { background: var(--bad-soft); color: var(--bad); box-shadow: inset 0 0 0 1px var(--bad); }
.xbar { display: flex; justify-content: flex-end; align-items: center; gap: 8px; margin-bottom: 4px; flex-wrap: wrap; }
.qbox { margin-right: auto; min-width: 260px; font-family: inherit; font-size: 13px; padding: 4px 10px; border-radius: 8px; border: 1px solid var(--border-strong); background: var(--card); color: var(--ink); }
.qhit { font-size: 12px; color: var(--ink-aux); }
.xbtn { font-family: inherit; font-size: 12px; padding: 3px 10px; border-radius: 6px; border: 1px solid var(--border-strong); background: var(--card); color: var(--ink); cursor: pointer; }
.xbtn:disabled { opacity: .5; cursor: default; }
.pager { display: flex; gap: 8px; align-items: center; flex-wrap: wrap; margin-top: 8px; font-size: 13px; color: var(--ink-aux); }
.pager button { font-family: inherit; font-size: 12px; padding: 3px 10px; border-radius: 6px; border: 1px solid var(--border-strong); background: var(--card); color: var(--ink); cursor: pointer; }
.pager button:disabled { opacity: .4; cursor: default; }
.pager select { font-family: inherit; font-size: 12px; padding: 2px 4px; border: 1px solid var(--border-strong); border-radius: 6px; }
</style>
