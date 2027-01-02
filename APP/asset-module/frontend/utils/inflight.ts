/** 進行中的同一支請求只打一次（U209）：頁首跟頁籤元件同時要同一份資料時共用那一個 promise。
 *  run()＝有進行中的就拿它，沒有才打。只共用「還沒回來」的那一支：回來（成功或失敗）就清掉，之後再要一律重新打——不留任何快取。 */
export function inflight<T>(start: () => Promise<T>) {
  let p: Promise<T> | null = null
  const run = (): Promise<T> => {
    if (!p) {
      const mine = start()
      p = mine
      const clear = () => { if (p === mine) p = null }
      mine.then(clear, clear)
    }
    return p
  }
  return run
}
