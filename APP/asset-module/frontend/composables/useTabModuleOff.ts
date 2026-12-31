// U231①：目前頁籤依賴的功能模組停用中 → 回模組代號（否則空字串）。
// 頁框（V2Page）用它決定不畫內容；留在原地的頁也用它：不可替這個頁籤向後端要該模組的資料（後端沒有模組檢查）。
import { tabModuleForRoute } from '~/utils/featureRoutes'

export function useTabModuleOff() {
  const route = useRoute()
  const { isEnabled } = useFeatureFlags()
  return (): string => {
    const k = tabModuleForRoute(route.path ?? '', (route.query ?? {}) as any)
    return k && !isEnabled(k) ? k : ''
  }
}
