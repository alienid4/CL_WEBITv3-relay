/** 盤中人為動作的「輸入 Y 才放行」確認框（12-01 使用者：盤中要人工確認 Y，確定／取消太容易手滑）。
 *  跟 useApi 盤中確認同一套：全形「Ｙ」先 NFKC 轉半形；按取消＝false（靜默）；打錯字＝false，並由 onWrong 明講沒執行。 */
export function askY(msg: string, onWrong?: (typed: string) => void): boolean {
  const ans = window.prompt(`${msg}\n\n（會留下稽核紀錄：誰、何時、哪個動作）\n確定要執行請輸入 Y`, '')
  if (ans === null) return false
  if (ans.normalize('NFKC').trim().toUpperCase() !== 'Y') {
    onWrong?.(ans.trim() ? ans.slice(0, 10) : '空白')
    return false
  }
  return true
}
