// 2.118.0（W-U100）選單項目被隱藏時的路由守門。跑在 auth／authz／features 之後（檔名字母序 n），v2-legacy 之前；
// 舊網址被 v2-legacy 轉到新網址後會再跑一次這裡，所以舊書籤也擋得到。
// · 用選單項目的 match 前綴判斷（navItemFor）：被藏的頁「底下所有子路徑」（詳情、編輯）一起攔，不是只比入口網址（Antigravity 5b）。
// · 任何人（含管理員）直接打網址都先看到同一張說明頁；管理員在說明頁按「仍要預覽」才放行（Antigravity 2b）。
// · 設定還沒載完不放行；讀不到設定 → 說明頁顯示錯誤，不當成全部顯示（Antigravity 3c）。
// · 只藏入口、不是權限控管：後端 API 照舊（要真的停用請用功能開關）。
import { CLOSED_PATH, LOCKED_ITEMS, navItemFor } from '~/utils/navVisibility'

export default defineNuxtRouteMiddleware(async (to) => {
  if (to.path === '/login' || !to.path.toLowerCase().startsWith('/v2')) return
  if (to.path.toLowerCase().startsWith(CLOSED_PATH)) return
  const item = navItemFor(to.path)
  if (!item || LOCKED_ITEMS.includes(item.to)) return      // 不在選單裡的頁（夜間速查、長官總覽…）與系統設定不受隱藏管
  // R1：composable 與 nuxtApp 都在第一個 await 之前取（伺服器端 await 之後拿不到 Nuxt 執行環境），navigateTo 包回 runWithContext
  const app = useNuxtApp()
  const vis = useNavVisibility()
  const { isAdmin } = useAuth()
  const go = (query: Record<string, string>) => app.runWithContext(() => navigateTo({ path: CLOSED_PATH, query }))
  if (!(await vis.ensureLoaded())) return go({ err: '1', from: to.fullPath })
  if (!vis.hidden.value.includes(item.to)) return
  if (isAdmin.value && vis.previews.value.includes(item.to)) return
  return go({ from: to.fullPath })
})
