/** 6.2 設備收集四個頁籤共用的「三層範圍」狀態（U139，2026-12-20）。
 *  每個頁籤各呼叫一次：載入清單後 ds.ingest(回應)，用 ds.pick(items) 取代 items 做項次與篩選，
 *  版面放 <V2DeviceScopeBar :ds="ds" ...>（一行帳＋範圍切換）與 <V2DeviceScopeHost :ds="ds">（依據與人工確認視窗）。
 *  後端沒回 layers（開關關）時 ds.layered 為 false，pick 原樣回傳、cols 為空——頁籤跟改前一模一樣。
 *  所有口徑（分層、台數、理由）都來自後端；這裡不重算。 */
import { computed, reactive, ref } from 'vue'
import { basisText, canMarkOut, cannotReason, checkFields, checkSources, chkKey, exportName, isSuspect, pickRows, registeredSerials, rejectedOf, scFrom, skippedReason, scopeText, KIND_LABEL, type Sc } from '~/utils/deviceScope'

/** 後端錯誤字：detail 可能是字串、{message}、或 [{msg}]（超過 500 台回 400 時要原樣顯示給人看） */
export const deviceErrMsg = (e: any) => {
  const d = e?.data?.detail
  if (typeof d === 'string') return d
  if (Array.isArray(d)) return d.map((x: any) => x?.msg ?? x?.message ?? String(x)).join('；')
  return d?.message ?? e?.message ?? '未知錯誤'
}
const nameOf = (r: any) => String(r?.hostname || r?.name || r?.label || r?.switch_name || r?.ip || r?.scope_key || '')

export function useDeviceScope(kind: string) {
  const route = useRoute()
  const { apiFetch } = useApi()
  const { showToast } = useToast()
  const { isAdmin } = useAuth()

  const layered = ref(false)
  const header = ref<any>(null)
  const sc = computed<Sc>(() => scFrom(route.query.sc))
  let reload: () => any = () => {}

  const sources = ref<{ source: string; label: string }[]>([])     // 主表匯出的「每個來源一欄」，由各列 basis.checked 動態湊
  const lastCleared = ref<number | null>(null)                         // 最近一次取消確認，後端說清掉幾筆（頁面與測試讀得到）
  const tick = ref(0)                                                  // 人工確認寫入成功就加一：頁首開著的明細（對不到機器的確認等）靠它重抓
  function ingest(r: any) {
    layered.value = !!r?.layers
    header.value = r?.layers ? (r.header ?? null) : null
    sources.value = r?.layers ? checkSources(r.items ?? []) : []
  }
  /** 依目前範圍挑列＋補「範圍」「依據」兩個欄位（排序、搜尋、匯出都用得到）；沒開三層就原樣回傳 */
  function pick(items: any[]): any[] {
    if (!layered.value) return items
    return pickRows(items, sc.value).map((r: any) => ({ ...r, scope_text: r.layer ? (scopeText(r) || '在用') : '', basis_text: basisText(r), reg_serial: registeredSerials(r), ...checkFields(r) }))
  }
  /** 範圍切換連結（保留其他網址參數；待處理是預設，不寫進網址） */
  const scTo = (k: Sc) => ({ path: (route as any).path || '/v2/collect', query: Object.fromEntries(Object.entries({ ...route.query, sc: k === 'work' ? undefined : k }).filter(([, v]) => v)) })
  const cols = computed(() => (layered.value ? [{ k: 'scope_text', label: '範圍', w: 230 }] : []))
  const exportCols = computed(() => (layered.value
    ? [{ k: 'basis_text', label: '依據' }, { k: 'reg_serial', label: '登記的資產序號' }, ...sources.value.map(x => ({ k: chkKey(x.source), label: `查證：${x.label}` }))]
    : []))
  const rowClass = (r: any) => (layered.value && isSuspect(r) ? 'faint' : '')
  const fileName = (base: string) => (layered.value ? exportName(base, sc.value) : base)
  /** 勾選的列只算目前看得到的（換範圍後看不到的列不會被偷偷送出去） */
  const setReload = (fn: () => any) => { reload = fn }

  // ---- 依據視窗 ----
  const basisRow = ref<any>(null)
  const openBasis = (r: any) => { basisRow.value = r }
  const closeBasis = () => { basisRow.value = null }

  // ---- 人工確認 ----
  const ask = reactive<{ open: boolean; state: '' | 'in_use' | 'not_in_use' | 'clear'; rows: any[]; note: string; err: string; busy: boolean; orphan: boolean }>({ open: false, state: '', rows: [], note: '', err: '', busy: false, orphan: false })
  /** opts.orphan＝這是「對不到機器的人工確認」清單裡的取消：後端只清那一筆（orphan:true）；設備列與依據面板的取消不帶（清這一組全部） */
  function askMark(state: 'in_use' | 'not_in_use' | 'clear', rows: any[], opts: { orphan?: boolean } = {}) {
    let ok = rows.filter(r => r?.scope_key)
    if (state === 'not_in_use') {                 // 不能標沒在用的（沒有資產序號、系統看得到它）一台都不送，原因照後端的字講出來
      const bad = ok.filter(r => !canMarkOut(r))
      if (bad.length) {
        showToast(`${bad.length} 台不能標沒在用：${bad.slice(0, 3).map(r => `${nameOf(r)}（${cannotReason(r)}）`).join('；')}${bad.length > 3 ? '…' : ''}`, 'warn', 12000)
        ok = ok.filter(r => canMarkOut(r))
      }
    }
    if (!ok.length) { showToast('先勾選要確認的設備', 'warn'); return }
    Object.assign(ask, { open: true, state, rows: ok, note: '', err: '', busy: false, orphan: state === 'clear' && !!opts.orphan })
  }
  const cancelMark = () => { ask.open = false; ask.err = '' }
  const noteNeeded = computed(() => ask.state === 'not_in_use')
  async function submitMark() {
    if (ask.busy) return
    if (noteNeeded.value && !ask.note.trim()) { ask.err = '確認沒在用要寫備註（為什麼確定沒在用）'; return }
    ask.busy = true; ask.err = ''
    const keys = ask.rows.map(r => r.scope_key)
    try {
      const r = ask.state === 'clear'
        ? await apiFetch<any>('/api/device-scope/marks/clear', { method: 'POST', body: { kind, keys, ...(ask.orphan ? { orphan: true } : {}) } })
        : await apiFetch<any>('/api/device-scope/marks', { method: 'POST', body: { kind, keys, state: ask.state, note: ask.note.trim() } })
      // 後端回傳：設定＝{affected(台), keys, rejected(被拒的鍵清單), state}；取消＝{affected(清掉幾「筆」確認，不是幾台), keys, skipped(本來就沒有確認的輸入鍵)}
      const rejected = rejectedOf(r.rejected)           // 新後端 [{key, reason}]；舊後端是鍵字串
      const skipped: any[] = Array.isArray(r.skipped) ? r.skipped : []
      const skipWhy = skippedReason(r)                  // 後端可能帶原因（例：找不到這台設備，請重新整理）
      const cleared = ask.state === 'clear' ? Number(r.affected ?? 0) : null
      const head = ask.state === 'clear' ? `已取消人工確認：清掉 ${cleared} 筆確認` : `${ask.state === 'in_use' ? '已確定在用' : '已確認沒在用'}：${r.affected} 台`
      const nm = (k: string) => { const row = ask.rows.find(x => x.scope_key === k); return row ? nameOf(row) : k }
      const why = (x: { key: string; reason: string }) => `${nm(x.key)}${x.reason ? `：${x.reason}` : ''}`
      const tail = [skipped.length ? (skipWhy || (skipped.length === 1 && keys.length === 1 ? '這台沒有對上的確認' : `${skipped.length} 台沒有對上的確認`)) : '',
        rejected.length ? `${rejected.length} 台沒寫入（${rejected.map(why).join('；')}）` : ''].filter(Boolean)
      showToast(tail.length ? `${head}（${tail.join('；')}）` : head, rejected.length || skipped.length ? 'warn' : 'success', rejected.length ? 15000 : 8000)
      lastCleared.value = cleared
      ask.open = false
      closeBasis()
      tick.value++
      if (typeof window !== 'undefined') window.dispatchEvent(new CustomEvent('webit3:device-scope-changed'))   // 6.2 頁首的結論與「要你處理」也要重算
      await reload()
    } catch (e: any) {
      const st = e?.status ?? e?.statusCode ?? e?.response?.status
      if (st === 409) {                           // 資料剛被別人改過：把後端的字給人看，並重新載入清單（不當一般失敗吞掉）
        showToast(`沒有寫入：${deviceErrMsg(e)}`, 'warn', 12000)
        ask.open = false; closeBasis(); tick.value++
        if (typeof window !== 'undefined') window.dispatchEvent(new CustomEvent('webit3:device-scope-changed'))
        try { await reload() } catch (e2: any) { showToast(`重新載入失敗：${deviceErrMsg(e2)}`, 'error') }
      } else { ask.err = `沒有寫入：${deviceErrMsg(e)}`; showToast(ask.err, 'error', 12000) }
    } finally { ask.busy = false }
  }

  return reactive({
    kind, kindLabel: KIND_LABEL[kind] ?? kind, isAdmin, layered, header, sc, tick, lastCleared, ingest, pick, scTo, cols, exportCols, rowClass, fileName, setReload,
    basisRow, openBasis, closeBasis, ask, askMark, cancelMark, submitMark, noteNeeded, nameOf,
  })
}
export type DeviceScope = ReturnType<typeof useDeviceScope>
