// U103 功能搜尋：「這個人現在看不看得到這項功能」的判斷材料，搜尋框與「全部功能」面板共用同一份。
// 三個來源跟選單、路由守門是同一批：管理員限定（useAuth）、頁面開關（useNavVisibility.canSee）、功能模組（useFeatureFlags）。
import { computed } from 'vue'
import type { FeatureCtx } from '~/utils/featureSearch'

export function useFeatureCtx() {
  const { isAdmin } = useAuth()
  const { canSee } = useNavVisibility()
  const flags = useFeatureFlags()
  const ctx = computed<FeatureCtx>(() => ({
    isAdmin: isAdmin.value,
    canSee: (to: string) => canSee(to),
    moduleOn: (k: string) => flags.isEnabled(k),
    // 不能用 isEnabled：它對「查不到的模組」預設回 true；設定頁籤要明確看到開關是開的才算數（跟 pages/v2/settings.vue 的 flagOn 同一個判斷）
    flagOn: (k: string) => flags.flags.value.some(f => f.module_key === k && f.enabled === 1),
  }))
  return { ctx, ensureFlags: flags.ensureLoaded }
}
