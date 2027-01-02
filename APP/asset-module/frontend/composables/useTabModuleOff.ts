// U231①：目前頁籤依賴的功能模組停用中 → 回模組代號（否則空字串）。
// 頁框（V2Page）用它決定不畫內容；留在原地的頁也用它：不可替這個頁籤向後端要該模組的資料（後端沒有模組檢查）。
import { tabModuleForRoute } from '~/utils/featureRoutes'

// shownQuery：頁面有「網址沒帶參數時的預設頁籤」而且那個頁籤歸某個模組（系統設定），就把實際顯示的頁籤傳進來，
// 用它蓋掉網址參數再判斷（U238：從選單直接進 /v2/settings，預設就是資料匯入）。
export function useTabModuleOff(shownQuery?: () => Record<string, string> | undefined) {
  const route = useRoute()
  const { isEnabled } = useFeatureFlags()
  return (): string => {
    const k = tabModuleForRoute(route.path ?? '', { ...(route.query ?? {}), ...shownQuery?.() } as any)
    return k && !isEnabled(k) ? k : ''
  }
}
