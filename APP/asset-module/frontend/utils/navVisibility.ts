// 2.118.0（W-U100）選單項目顯示／隱藏＋指定首頁：純函式（不碰 Nuxt，方便測試）。
// 隱藏清單與首頁存在後端 app_settings.nav_v2_visibility（/api/v2/nav-visibility），程式裡不寫死任何要藏的頁。
// 只藏入口、不是權限控管：被藏的頁與它底下所有子路徑，打網址會先看到說明頁（middleware/navhide.global.ts）。
import { V2_NAV, v2ActiveTo, type V2NavItem } from '~/composables/useNavV2'

/** 「系統入口」：所有「回首頁」（登入後、logo、錯誤頁、權限不足、模組停用）一律走這裡，
 *  由 pages/index.vue 依「目前登入者實際看得到的選單＋指定的首頁」轉到落地頁（不再寫死 1.1 今日概況）。 */
export const ENTRY_PATH = '/'
/** 被藏的頁／一頁都看不到／設定讀不到時的說明頁（不在選單裡，自己不會被藏）。 */
export const CLOSED_PATH = '/v2/closed'
/** 不可隱藏的項目（藏了就沒有地方放回來）；跟後端 nav_prefs.V2_VIS_LOCKED 同一份。 */
export const LOCKED_ITEMS: readonly string[] = ['/v2/settings']

export interface NavCatalogRow { to: string; no: string; label: string; admin: boolean }

/** 目前程式選單的項目清單（存檔時送給後端做檢查、寫操作紀錄用）。 */
export function navCatalog(): NavCatalogRow[] {
  return V2_NAV.flatMap(g => g.items.map(it => ({ to: it.to, no: it.no, label: it.label, admin: !!it.admin })))
}

const ITEM_BY_TO = new Map<string, V2NavItem>(V2_NAV.flatMap(g => g.items.map(it => [it.to, it] as [string, V2NavItem])))

/** 這個路徑屬於哪一個選單項目（用選單的 match 前綴：/v2/machine/xxx 屬 2.1、/v2/golive/xxx 屬 8.2）；不屬於任何一項回 null。 */
export function navItemFor(path: string): V2NavItem | null {
  const p = (path.split(/[?#]/)[0] || '').toLowerCase()
  const clean = p.length > 3 ? p.replace(/\/+$/, '') : p
  const to = v2ActiveTo(clean)
  return to ? ITEM_BY_TO.get(to) ?? null : null
}

/** 這個路徑（含子路徑、可帶 ?query）現在是不是被藏起來的頁。 */
export function isHiddenPath(path: string, hidden: readonly string[]): boolean {
  if (!hidden.length) return false
  const it = navItemFor(path)
  return !!it && !LOCKED_ITEMS.includes(it.to) && hidden.includes(it.to)
}

/** 側邊選單／搜尋：把藏起來的項目拿掉，整組都藏就整組拿掉（組標題也不顯示）；其他項目編號不動、不重排。 */
export function filterHiddenGroups<G extends { items: { to: string }[] }>(groups: G[], hidden: readonly string[]): G[] {
  if (!hidden.length) return groups
  return groups.map(g => ({ ...g, items: g.items.filter(it => LOCKED_ITEMS.includes(it.to) || !hidden.includes(it.to)) }))
    .filter(g => g.items.length)
}

/** 可以當落地頁的選單項目（照畫面順序）：拿掉被藏的、功能模組關著的；非管理員再拿掉只給管理員的。
 *  R1（審查 2.118.0 第 4 點）：管理員也跳過模組關著的頁（選單照樣點得進去、會被帶到功能開關，只是不選它當落地頁）；
 *  管理員一頁都不行時落在系統設定。 */
export function visibleItems(groups: { items: { to: string; admin?: boolean }[] }[], opts: {
  hidden: readonly string[]; isAdmin: boolean; moduleOff?: (to: string) => boolean
}): string[] {
  const out: string[] = []
  for (const g of filterHiddenGroups(groups, opts.hidden)) {
    for (const it of g.items) {
      if (opts.moduleOff?.(it.to)) continue
      if (!opts.isAdmin && it.admin) continue
      out.push(it.to)
    }
  }
  if (!out.length && opts.isAdmin) out.push(LOCKED_ITEMS[0])
  return out
}

/** 落地頁：指定的首頁看得到就去首頁，不然第一個看得到的頁；一頁都沒有＝保底頁（上面不放會再重導的按鈕）。
 *  回傳的一定不是被藏的頁，所以「回首頁」不會再撞說明頁、不會無限重導。 */
export function resolveLanding(visible: readonly string[], home: string | null | undefined): { path: string; query?: Record<string, string> } {
  if (home && visible.includes(home)) return { path: home }
  if (visible.length) return { path: visible[0] }
  return { path: CLOSED_PATH, query: { none: '1' } }
}
