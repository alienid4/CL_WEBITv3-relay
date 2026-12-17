<script setup lang="ts">
// 2.118.0（W-U100）⚙ 系統 › 功能開關 上區「頁面（只藏入口）」：選單 10 組＋系統設定逐頁一個開關、每組一顆整組開關、
// 首頁下拉、已隱藏的勾選批次放回。使用者 12-16：「不是有設計功能開關，想關什麼就關什麼？」→ 放在他會找的功能開關頁，
// 選單管理（拖拉排列）只留一個連結過來，不兩個地方都能改。
// 存 /api/v2/nav-visibility（app_settings.nav_v2_visibility，跟選單排列、模組開關都分開）；每按一次就存。
// 後端擋三件事：不可藏系統設定、一般使用者除系統設定外至少剩一頁、首頁要選一般使用者看得到的頁。
import { V2_NAV, type V2NavGroup } from '~/composables/useNavV2'
import { LOCKED_ITEMS, navCatalog } from '~/utils/navVisibility'
import type { NavVisibilityResp } from '~/composables/useNavVisibility'

const { apiFetch } = useApi()
const { guardedFetch } = useGuardedFetch()
const { showToast } = useToast()
const navVis = useNavVisibility()
const errMsg = (e: any) => { const d = e?.data?.detail; return typeof d === 'string' ? d : d?.message ?? e?.message ?? '未知錯誤' }

const vis = ref<NavVisibilityResp | null>(null)
const visErr = ref('')
const busy = ref(false)
const CATALOG = navCatalog()
const KNOWN = new Set(CATALOG.map(c => c.to))
const canEdit = computed(() => !!vis.value?.can_edit)
const hiddenSet = computed(() => new Set((vis.value?.hidden ?? []).filter(h => KNOWN.has(h))))
const isLocked = (to: string) => LOCKED_ITEMS.includes(to)
const curHome = computed(() => vis.value?.home ?? null)
const labelOf = (to: string) => { const c = CATALOG.find(x => x.to === to); return c ? `${c.no} ${c.label}` : to }

async function load() {
  visErr.value = ''
  try { vis.value = await apiFetch<NavVisibilityResp>('/api/v2/nav-visibility') } catch (e: any) { visErr.value = `頁面顯示設定讀不到：${errMsg(e)}` }
}
onMounted(load)

async function save(hidden: string[], home: string | null, okMsg: string) {
  busy.value = true
  try {
    const r = await guardedFetch<NavVisibilityResp>('/api/v2/nav-visibility', { method: 'PUT', body: { hidden, home, catalog: CATALOG } })
    vis.value = r; navVis.setResp(r)
    showToast(okMsg, 'success')
  } catch (e: any) { showToast(`存檔失敗：${errMsg(e)}`, 'error') } finally { busy.value = false }
}
// 藏掉的剛好是首頁 → 首頁改回預設（不然後端會擋「首頁要看得到」）
function homeAfter(hidden: string[]) { return curHome.value && hidden.includes(curHome.value) ? null : curHome.value }
function setHidden(to: string, hide: boolean) {
  const cur = [...hiddenSet.value]
  const next = hide ? [...cur, to] : cur.filter(x => x !== to)
  const home = homeAfter(next)
  void save(next, home, `${hide ? '已隱藏' : '已放回'}：${labelOf(to)}${home !== curHome.value ? '（首頁改回預設）' : ''}`)
}
const groupTos = (g: V2NavGroup) => g.items.map(it => it.to).filter(t => !isLocked(t))
const groupAllHidden = (g: V2NavGroup) => groupTos(g).length > 0 && groupTos(g).every(t => hiddenSet.value.has(t))
function setGroupHidden(g: V2NavGroup, hide: boolean) {
  const tos = groupTos(g)
  const cur = [...hiddenSet.value]
  const next = hide ? [...new Set([...cur, ...tos])] : cur.filter(x => !tos.includes(x))
  const home = homeAfter(next)
  void save(next, home, `${hide ? '整組隱藏' : '整組顯示'}：${g.no} ${g.label}${home !== curHome.value ? '（首頁改回預設）' : ''}`)
}
// 已隱藏的勾選後批次放回（不做「一鍵全放」，免得把還沒接通的頁一次放出來；Antigravity 1b）
const restorePick = ref<string[]>([])
function restorePicked() {
  const pick = restorePick.value
  if (!pick.length) return
  const next = [...hiddenSet.value].filter(x => !pick.includes(x))
  restorePick.value = []
  void save(next, curHome.value, `已放回 ${pick.length} 項`)
}
// 首頁下拉：只列一般使用者看得到的頁（沒被隱藏、不是只給管理員的）
const homeOptions = computed(() => CATALOG.filter(c => !c.admin && !hiddenSet.value.has(c.to)))
function onHome(ev: Event) {
  const v = (ev.target as HTMLSelectElement).value || null
  void save([...hiddenSet.value], v, `首頁：${v ? labelOf(v) : '預設（第一個看得到的頁）'}`)
}
</script>

<template>
  <section class="pv" data-testid="page-vis">
    <div class="hd">
      <b class="ttl">頁面（只藏入口）</b>
      <NuxtLink class="lnk" to="/v2/settings?st=nav" data-testid="nav-editor-link">選單管理 ›</NuxtLink>
      <span class="vwarn" data-testid="nav-vis-warn">只藏入口，不是權限控管；要真的停用請用功能開關</span>
      <InfoNote>藏起來的頁：側邊選單、我的最愛、全站搜尋、各頁連到它的按鈕都不出現；直接打網址（含它底下的詳情頁）會看到「這一頁目前在這台系統沒有開放」。
        管理員也先看到同一張說明頁，可按「仍要預覽」。其他頁的編號不會跟著重排。後端功能照常運作，要真的停用請用下面的「模組」。
        系統設定不可以藏；一般使用者除了系統設定之外至少要留一頁。首頁＝登入後、點左上角「IT 戰情室」、錯誤頁「回首頁」去的地方，沒指定＝第一個看得到的頁。
        只影響這一台：設定存在這台自己的資料庫，不隨程式更新、公司包或選單排列的匯入匯出帶走；整庫備份還原會一起帶過去。每次變更都記在操作紀錄。</InfoNote>
    </div>
    <p v-if="visErr" class="err">{{ visErr }}</p>
    <p v-if="vis?.corrupted" class="err" data-testid="nav-vis-corrupted">頁面設定損壞，目前全部顯示，重新設定後存檔即可修復</p>
    <template v-if="vis">
      <div class="bar">
        <label class="homesel">首頁
          <select :value="curHome ?? ''" :disabled="!canEdit || busy" aria-label="首頁" data-testid="nav-home" @change="onHome">
            <option value="">預設（第一個看得到的頁）</option>
            <option v-for="c in homeOptions" :key="c.to" :value="c.to">{{ c.no }} {{ c.label }}</option>
          </select>
        </label>
        <span class="muted" data-testid="nav-hidden-count">已隱藏 {{ hiddenSet.size }} 頁</span>
      </div>
      <div v-if="hiddenSet.size" class="hlist" data-testid="nav-hidden-list">
        <label v-for="to in [...hiddenSet]" :key="to" class="hrow"><input v-model="restorePick" type="checkbox" :value="to" :disabled="!canEdit"> {{ labelOf(to) }}</label>
        <button v-if="canEdit" type="button" class="pri" :disabled="busy || !restorePick.length" data-testid="nav-restore" @click="restorePicked">放回勾選的 {{ restorePick.length }} 頁</button>
      </div>
      <div class="groups">
        <div v-for="g in V2_NAV" :key="g.no" class="grp" :data-testid="`vis-grp-${g.no}`">
          <div class="gh">
            <b>{{ g.no }} {{ g.label }}</b><span class="sp" />
            <button v-if="canEdit && groupTos(g).length" type="button" class="mini" :disabled="busy" :data-testid="`grp-toggle-${g.no}`"
                    @click="setGroupHidden(g, !groupAllHidden(g))">{{ groupAllHidden(g) ? '整組顯示' : '整組隱藏' }}</button>
          </div>
          <div v-for="it in g.items" :key="it.to" class="it" :class="{ off: hiddenSet.has(it.to) }">
            <span class="ino">{{ it.no }}</span><span class="lab">{{ it.label }}</span><span class="sp" />
            <span v-if="isLocked(it.to)" class="st muted">固定顯示</span>
            <template v-else>
              <span class="st" :class="hiddenSet.has(it.to) ? 'hid' : 'on'">{{ hiddenSet.has(it.to) ? '已隱藏' : '顯示中' }}</span>
              <button v-if="canEdit" type="button" class="mini" :disabled="busy" :data-testid="`vis-${it.to}`" @click="setHidden(it.to, !hiddenSet.has(it.to))">{{ hiddenSet.has(it.to) ? '顯示' : '隱藏' }}</button>
            </template>
          </div>
        </div>
      </div>
    </template>
  </section>
</template>

<style scoped>
.pv { display: flex; flex-direction: column; gap: 8px; margin-bottom: 18px; }
.hd, .bar { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; }
.ttl { font-size: 15px; color: var(--ink); }
.lnk { font-size: 12.5px; color: var(--brand); }
.vwarn { font-size: 12.5px; color: var(--warn-text); background: var(--warn-soft); border-radius: 6px; padding: 1px 8px; }
.homesel { font-size: 13px; color: var(--ink-soft); display: inline-flex; align-items: center; gap: 6px; }
.homesel select { font-family: inherit; font-size: 12.5px; padding: 2px 6px; border: 1px solid var(--border-strong); border-radius: 6px; background: var(--card); color: var(--ink); max-width: 240px; }
.muted { color: var(--muted); font-size: 13px; }
.err { color: var(--bad); font-size: 13px; }
.hlist { display: flex; flex-wrap: wrap; align-items: center; gap: 6px 14px; border: 1px solid var(--border); border-radius: var(--radius); background: var(--sub); padding: 8px 10px; }
.hrow { display: inline-flex; align-items: center; gap: 6px; font-size: 13px; }
.groups { display: grid; grid-template-columns: repeat(auto-fill, minmax(280px, 1fr)); gap: 10px; }
.grp { border: 1px solid var(--border); border-radius: var(--radius); background: var(--card); padding: 8px 10px; }
.gh { display: flex; align-items: center; gap: 6px; padding-bottom: 6px; border-bottom: 1px solid var(--line); font-size: 13.5px; }
.it { display: flex; align-items: center; gap: 6px; padding: 4px 2px; font-size: 13px; }
.it.off .lab { color: var(--muted); }
.ino { font-family: var(--disp); color: var(--ink-soft); min-width: 30px; }
.sp { flex: 1; }
.st { font-size: 12px; }
.st.on { color: var(--good); }
.st.hid { color: var(--warn-text); }
.mini { font-family: inherit; font-size: 12px; padding: 2px 10px; border-radius: 6px; border: 1px solid var(--border-strong); background: var(--card); color: var(--ink); cursor: pointer; }
.mini:disabled { opacity: .4; cursor: default; }
.pri { font-family: inherit; font-size: 13px; padding: 3px 12px; border-radius: 8px; border: 0; background: var(--brand); color: var(--type-on); cursor: pointer; }
.pri:disabled { opacity: .5; cursor: default; }
</style>
