// 頁面載入用的讀取設定（W-U101P，2.120.0）：8.2 組態與上線檢核、8.3 生命週期EOS、9.1 待補資料。
// 起因：公司測試機上這幾頁等 10 秒以上還停在「載入中…」。useApi 的 apiFetch 沒有逾時，伺服器忙或一支請求卡住，
// 畫面就永遠不會變——也不會告訴人「讀不到」。這裡給一個固定逾時，時間到就丟錯，頁面顯示「讀取逾時」並給重試按鈕。
//
// 逾時秒數是要使用者拍板的數字（預設 60 秒）：221 實測這三頁最慢的一支約 3 秒、本機 5 千台合成資料收集持續寫庫時約 4 秒，
// 公司測試機沒量過；60 秒比正常慢上十幾倍才會觸發，又遠短於「一直轉」。全站慣例：長動作（批次、預檢）用 5 分鐘，讀取沒有慣例。
export const PAGE_FETCH_TIMEOUT_MS = 60_000

/** 頁面讀取的 apiFetch 選項：逾時＋不自動重送（ofetch 對 GET 預設會重試 1 次，逾時會變成等兩倍時間）。 */
export function readOpts(extra: Record<string, any> = {}): Record<string, any> {
  return { timeout: PAGE_FETCH_TIMEOUT_MS, retry: 0, ...extra }
}

/** 這個錯是不是逾時（ofetch 的逾時是 AbortError／TimeoutError，訊息含 timeout／aborted）。 */
export function isTimeout(e: any): boolean {
  const n = `${e?.name ?? ''} ${e?.cause?.name ?? ''}`
  const m = `${e?.message ?? ''} ${e?.cause?.message ?? ''}`
  return /TimeoutError|AbortError/.test(n) || /timeout|timed out|aborted/i.test(m)
}

/** 讀取失敗的畫面文字：逾時寫「讀取逾時」，其他寫原因；不會回空字串（失敗不可以長得像「0 筆」）。 */
export function loadFailText(what: string, e: any): string {
  if (isTimeout(e)) return `${what}讀取逾時（超過 ${Math.round(PAGE_FETCH_TIMEOUT_MS / 1000)} 秒沒回應），按「重試」再讀一次`
  const d = e?.data?.detail
  const why = typeof d === 'string' ? d : d?.message ?? e?.message ?? '未知錯誤'
  return `${what}讀取失敗：${why}`
}
