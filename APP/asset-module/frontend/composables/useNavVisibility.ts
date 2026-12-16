// 2.118.0（W-U100）選單項目顯示／隱藏＋指定首頁：全站共用一份狀態（側邊選單、搜尋、路由守門、各頁連結都吃這份）。
// 讀不到設定時「不當成全部顯示」（Antigravity 3c）：error 會記下來，路由守門與選單據此顯示錯誤，不放出被藏的頁。
import { V2_NAV, useV2Nav } from '~/composables/useNavV2'
import { mergeNavV2 } from '~/utils/navV2Merge'
import { moduleForRoute } from '~/utils/featureRoutes'
import { v2LegacyTarget } from '~/utils/v2LegacyMap'
import { CLOSED_PATH, LOCKED_ITEMS, isHiddenPath, resolveLanding, visibleItems } from '~/utils/navVisibility'

export interface NavVisibilityResp { hidden: string[]; home: string | null; updated_at?: string | null; updated_by?: string | null; locked?: string[]; can_edit?: boolean; corrupted?: boolean }

export function useNavVisibility() {
  const resp = useState<NavVisibilityResp | null>('v2-nav-vis', () => null)
  const error = useState<string>('v2-nav-vis-err', () => '')
  // 管理員按過「仍要預覽」的項目（這次開著的分頁內有效，重新整理就沒了）
  const previews = useState<string[]>('v2-nav-vis-preview', () => [])
  const hidden = computed<string[]>(() => resp.value?.hidden ?? [])
  const home = computed<string | null>(() => resp.value?.home ?? null)
  const loaded = computed(() => !!resp.value)
  // R1（審查 2.118.0 必修 1）：需要 Nuxt 執行環境的東西一律在這裡（同步階段）先取好。本專案沒開 asyncContext，
  // await 之後才呼叫 useApi()／useAuth()… 在伺服器端拿不到環境會丟錯，第一次載入 / 就被當成「設定讀不到」。
  const { apiFetch } = useApi()
  const auth = useAuth()
  const nav = useV2Nav()
  const flags = useFeatureFlags()

  /** 讀設定；成功回 true。失敗不快取（下一次換頁會再試），回 false 並把原因放 error。 */
  async function ensureLoaded(force = false): Promise<boolean> {
    if (resp.value && !force) return true
    try {
      const r = await apiFetch<NavVisibilityResp>('/api/v2/nav-visibility')
      resp.value = { ...r, hidden: Array.isArray(r?.hidden) ? r.hidden : [], home: r?.home ?? null }
      error.value = ''
      return true
    } catch (e: any) {
      error.value = `選單設定讀不到：${e?.data?.detail ?? e?.message ?? '未知錯誤'}`
      return false
    }
  }
  function setResp(r: NavVisibilityResp) { resp.value = r; error.value = '' }

  /** 這個路徑（含子路徑）現在能不能給人看：被藏、或設定還沒載入／讀不到（不當成全部顯示）就是不能。系統設定永遠可以。 */
  function canSee(to: string | { path?: string } | null | undefined): boolean {
    let path = typeof to === 'string' ? to : (to?.path ?? '')
    if (!path) return true
    // R1（審查第 5 點）：舊版網址（/risk、/assets/x…）先換算成新版網址再判斷，跟舊網址自動轉址同一支（v2LegacyTarget）；
    // 我的最愛、追蹤處理的連結都走這裡，不各自換算。
    if (!path.toLowerCase().startsWith('/v2')) {
      const [pp, qs] = (path.split('#')[0] || '').split('?')
      const t = v2LegacyTarget(pp || '', Object.fromEntries(new URLSearchParams(qs || '')))
      if (t) path = t.path
    }
    const p = path.split(/[?#]/)[0] || ''
    if (LOCKED_ITEMS.some(l => p === l || p.startsWith(l + '/'))) return true
    // R1（審查必修 3a）：設定還沒載入或讀不到都不能當成全部顯示——連結先不出現，載入後（狀態是共用的）自動出來
    if (!resp.value) return false
    return !isHiddenPath(path, hidden.value)
  }

  function allowPreview(to: string) { if (!previews.value.includes(to)) previews.value = [...previews.value, to] }

  /** 「系統入口」要去哪：照目前登入者實際看得到的選單＋指定的首頁（選單排列、功能開關、角色都算進去）。 */
  async function resolveEntry(): Promise<{ path: string; query?: Record<string, string> }> {
    const isAdmin = auth.isAdmin
    await Promise.all([nav.load(), flags.ensureLoaded()])
    if (!(await ensureLoaded())) return { path: CLOSED_PATH, query: { err: '1' } }
    // 選單排列（管理員拖拉的順序）＋只給管理員的項目，照外框 layouts/v2.vue 同一套
    const groups = mergeNavV2(V2_NAV, nav.resp.value?.layout).groups
    const vis = visibleItems(groups as any, {
      hidden: hidden.value, isAdmin: isAdmin.value,
      moduleOff: (to: string) => { const k = moduleForRoute(to); return !!k && !flags.isEnabled(k) },
    })
    return resolveLanding(vis, home.value)
  }

  return { resp, hidden, home, loaded, error, previews, ensureLoaded, setResp, canSee, allowPreview, resolveEntry }
}
