// 系統使用概況（U68）：每個送到後端的請求帶「目前在哪個選單」，後端拿來算功能排行。
// 只送選單路徑（例 /v2/hosts；主機頁 /v2/machine/… 也歸 /v2/hosts），不送網址參數——不記查了哪台主機。
// 伺服器端渲染時沒有 window，回空物件（那幾支請求照樣算「有在用」，只是不分功能）。
import { v2ActiveTo } from '~/composables/useNavV2'

export const USAGE_PAGE_HEADER = 'X-Webit-Page'

export function usagePageKey(path: string): string {
  const to = v2ActiveTo(path)
  if (to) return to
  // 不在 2.x 選單的頁：/v2/xxx 留兩段（不然全部混成 /v2），舊頁只留第一段；後面的識別值一律不帶
  const m = /^\/v2\/[A-Za-z0-9_-]+/.exec(path || '') ?? /^\/[A-Za-z0-9_-]+/.exec(path || '')
  return m ? m[0] : ''
}

/** url：這次要打的 API。左上「在線人數」的自動查詢不帶（後端本來就不算它，也省掉跨來源時多一次預檢）。 */
export function usagePageHeaders(url = ''): Record<string, string> {
  if (typeof window === 'undefined' || String(url).includes('/api/online')) return {}
  try {
    const k = usagePageKey(window.location.pathname)
    return k ? { [USAGE_PAGE_HEADER]: k } : {}
  } catch { return {} }   // 拿不到路徑就不帶：統計少分一格功能，不影響請求
}
