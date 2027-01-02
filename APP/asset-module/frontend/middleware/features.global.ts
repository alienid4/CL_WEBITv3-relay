// S13：功能模組開關的路由層攔截（D28）。跑在auth.global.ts之後（檔名字母序a<f，
// Nuxt照字母序跑全域middleware），所以能進到這裡的都已經是登入使用者。
// 對照表（舊網址＋V2 網址）與停用導向在 utils/featureRoutes.ts。
import { disabledTarget, moduleForRoute, tabModuleForRoute } from '~/utils/featureRoutes'

export default defineNuxtRouteMiddleware(async (to) => {
  if (to.path === '/login') return            // 登入頁還沒有登入狀態，讀了只會 401
  // C5（2.083.2）：不歸開關管的頁也先把開關讀好（只讀一次、有快取），選單第一次畫出來就是對的——
  // 原本這類頁在畫面掛上後才讀，停用的頁會在選單閃一下才消失。
  const { isEnabled, ensureLoaded } = useFeatureFlags()
  const { isAdmin } = useAuth()        // 2.118.0 R1：composable 在第一個 await 之前取
  await ensureLoaded()

  const moduleKey = moduleForRoute(to.path, to.query as any)
  if (!moduleKey) return

  if (isEnabled(moduleKey)) return
  // U231①：只有頁籤歸這個開關、整頁沒停用 → 留在原地（V2Page 顯示要啟用哪個模組）
  const pageKey = moduleForRoute(to.path)
  if (tabModuleForRoute(to.path, to.query as any) === moduleKey && (!pageKey || isEnabled(pageKey))) return
  return navigateTo(disabledTarget(moduleKey, isAdmin.value))
})
