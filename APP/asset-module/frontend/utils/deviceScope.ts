/** 6.2 設備收集「三層範圍」共用（U139，2026-12-20）：在用／待確認／疑似沒在用。
 *  分層、理由、數字全由後端算（device_scope.py）；這裡只負責「怎麼挑列、怎麼寫字」，不重算任何口徑。
 *  後端沒回層別（開關關）時 items 沒有 layer，這裡的函式一律不動資料（四個頁籤跟改前一樣）。 */

/** 網址參數 sc（範圍）：work＝待處理（在用＋待確認，預設）、in_use／pending＝只看那一層、suspect＝疑似沒在用、all＝全部現役 */
export const SC_VALUES = ['work', 'in_use', 'pending', 'suspect', 'all'] as const
export type Sc = typeof SC_VALUES[number]
export const SC_LABEL: Record<Sc, string> = { work: '待處理', in_use: '在用', pending: '待確認', suspect: '疑似沒在用', all: '全部' }
export const scFrom = (q: unknown): Sc => (SC_VALUES.includes(q as Sc) ? (q as Sc) : 'work')

export const KIND_LABEL: Record<string, string> = { san: 'SAN 交換器', hmc: 'HMC', flash: 'IBM FlashSystem', vios: 'VIOS' }

const LAYERS = new Set(['in_use', 'pending', 'suspect'])
const layerOf = (r: any): string => (r?.layer && LAYERS.has(r.layer) ? r.layer : '')
const MARK_IN = 'mark_in_use'
const MARK_OUT = 'mark_not_in_use'

/** 這一列是不是人工確認過的（後端 basis.mark） */
export interface MarkInfo { state: string | null; state_label?: string | null; note?: string; by?: string; at?: string; key?: string | null; matched_by?: string | null
  effective?: boolean; conflict?: string | null; conflict_source?: string | null; conflict_at?: string | null; conflict_text?: string | null; others?: any[] }
export const markOf = (r: any): MarkInfo | null => r?.basis?.mark ?? null
const STATE_WORD: Record<string, string> = { in_use: '確定在用', not_in_use: '確認沒在用' }
/** 確認不生效（後端 basis.mark.effective===false）。沒有這個欄位（舊後端）當生效 */
export const markIneffective = (r: any) => { const m = markOf(r); return !!m && m.effective === false }
/** 來源代碼 → 白話名：先用這一列的查證清單與證據清單裡後端給的名字，查不到才顯示代碼本身（不寫死來源表） */
export function sourceLabel(r: any, code: string | null | undefined): string {
  if (!code) return ''
  const c = (r?.basis?.checked ?? []).find((x: any) => x?.source === code)
  const e = (r?.basis?.evidence ?? []).find((x: any) => x?.src === code)
  return c?.label || e?.label || code
}
/** 這一列「原本的確認」：矛盾時兩筆（或多筆）都列；其餘寫那一筆 */
export function markOriginText(r: any): string {
  const m = markOf(r)
  if (!m) return ''
  const one = (state: string | null | undefined, by?: string, at?: string) => `${STATE_WORD[String(state)] ?? state ?? ''}（${by || '—'}，${at ?? ''}）`
  if (m.conflict === 'contradict') return (m.others ?? []).map(o => one(o.state, o.by, o.at)).join('；')
  return one(m.state, m.by, m.at)
}
/** 為什麼這筆確認不生效（白話；沒有衝突回空字串）。alive＝之後又有來源看到它（舊後端叫 alive_after_mark，一併認得） */
export function markConflictText(r: any): string {
  const m = markOf(r)
  if (!m?.conflict) return ''
  if (m.conflict === 'alive' || m.conflict === 'alive_after_mark') {
    const detail = m.conflict_text || [sourceLabel(r, m.conflict_source), m.conflict_at].filter(Boolean).join('，')
    return `之後又有來源看到它${detail ? `（${detail}）` : ''}`
  }
  if (m.conflict === 'contradict') return '同一台有互相矛盾的確認（一筆確定在用、一筆確認沒在用）'
  return String(m.conflict)
}
/** 這一台能不能標「確認沒在用」（後端 basis.can_mark_not_in_use）。舊後端沒有這個欄位就當可以，按鈕照常可按 */
export const canMarkOut = (r: any) => r?.basis?.can_mark_not_in_use !== false
export const cannotReason = (r: any): string => (canMarkOut(r) ? '' : String(r?.basis?.cannot_reason || '這台目前不能標沒在用'))
/** 寫入被拒的清單：新後端是 [{key, reason}]，舊後端是鍵字串；一律轉成 {key, reason} */
/** 取消確認回應的 skipped_reason（後端 A8：頂層字串，skipped 本身是鍵清單；舊後端沒有這欄就是空字串） */
export const skippedReason = (r: any): string => (typeof r?.skipped_reason === 'string' ? r.skipped_reason : '')
export const rejectedOf = (v: any): { key: string; reason: string }[] => (Array.isArray(v) ? v : []).map((x: any) => (typeof x === 'string' ? { key: x, reason: '' } : { key: String(x?.key ?? ''), reason: String(x?.reason ?? '') }))

/** 依範圍挑列。unlisted（HMC 補出來的未登記列）沒有層別，只出現在「全部」。 */
export function pickRows<T = any>(items: T[], sc: Sc): T[] {
  const list = items ?? []
  if (sc === 'all') return netSorted(list)
  return list.filter((r: any) => {
    const l = layerOf(r)
    if (!l) return false
    if (sc === 'work') return l === 'in_use' || l === 'pending'
    return l === sc
  })
}

/** 範圍切過去後的列數（頁首每個數字跟主表同一份算法：由 pickRows 數） */
export const countOf = (items: any[], sc: Sc) => pickRows(items, sc).length

// ---- 「全部」預設依網段排（成對的 A／B 機排在一起） ----
const ipNum = (ip: string): number | null => {
  const p = String(ip ?? '').trim().split('.').map(Number)
  return p.length === 4 && p.every(n => Number.isInteger(n) && n >= 0 && n <= 255) ? ((p[0] << 24) >>> 0) + (p[1] << 16) + (p[2] << 8) + p[3] : null
}
/** 排序用網段：有掃描涵蓋的網段取它（basis.segments[0].net，形如 10.99.1.0/24），沒有就用第一個位址的 /24 */
export function netKey(r: any): string {
  const seg = r?.basis?.segments?.find((s: any) => s?.net)?.net as string | undefined
  const base = seg ? seg.split('/')[0] : String((r?.aliases?.[0] ?? r?.ip ?? ''))
  const n = ipNum(base)
  if (n === null) return `z|${base}`
  return `a|${String(seg ? n : (n & 0xFFFFFF00) >>> 0).padStart(10, '0')}`
}
export function netSorted<T = any>(items: T[]): T[] {
  return items.map((r, i) => ({ r, i, k: netKey(r), n: ipNum(String((r as any)?.ip ?? '')) ?? 0 }))
    .sort((a, b) => (a.k < b.k ? -1 : a.k > b.k ? 1 : a.n - b.n || a.i - b.i)).map(x => x.r)
}

// ---- 範圍欄文字 ----
/** 理由碼 → 來源標籤（短）。沒登記的不可寫成只有 CIA（使用者 12-18：怕誤以為是有申請的機器） */
function sourceTag(r: any): string {
  const reason = String(r?.basis?.reason ?? '')
  if (reason.startsWith('cia_only')) return '只有 CIA'
  if (reason === 'unregistered_attempt_only') return '資產庫沒登記'
  if (reason === 'no_existence_record') return '沒有存在紀錄'
  if (reason === 'none_seen_before') return '以前有來源建檔'
  return ''
}
/** 範圍欄：在用＝空（不放標籤）；待確認／疑似沒在用＝來源標籤＋層名；人工確認過的寫「人工：…」 */
export function scopeText(r: any): string {
  if (r?.retired) return '已退役（備查）'
  const reason = String(r?.basis?.reason ?? '')
  if (!markIneffective(r)) {                     // 確認不生效時不寫「人工：…」，照系統判定
    if (reason === MARK_IN) return '人工：確定在用'
    if (reason === MARK_OUT) return '人工：確認沒在用'
  }
  if (reason === 'seen_elsewhere') return '待確認・另有來源看得到'      // 後端理由碼（A8）：範圍欄只放短句，來源與時間的完整字在依據面板（basis.reason_text）
  const l = layerOf(r)
  if (l === 'in_use' || !l) return ''
  const tag = sourceTag(r)
  const name = l === 'pending' ? '待確認' : '疑似沒在用'
  return tag ? `${tag}・${name}` : name
}
/** 退役備查的列若最近還收得到（後端 basis.retired_alive／retired_alive_text；欄位不存在就是空字串、畫面不顯示） */
export const retiredAliveText = (r: any): string => (r?.basis?.retired_alive ? String(r?.basis?.retired_alive_text || '登記是退役，但最近還收得到') : '')
export const isSuspect = (r: any) => layerOf(r) === 'suspect'

// ---- 只看未收集（X13，網址 un=1）----
/** 跟 6.2 頁首「N 台未收集」同一批列：三層開著看那一組的收集時間（basis.collected_at，後端 header.uncollected 就是數它）；
 *  關著看列上的 collected（total − collected）。HMC 的未登記補列不算台數。三層開著時再搭配預設範圍「待處理」。 */
export const isUncollected = (r: any) => !r?.unlisted && (r?.basis ? !r.basis.collected_at : !r?.collected)
export const uncollectedOnly = <T = any>(rows: T[], on: boolean): T[] => (on ? rows.filter(isUncollected) : rows)

/** 匯出用的「依據」：理由白話＋各證據（來源與時間）＋網段 */
export function basisText(r: any): string {
  const b = r?.basis
  if (!b) return ''
  const ev = (b.evidence ?? []).map((e: any) => `${e.label}（${e.at}）`).join('；')
  const seg = (b.segments ?? []).map((s: any) => (s.covered ? `${s.ip} 在 ${s.net}，最近掃描 ${s.scanned_at}，同網段別台活著 ${s.alive_others} 台` : `${s.ip} 所在網段近期沒掃描涵蓋`)).join('；')
  return [b.reason_text, ev && `證據：${ev}`, seg && `網段：${seg}`].filter(Boolean).join('｜')
}

/** 匯出檔名帶檢視名：拿到檔的人知道這份有沒有包含待確認、疑似沒在用 */
export const exportName = (base: string, sc: Sc | '') => (sc ? `${base}_${SC_LABEL[sc as Sc]}` : base)

// ---- 頁首一行帳 ----
export interface ScopeHeader {
  n_active: number; in_use: number; pending: number; suspect: number; work: number; retired: number; merged: number
  new: number; new_unregistered: number; uncollected: number; untested: number; work_collected: number; collected: number
  scan_stale?: number; orphan_marks?: number; mark_conflicts?: number; retired_alive?: number   // 後端 A2／A5 新增；舊後端沒有就當 0
  debug?: { old_rows?: number; unmapped_legacy?: number; bridge_ok?: boolean; stale_days?: number }   // 診斷用，畫面不顯示
}
export const hdr = (h: any): ScopeHeader => h as ScopeHeader

/** 6.2 頁首／頁籤共用：已收集 x／待處理 a＋b 台 */
export const workLine = (h: any) => `已收集 ${h.work_collected}／待處理 ${h.work} 台`

// ---- 查證清單 basis.checked（後端 A3）：每個來源一列，結果四種 ----
export interface CheckedRow { source: string; label: string; source_latest: string | null; seen: boolean; seen_at: string | null; seen_before_at?: string | null; stale?: boolean; covered?: boolean }
export const checkedOf = (r: any): CheckedRow[] | null => (Array.isArray(r?.basis?.checked) ? r.basis.checked : null)

export type CheckKind = 'seen' | 'before' | 'unseen' | 'never'
/** 一個來源對這台的結果。沒查過（來源最近更新時間是空的）≠ 沒看到：前者是沒有證據可說，後者是查了、不在裡面 */
export function checkResult(c: CheckedRow): { kind: CheckKind; text: string; at: string } {
  if (c.source_latest == null && !c.seen) return { kind: 'never', text: '沒查過', at: '' }
  if (c.seen) return { kind: 'seen', text: '看到', at: c.seen_at ?? '' }
  if (c.seen_before_at) return { kind: 'before', text: '以前看過、現在沒看到', at: c.seen_before_at }
  return { kind: 'unseen', text: '沒看到', at: '' }
}
/** 主表匯出的來源欄：看到 時間／沒看到（最近一次查 時間）／以前看過 時間／沒查過 */
export function checkCell(c: CheckedRow): string {
  const r = checkResult(c)
  if (r.kind === 'seen') return r.at ? `看到 ${r.at}` : '看到'
  if (r.kind === 'before') return `以前看過 ${r.at}`
  if (r.kind === 'unseen') return `沒看到（最近一次查 ${c.source_latest ?? '—'}${c.stale ? '，過期' : ''}）`
  return '沒查過'
}
export const latestText = (c: CheckedRow) => (c.source_latest ? `${c.source_latest}${c.stale ? '（過期）' : ''}` : '—')

/** 主表匯出要加的來源欄：由各列 checked 動態湊（不寫死來源清單） */
export function checkSources(items: any[]): { source: string; label: string }[] {
  const seen = new Map<string, string>()
  for (const r of items ?? []) for (const c of checkedOf(r) ?? []) if (!seen.has(c.source)) seen.set(c.source, c.label || c.source)
  return [...seen].map(([source, label]) => ({ source, label }))
}
export const chkKey = (source: string) => `chk_${source}`
/** 這一列的「來源欄」值（給 pick 補進列裡，匯出用） */
export function checkFields(r: any): Record<string, string> {
  const out: Record<string, string> = {}
  for (const c of checkedOf(r) ?? []) out[chkKey(c.source)] = checkCell(c)
  return out
}

// ---- 登記資料 basis.registered_as ----
export interface RegRow { asset_serial?: string; hostname?: string; ip?: string; owner?: string; custodian?: string; user_name?: string; usage_unit?: string }
export const registeredRows = (r: any): RegRow[] => (r?.basis?.registered_as?.rows ?? []) as RegRow[]
export const registeredSerials = (r: any): string => ((r?.basis?.registered_as?.serials ?? []) as string[]).join('、')
const REG_EXTRA: [keyof RegRow, string][] = [['owner', '擁有者'], ['custodian', '保管人'], ['user_name', '使用人'], ['usage_unit', '使用單位']]
/** 有值才列的欄位（整張登記表裡至少一列有值的才出欄） */
export const registeredExtraCols = (rows: RegRow[]) => REG_EXTRA.filter(([k]) => rows.some(x => x?.[k]))

// ---- 網段近期掃描三種 ----
export function segCover(s: any): string {
  if (!s?.covered) return '沒掃過'
  return s.fresh === false ? `掃過但已超過 ${s.stale_days ?? '—'} 天` : '有'
}

/** 「匯出這台的查證結果」：一個檔、一張表，區塊／項目／內容／時間／說明五欄 */
export function deviceReport(r: any, name: string, scope: string, now: string, hist: any[] = []): { headers: string[]; rows: string[][] } {
  const b = r?.basis ?? {}
  const rows: string[][] = []
  const add = (a: string, bb: string, c = '', d = '', e = '') => rows.push([a, bb, c, d, e])
  add('設備', '設備名', name); add('設備', '位址', String(r?.ip ?? '')); add('設備', '範圍', scope || '在用')
  add('設備', '判定依據', b.reason_text ?? ''); add('設備', '匯出時間', now)
  const reg = registeredRows(r)
  const ex = registeredExtraCols(reg)
  if (reg.length) reg.forEach((x, i) => add('登記資料', `第 ${i + 1} 筆　資產序號 ${x.asset_serial ?? '—'}`, `登記主機名 ${x.hostname || '—'}`, '', [`登記位址 ${x.ip || '—'}`, ...ex.map(([k, lab]) => `${lab} ${x[k]}`)].join('；')))
  else add('登記資料', '資產庫沒有這台的登記', '')
  const ck = checkedOf(r)
  if (ck) for (const c of ck) { const x = checkResult(c); add('查證結果', c.label, x.text, x.at, `最近一次查 ${latestText(c)}`) }
  else for (const e of b.evidence ?? []) add('查證結果', e.label, '看到', e.at, '')
  for (const s of b.segments ?? []) add('所在網段', s.ip, s.net ?? '—', s.scanned_at ?? '', `近期掃描涵蓋：${segCover(s)}${s.covered ? `；同網段別台活著 ${s.alive_others} 台` : ''}`)
  const mk = r?.basis?.mark
  if (mk) add('人工確認', mk.state_label ?? mk.state, mk.note ?? '', mk.at ?? '', `${mk.by ?? '—'}${mk.effective === false ? '；目前不生效' : ''}`)
  else add('人工確認', '沒有（照系統自動判定）')
  for (const h of hist) add('人工確認歷史', h.act_text ?? h.action ?? '', h.note ?? '', h.acted_at ?? '', h.acted_by ?? '')
  return { headers: ['區塊', '項目', '內容', '時間', '說明'], rows }
}
export const safeFileName = (s: string) => String(s).replace(/[\\/:*?"<>|\s]+/g, '_')
