// 涵蓋台數 → 空表要寫什麼（W-U102C）。「不知道」跟「沒有」是兩件事：
//   收不到涵蓋數（讀取失敗）→ 不寫「沒有」；一台都沒收到 → 「沒收到」＋去納管／收集的連結；
//   有收到、篩選後沒有符合 → 「沒有符合的…」；有收到、真的沒有 → 「已收 N 台，沒有…」。
// 數字全部來自 components/v2/Coverage.vue 讀到的 /api/v2/coverage（同一份計算），這裡只判斷、不重算。

export interface CovStatus {
  kind: string
  /** loading＝還在讀；error＝讀取失敗（不可當成 0 或沒有）；none＝一台都沒收到；some＝至少一台有資料 */
  k: 'loading' | 'error' | 'none' | 'some'
  /** 有資料且未過期的台數（＝頁首「已收」） */
  received: number
  /** 有資料但已過期的台數 */
  stale: number
  /** 應收台數（已納管四態；U134 起不含未納管） */
  scope: number
}

export function covStatus(kind: string, sum: any, err: string): CovStatus {
  const base = { kind, received: 0, stale: 0, scope: 0 }
  if (err) return { ...base, k: 'error' }
  if (!sum) return { ...base, k: 'loading' }
  const ok = Number(sum.counts?.ok)
  const stale = Number(sum.counts?.stale)
  const scope = Number(sum.scope_total)
  // 欄位缺了或不是數字＝讀不懂，當成讀取失敗，不能當成「沒收到」或 0
  if (!Number.isFinite(ok) || !Number.isFinite(stale) || !Number.isFinite(scope)) return { ...base, k: 'error' }
  return { kind, received: ok, stale, scope, k: ok + stale === 0 ? 'none' : 'some' }
}

export interface EmptyOpts {
  /** 這張表裝的東西，例：「硬體故障」「服務」 */
  what: string
  /** 已知篩選前有資料（資料本身就是證明有收到）→ 一律「沒有符合的…」 */
  hasBase?: boolean
  /** 有篩選／搜尋／下鑽條件但篩選前的數量不明 → 有收到才寫「沒有符合的…」 */
  queried?: boolean
  /** 去納管／收集的連結（已用 canSee 判斷過；被藏起來就給 null） */
  to?: string | null
  verb?: EmptyVerb
}
/** 「已收」或「已看」：空表寫「已收 N 台，沒有…」時的動詞（磁碟快滿看的是每日健康快照，寫「已看」） */
export type EmptyVerb = '已收' | '已看'

/** 結論行用：有收到才寫數字；沒收到寫「沒收到」；讀取失敗寫「讀取失敗」；還在讀不寫數字 */
export function countText(cov: CovStatus | null | undefined, n: number, unit = '台'): string {
  if (!cov || cov.k === 'loading') return '…'
  if (cov.k === 'error') return '讀取失敗'
  if (cov.k === 'none') return '沒收到'
  return `${n} ${unit}`
}

/** 頁籤標題與數字卡用：沒收到顯示「—」、讀取失敗顯示「讀取失敗」、還在讀不顯示數字，有收到才給數字 */
export function tabNum(cov: CovStatus | null | undefined, n: number | string | null | undefined): string {
  if (!cov || cov.k === 'loading') return ''
  if (cov.k === 'error') return '讀取失敗'
  if (cov.k === 'none') return '—'
  return String(n ?? '')
}

/** 「要你處理」：這個來源不是「有收到」時，不能寫「沒有要你處理的事」，改成一件「還沒收到資料」＋去納管／收集 */
export function gateTodo(cov: CovStatus | null | undefined, to: string | null): { text: string; label: string; to: string | null } | null {
  if (!cov || cov.k === 'loading') return { text: '載入中…', label: '', to: null }
  if (cov.k === 'error') return { text: '涵蓋台數讀取失敗', label: '', to: null }
  if (cov.k === 'none') return { text: '還沒收到資料', label: to ? '去納管／收集' : '', to: to ?? null }
  return null
}

export interface EmptyView { kind: 'filtered' | 'loading' | 'error' | 'none' | 'some'; text: string; to: string | null; linkLabel: string }

export function coverageEmpty(cov: CovStatus | null | undefined, o: EmptyOpts): EmptyView {
  const filteredText = `沒有符合的${o.what}`
  if (o.hasBase) return { kind: 'filtered', text: filteredText, to: null, linkLabel: '' }
  if (!cov || cov.k === 'loading') return { kind: 'loading', text: '載入中…', to: null, linkLabel: '' }
  if (cov.k === 'error') return { kind: 'error', text: '涵蓋台數讀取失敗', to: null, linkLabel: '' }
  if (cov.k === 'none') return { kind: 'none', text: '沒收到', to: o.to ?? null, linkLabel: o.to ? '去納管／收集' : '' }
  if (o.queried) return { kind: 'filtered', text: filteredText, to: null, linkLabel: '' }
  const stale = cov.stale ? `（另 ${cov.stale} 台過期）` : ''
  return { kind: 'some', text: `${o.verb ?? '已收'} ${cov.received} 台${stale}，沒有${o.what}`, to: null, linkLabel: '' }
}

/** 直接綁在 V2Table 上的三個屬性（empty／emptyTo／emptyLinkLabel） */
export function emptyProps(cov: CovStatus | null | undefined, o: EmptyOpts) {
  const v = coverageEmpty(cov, o)
  return { empty: v.text, emptyTo: v.to, emptyLinkLabel: v.linkLabel }
}

/** 納管／收集的入口：6.1 納管作業、6.2 設備收集，先找得到（沒被選單管理藏起來）的那個；兩個都藏起來就不給連結 */
export function collectEntry(canSee: (to: string) => boolean): string | null {
  return ['/v2/onboard', '/v2/collect'].find(p => canSee(p)) ?? null
}
