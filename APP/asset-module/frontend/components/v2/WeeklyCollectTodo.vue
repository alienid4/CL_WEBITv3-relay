<script setup lang="ts">
// 6.1 納管作業頁首的「每週整片收集」一行（W-U96b；操作層）：狀態用固定用語，沒事不展開；
// 有阻擋項才列「要你處理（N 件）」，每件一顆按鈕：確認暴增、確認排除段清單（6.1 內開視窗）、或連到該處理的地方。
// 讀 GET /api/collect/dispatch/weekly（狀態、pre_check、todo）；確認送 PUT，而且一次只送一種確認（後端混送回 400）。
// 非管理員：只看得到狀態與事項文字，沒有按鈕、沒有設定連結。
interface Todo { kind: string; text: string; action: string }
interface Blocker { kind: string; text: string; base?: number | null; count?: number; grow?: number | null; pct?: number; abs?: number; hit?: string[]; fingerprint?: string }
interface Weekly { enabled: boolean; weekday_label: string; time: string; source: string; target_count: number; state: string
  deferred: boolean; next_run: string | null; todo: Todo[]; pre_check: { ok: boolean; blockers: Blocker[] }
  last_success: { finished_at: string | null; started_at: string } | null; baseline_has_snapshot: boolean }

const { apiFetch } = useApi()
const { showToast } = useToast()
const { isAdmin } = useAuth()
const route = useRoute()
const errMsg = (e: any) => { const x = e?.data?.detail; return typeof x === 'string' ? x : x?.message ?? e?.message ?? '未知錯誤' }

const w = ref<Weekly | null>(null)
const err = ref('')
async function load() {
  err.value = ''
  try { w.value = await apiFetch<Weekly>('/api/collect/dispatch/weekly') }
  catch (e: any) { err.value = `每週收集狀態讀取失敗：${errMsg(e)}` }
}
// ready＝頁面首屏目前頁籤已載完才發請求（6.1 一掛上就打 weekly 會跟待納管清單搶資料庫）；沒傳 ready 的呼叫端維持掛上就載
const props = withDefaults(defineProps<{ ready?: boolean }>(), { ready: true })
let started = false
function start() { if (started) return; started = true; void load() }
onMounted(() => { if (props.ready) start() })
watch(() => props.ready, (v) => { if (v) start() })

const line = computed(() => {
  const s = w.value
  if (!s) return ''
  if (!s.enabled) return '已停用'
  const src = s.source === 'auto' ? `自動 ${s.target_count} 個位址` : `手動 ${s.target_count} 個位址`
  return `${s.weekday_label} ${s.time}・${src}`
})
const tone = computed(() => ({ 正常: 'ok', 已停用: 'none' } as Record<string, string>)[w.value?.state ?? ''] ?? 'bad')
const blocker = (k: string) => w.value?.pre_check.blockers.find(b => b.kind === k)
const settingsLink = '/v2/settings?st=identity&sub=schedule&from=onboard'
const ACTION_LINK: Record<string, string> = { segments: '/v2/settings?st=segments', log: '/v2/onboard?tab=collectlog', settings: settingsLink }
const ACTION_LABEL: Record<string, string> = { surge: '確認這個數字', unparsed: '看清單並確認', segments: '去網段配置表', log: '看收集紀錄', settings: '⚙ 設定' }

// ---- 確認暴增 ----
const surgeOpen = ref(false)
const confirmBusy = ref(false)
const diff = ref<string | null>(null)
async function confirmSurge() {
  const b = blocker('surge')
  if (!b || confirmBusy.value) return
  confirmBusy.value = true
  try {
    const s = await apiFetch<any>('/api/collect/dispatch/weekly', { method: 'PUT', body: { accept_surge: true, accept_surge_count: b.count } })
    showToast(s.accept_note ?? '已確認', 'success')
    surgeOpen.value = false
    await load()
  } catch (e: any) {
    showToast(`確認失敗：${errMsg(e)}`, 'error')
    await load()
  } finally {
    confirmBusy.value = false
  }
}
// ---- 確認排除段清單 ----
const listOpen = ref(false)
async function confirmUnparsed() {
  const b = blocker('unparsed_advice')
  if (!b || confirmBusy.value) return
  confirmBusy.value = true
  try {
    const s = await apiFetch<any>('/api/collect/dispatch/weekly', { method: 'PUT', body: { accept_unparsed_fingerprint: b.fingerprint } })
    showToast(s.accept_note ?? '已確認', 'success')
    listOpen.value = false
    await load()
  } catch (e: any) {
    showToast(`確認失敗：${errMsg(e)}`, 'error')
    await load()
  } finally {
    confirmBusy.value = false
  }
}
function act(t: Todo) {
  if (t.action === 'surge') surgeOpen.value = true
  else if (t.action === 'unparsed') listOpen.value = true
  else if (ACTION_LINK[t.action]) navigateTo(ACTION_LINK[t.action])
}
const hitText = (b?: Blocker) => (b?.hit ?? []).map(h => (h === 'pct' ? `超過 ${b?.pct}%` : h === 'abs' ? `超過 ${b?.abs} 個` : '還沒有比對基準')).join('、')
</script>

<template>
  <div class="wk" data-test="weekly-todo">
    <span v-if="err" class="err">{{ err }}</span>
    <template v-else-if="w">
      <span class="lb">每週收集</span>
      <span>{{ line }}</span>
      <span class="st" :class="tone" data-test="weekly-todo-state">・{{ w.state }}</span>
      <span class="muted" data-test="weekly-todo-last">最近跑完 {{ w.last_success ? (w.last_success.finished_at || w.last_success.started_at) : '還沒跑完過' }}</span>
      <span v-if="w.deferred" class="tag warn">延後，等靜默時段結束補跑</span>
      <NuxtLink v-if="route.query.from === 'schedule' && isAdmin" class="lnk" :to="settingsLink">← 回每週收集設定</NuxtLink>
      <div v-if="w.todo.length" class="todo" data-test="weekly-todo-list">
        <b>要你處理（{{ w.todo.length }} 件）</b>
        <div v-for="t in w.todo" :key="t.kind" class="item" :data-kind="t.kind">
          <span>● {{ t.text }}</span>
          <button v-if="isAdmin" type="button" class="btn" :data-test="`weekly-act-${t.kind}`" @click="act(t)">{{ ACTION_LABEL[t.action] ?? '處理' }}</button>
        </div>
      </div>
    </template>

    <!-- 確認暴增 -->
    <div v-if="surgeOpen && blocker('surge')" class="mask" @click.self="surgeOpen = false">
      <div class="dlg" role="dialog" aria-modal="true" data-test="weekly-surge-dialog">
        <b>確認暴增</b>
        <div class="kv"><span>上次</span><b>{{ blocker('surge')!.base ?? '—' }}</b><span>現在</span><b>{{ blocker('surge')!.count }}</b>
          <span>多</span><b>{{ blocker('surge')!.grow ?? '—' }}</b><span class="muted">{{ hitText(blocker('surge')) }}</span></div>
        <div class="row">
          <button type="button" class="btn ghost" data-test="weekly-surge-added" @click="diff = 'surge_added'">多出來的清單</button>
          <button type="button" class="btn ghost" @click="diff = 'surge_removed'">少掉的清單</button>
        </div>
        <div class="row">
          <button type="button" class="btn" :disabled="confirmBusy" data-test="weekly-surge-confirm" @click="confirmSurge">確認 {{ blocker('surge')!.count }} 個</button>
          <button type="button" class="btn ghost" @click="surgeOpen = false">先不要</button>
          <InfoNote>確認後用現在的數字當新的煞車基準，下一次排定時間才會跑；要提早請在「開始收集」手動跑。數字跟後端重算不一致會擋下並顯示新數字。</InfoNote>
        </div>
      </div>
    </div>

    <!-- 確認排除段清單 -->
    <div v-if="listOpen && blocker('unparsed_advice')" class="mask" @click.self="listOpen = false">
      <div class="dlg" role="dialog" aria-modal="true" data-test="weekly-unparsed-dialog">
        <b>這 {{ blocker('unparsed_advice')!.count }} 段解析不出：段裡的主機不會被排除，會照收</b>
        <div class="row">
          <NuxtLink class="btn" to="/v2/settings?st=segments">去網段配置表改</NuxtLink>
          <button type="button" class="btn ghost" @click="diff = 'unparsed'">看清單</button>
          <button type="button" class="btn ghost" :disabled="confirmBusy" data-test="weekly-unparsed-confirm" @click="confirmUnparsed">確認這份清單</button>
          <InfoNote>確認＝你知道這幾段解析不出、段裡的主機照收；清單之後有任何變動（多一段、少一段、改字）都要重新確認。強制排除段解析不出不能用確認放行，要改資料。</InfoNote>
        </div>
      </div>
    </div>

    <V2WeeklyCollectDrawer v-if="diff" :kind="diff" @close="diff = null" />
  </div>
</template>

<style scoped>
.wk { display: flex; gap: 8px; align-items: center; flex-wrap: wrap; font-size: 13px; margin-top: 4px; }
.lb { color: var(--ink-soft); }
.st.ok { color: var(--good); }
.st.bad { color: var(--bad); }
.st.none { color: var(--muted); }
.tag.warn { color: var(--warn-text); background: var(--warn-soft); border-radius: 6px; padding: 1px 8px; font-size: 12px; }
.todo { flex-basis: 100%; border-left: 3px solid var(--warn); padding: 2px 10px; }
.item { display: flex; gap: 8px; align-items: center; padding: 2px 0; }
.btn { border: 1px solid var(--brand); background: var(--brand); color: var(--card); border-radius: 8px; padding: 3px 12px; font-size: 12.5px; font-family: inherit; cursor: pointer; text-decoration: none; }
.btn.ghost { background: var(--card); color: var(--brand); }
.btn:disabled { opacity: .5; }
.err { color: var(--bad); }
.muted { color: var(--muted); font-size: 12.5px; }
.lnk { font-size: 12px; color: var(--brand); }
.mask { position: fixed; inset: 0; background: rgba(0, 0, 0, .25); z-index: 40; display: flex; align-items: center; justify-content: center; }
.dlg { background: var(--card); border-radius: var(--radius); padding: 14px 18px; min-width: 360px; max-width: 640px; display: flex; flex-direction: column; gap: 10px; }
.kv { display: grid; grid-template-columns: auto auto auto auto auto auto; gap: 4px 10px; align-items: baseline; }
.kv b { font-family: var(--disp); font-size: 16px; }
.row { display: flex; gap: 8px; align-items: center; flex-wrap: wrap; }
</style>
