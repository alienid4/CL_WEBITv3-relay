// 2.118.0（W-U100）測試共用替身：很多元件現在會呼叫 Nuxt 自動匯入的 useNavVisibility()（連到被藏的頁就不顯示）。
// 既有的元件實掛測試沒有 Nuxt 環境，這裡先放一個「全部看得到、沒有隱藏」的預設替身（＝改版前的行為）；
// 要測隱藏效果的 spec 自己用 vi.stubGlobal('useNavVisibility', …) 蓋掉（afterEach 的 unstubAllGlobals 會回到這個預設）。
import { computed, ref } from 'vue'

;(globalThis as any).useNavVisibility = () => ({
  resp: ref(null), hidden: computed(() => []), home: computed(() => null), loaded: computed(() => true), error: ref(''), previews: ref([]),
  ensureLoaded: async () => true, setResp: () => {}, canSee: () => true, allowPreview: () => {},
  resolveEntry: async () => ({ path: '/v2' }),
})

// U231①：頁面現在會呼叫 useFeatureFlags()（停用的頁籤不發資料請求）。預設替身＝全部啟用（改版前的行為）；
// 要測停用的 spec 自己用 vi.stubGlobal('useFeatureFlags', …) 蓋掉。
;(globalThis as any).useFeatureFlags = () => ({
  flags: ref([]), loaded: ref(true), ensureLoaded: async () => {}, refresh: async () => {}, isEnabled: () => true, setEnabled: async () => {},
})
