import { usagePageHeaders } from '~/utils/usagePage'
// 共用API client：baseURL/credentials/SSR cookie轉送這三件事每個呼叫後端的頁面都要做，
// 抽出來避免S7-S9每頁重複同樣的樣板（D29 API優先設計自然需要的整合點）。
//
// 另外統一處理 401（session 過期）：session TTL 是 8 小時，早上登入的人下午就會過期，
// 這在日常使用中非常常見。沒有統一處理的話，每一頁只會顯示自己的「資料載入失敗，
// 請稍後再試」，使用者看不出是登入過期，只會一直重試然後以為系統壞了——
// 這也是「偶發載入失敗」這類回報的來源之一。正確行為是直接請他重新登入。

// 模組級旗標：一次載入可能同時發好幾支 API（資產頁一次打 5 支），過期時它們會一起 401。
// 沒有這個閘門就會連續觸發多次導轉與多則提示。
let redirectingToLogin = false

// Q91：後端用 403 + code=csrf 表示「安全檢查 token 不符」（例如升版前就登入、cookie 還沒有 token）。
// 處理：抓一次 /api/auth/me（後端會順便補發 csrf cookie），帶新 token 重送一次；仍失敗才把錯誤丟出去。
function isCsrfRejected(err: any): boolean {
  return (err?.statusCode === 403 || err?.response?.status === 403) && err?.data?.code === 'csrf'
}
// 權限不足（等級不夠）：後端的訊息已經是白話（「您的帳號權限是…」），直接跳提示，避免各頁各寫各的「載入失敗」
function isLevelRefused(err: any): boolean {
  return (err?.statusCode === 403 || err?.response?.status === 403)
    && typeof err?.data?.detail === 'string' && err.data.detail.startsWith('您的帳號權限是')
}

// AUD-02 盤中靜默窗：人為按鈕在窗內（平日 08:30–15:00）後端回 409 code=quiet_window_confirm。
// 統一在這裡跳一次確認；輸入 Y 才帶 confirm_in_window=true 重送一次（後端寫稽核），按「取消」就當沒按。
function quietWindowPrompt(err: any): string | null {
  const d = err?.data?.detail
  return (err?.statusCode === 409 || err?.response?.status === 409) && d && typeof d === 'object' && d.code === 'quiet_window_confirm'
    ? String(d.message || '現在是盤中靜默時段，確認要人為執行嗎？') : null
}
/** 取消確認時丟的錯：呼叫端的 catch 可以不顯示成「失敗」 */
export const QUIET_WINDOW_CANCELLED = 'quiet_window_cancelled'

export function useApi() {
  const config = useRuntimeConfig()
  // SSR 專用位置（見 nuxt.config.ts apiBaseServer）；沒設就跟瀏覽器端同一個，行為不變
  const baseURL = import.meta.server && (config as any).apiBaseServer ? (config as any).apiBaseServer as string : config.public.apiBase
  // 伺服器端的登入 cookie 在建立時就抓好（2026-12-05）：頁面裡「await 第一支 → 再呼叫第二支」時，第二支已經在 Nuxt 環境外，
  // 這時才呼叫 useRequestHeaders 會丟錯，被呼叫端當成「讀不到」（主機頁聯絡卡伺服器畫「讀不到」、瀏覽器畫「尚未登錄」就是這樣來的）。
  let ssrCookie: Record<string, string> | undefined
  if (import.meta.server) { try { ssrCookie = useRequestHeaders(['cookie']) } catch { /* 不在 Nuxt 環境內建立：呼叫時再抓 */ } }
  const reqHeaders = () => (import.meta.server ? ssrCookie ?? useRequestHeaders(['cookie']) : undefined)

  function isUnauthorized(err: any): boolean {
    return err?.statusCode === 401 || err?.response?.status === 401
  }

  async function handleSessionExpired() {
    if (redirectingToLogin) return
    redirectingToLogin = true

    // 清掉快取的登入身分，免得 layout 還顯示著使用者名稱
    const user = useState<string | null>('auth-user', () => null)
    const checked = useState<boolean>('auth-checked', () => false)
    user.value = null
    useState<string | null>('auth-level', () => null).value = null
    checked.value = true

    if (import.meta.client) {
      const route = useRoute()
      if (route.path !== '/login') {
        // 講清楚是「登入過期」而不是「系統壞了」，使用者才知道下一步該做什麼
        useToast().showToast('登入已過期，請重新登入', 'warn')
        await navigateTo('/login')
      }
    }
    // 導轉完成後解除閘門，之後真的再過期一次仍要能提示
    redirectingToLogin = false
  }

  async function apiFetch<T>(path: string, opts: Record<string, any> = {}, retried = false): Promise<T> {
    const headers = reqHeaders()
    const { quietTarget: _qt, ...fetchOpts } = opts
    try {
      return await $fetch<T>(path, {
        baseURL,
        credentials: 'include',
        ...fetchOpts,
        // CSRF（Q91）：非 GET 一律帶 X-CSRF-Token；呼叫端自己給的 headers 會合併進來
        headers: { ...headers, ...csrfHeaders(opts.method), ...usagePageHeaders(path), ...(opts.headers || {}) },
      })
    } catch (err: any) {
      if (isUnauthorized(err)) {
        await handleSessionExpired()
      }
      // 已帶確認參數（query、params 或寫在網址）就不再問（裁判題 7）
      const confirmed = opts.query?.confirm_in_window || opts.params?.confirm_in_window || path.includes('confirm_in_window=')
      const qwMsg = import.meta.client && !confirmed ? quietWindowPrompt(err) : null
      if (qwMsg) {
        // 12-01 使用者：盤中要人工確認 Y（「不想因這個被 AP 說是 SP 影響」）→ 確定／取消太容易手滑，改成要打 Y 才放行。
        // 呼叫端可帶 quietTarget（例：「DEMO-HOST01（10.99.1.18）」）讓確認框寫出目標主機，急查多台時不會按錯台（Antigravity 設計 12）。
        // 中文輸入法常打出全形「Ｙ」：先 NFKC 轉半形再比（程式 25）；按取消＝靜默，打錯字＝明講沒執行（不讓人以為按鈕壞了）。
        const tgt = opts.quietTarget ? `\n目標：${opts.quietTarget}` : ''
        const ans = window.prompt(`${qwMsg}${tgt}\n\n（會留下稽核紀錄：誰、何時、哪個動作）\n確定要執行請輸入 Y`, '')
        if (ans === null) {
          const e2: any = new Error('已取消：盤中靜默時段未確認執行')
          e2.cancelled = true
          throw e2
        }
        if (ans.normalize('NFKC').trim().toUpperCase() !== 'Y') {
          throw new Error(`沒有輸入 Y（輸入的是「${ans.slice(0, 10)}」），這次沒有執行`)
        }
        return await apiFetch<T>(path, { ...opts, query: { ...(opts.query || {}), confirm_in_window: true } }, retried)
      }
      if (!retried && import.meta.client && isCsrfRejected(err)) {
        try {
          await $fetch('/api/auth/me', { baseURL: config.public.apiBase, credentials: 'include' })
        } catch { /* 連 /me 都失敗（例如登入過期）：沿用下面的錯誤處理 */ }
        return await apiFetch<T>(path, opts, true)
      }
      if (import.meta.client && isLevelRefused(err)) {
        useToast().showToast(err.data.detail, 'warn')
      }
      // 仍然往上拋：呼叫端可能要收掉自己的 loading 狀態，不能把錯誤吞掉
      throw err
    }
  }

  /** 同 apiFetch，但連同回應標頭一起回傳。分頁需要讀 X-Total-Count 才算得出總頁數，
   *  而 $fetch 只給 body。 */
  async function apiFetchWithHeaders<T>(
    path: string, opts: Record<string, any> = {},
  ): Promise<{ data: T; headers: Headers }> {
    const headers = reqHeaders()
    try {
      const res = await $fetch.raw<T>(path, {
        baseURL,
        credentials: 'include',
        ...opts,
        headers: { ...headers, ...csrfHeaders(opts.method), ...usagePageHeaders(path), ...(opts.headers || {}) },
      })
      return { data: res._data as T, headers: res.headers }
    } catch (err: any) {
      if (isUnauthorized(err)) {
        await handleSessionExpired()
      }
      throw err
    }
  }

  return { apiFetch, apiFetchWithHeaders }
}
