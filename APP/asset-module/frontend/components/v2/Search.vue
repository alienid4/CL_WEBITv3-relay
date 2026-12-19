<script setup lang="ts">
// 2.x 全站搜尋框（外框頂端固定一個，compact）：輸入即顯示（主機／業務系統分組，最符合的一筆在最上面），Enter 開啟。
// 比對規則在後端（/api/v2/search＝值班卡同一套），這裡不另比。
// 2.007.14（使用者：「舊版有搜尋，現在還有嗎」）：補「服務／埠」（後端 host_service）與「功能」（選單＋常用頁籤，前端比對，打「盤點」直接跳頁）。近期查詢存在這台瀏覽器（localStorage，讀寫失敗就不記）；框是空的時點進去，下拉顯示近期查詢（2026-10-28：1.1 的「近期查詢」頁籤拿掉，改到這裡）。
import type { V2Badge as Badge } from '~/types/v2'
import { buildFeatureIndex, visibleFeatures, searchFeatureEntries, splitFeatureHits, looksLikeIp, FEATURE_MAX, KIND_LABEL, TIER, type FeatureHit } from '~/utils/featureSearch'
import { useFeatureCtx } from '~/composables/useFeatureCtx'
interface MRow { key: string; hostname: string; ip: string | null; asset_serial?: string | null; system: string | null; where: string; badge: Badge; retired: boolean }
interface SRow { api_id: string; name: string | null; machines: number }
interface VRow { ip: string; port: number; service: string; hostname: string; key: string; local_only: boolean }
interface GRow { cidr: string; location: string | null; environment: string | null; vlan: string | null; purpose: string | null; contains: boolean; vc: string | null; vc_n: number; vc_other: number }
interface Res { q: string; top: (MRow & { kind: 'machine' }) | (SRow & { kind: 'system' }) | null; machines: MRow[]; systems: SRow[]; services?: VRow[]; segments?: GRow[]; total: number }
const props = withDefaults(defineProps<{ big?: boolean; autofocus?: boolean; compact?: boolean }>(), { big: false, autofocus: false, compact: false })
const { apiFetch } = useApi()
const { user } = useAuth()
const { canSee, ensureLoaded: ensureVis } = useNavVisibility()
const { ctx: featCtx, ensureFlags } = useFeatureCtx()
const q = ref('')
const res = ref<Res | null>(null)
const busy = ref(false)
const err = ref('')
const hi = ref(0)
let timer: ReturnType<typeof setTimeout> | null = null
let seq = 0
// 近期查詢（U103 5d）：依登入帳號分開存，登出就清掉，顯示前再過一次頁面開關（2.1 被藏就不顯示）；換人用同一台電腦不會看到前一個人查過什麼
const RECENT = 'webit-v2-recent'
const recentKey = () => `${RECENT}:${user.value ?? ''}`
const recent = ref<{ q: string; label: string }[]>([])
function readRecent() {
  try {
    localStorage.removeItem(RECENT)         // 舊版不分帳號的那一份：用掉就丟，不沿用
    recent.value = JSON.parse(localStorage.getItem(recentKey()) || '[]').slice(0, 6)
  } catch { recent.value = [] /* 無痕／封鎖儲存：不記近期查詢 */ }
}
function remember(q2: string, label: string) {
  const list = [{ q: q2, label }, ...recent.value.filter(x => x.q !== q2)].slice(0, 6)
  recent.value = list
  try { localStorage.setItem(recentKey(), JSON.stringify(list)) } catch { /* 存不了就算了，不影響查詢 */ }
}
function clearRecent() {
  recent.value = []
  try { Object.keys(localStorage).filter(k => k === RECENT || k.startsWith(`${RECENT}:`)).forEach(k => localStorage.removeItem(k)) } catch { /* 無痕／封鎖儲存：本來就沒存 */ }
}
const recentShown = computed(() => (canSee('/v2/machine/x') ? recent.value : []))
watch(user, (u, old) => { if (old && !u) clearRecent(); else readRecent() })
// 頁面開關與功能模組：開搜尋時讀一次、之後每次點進輸入框最多每 30 秒重讀一次，管理員剛改完，別人下一次用搜尋就看得到新狀態
let lastVis = 0
function refreshVis() { const n = Date.now(); if (n - lastVis > 30000) { lastVis = n; ensureVis(true) } }
onMounted(() => { readRecent(); ensureVis(); ensureFlags() })
const focused = ref(false)
function blurLater() { setTimeout(() => { focused.value = false }, 150) }
// 功能（U103）：索引＝選單各頁＋各頁頁籤＋設定子頁（content/featureIndex.json），同義詞在 content/featureSynonyms.json；
// 每一條都先過「這個人現在看不看得到」（管理員限定、頁面開關、功能模組），看不到的跟查無一樣，不洩漏存在
const featIndex = buildFeatureIndex()
const shownFeats = computed(() => visibleFeatures(featIndex, featCtx.value))
const featHits = computed<FeatureHit[]>(() => (q.value.trim() ? searchFeatureEntries(q.value, shownFeats.value) : []))
const featSplit = computed(() => splitFeatureHits(featHits.value, { ip: looksLikeIp(q.value) }))
type Scope = 'all' | 'feat' | 'host' | 'sys'
const scope = ref<Scope>('all')
const hostItems = computed(() => [
  ...(res.value?.segments ?? []).map(g => ({ kind: 'segment' as const, g })),
  ...(res.value?.machines ?? []).map(m => ({ kind: 'machine' as const, m })),
])
const sysItems = computed(() => (res.value?.systems ?? []).map(s => ({ kind: 'system' as const, s })))
const svcItems = computed(() => (res.value?.services ?? []).map(v => ({ kind: 'service' as const, v })))
const featItem = (h: FeatureHit) => ({ kind: 'feature' as const, h })
// 排序：只有「編號／名稱完全相同、名稱開頭相同」的功能置頂（最多 3 筆）；其餘功能排在主機、系統後面（主機名剛好含功能關鍵字時不被擠掉）。
// 輸入像 IP（三個點以上）或網段時功能不插隊。後端挑出的最符合那一筆（主機或系統）遇到「名稱開頭」層級的功能時排在前面，遇到編號／名稱完全相同才讓功能先。
const flat = computed(() => {
  const total = featHits.value.length
  let list: any[]
  if (scope.value === 'feat') list = featHits.value.slice(0, FEATURE_MAX).map(featItem)
  else if (scope.value === 'host') list = [...hostItems.value, ...svcItems.value]
  else if (scope.value === 'sys') list = sysItems.value
  else {
    const { strong, weak } = featSplit.value
    const weakShown = weak.slice(0, Math.max(FEATURE_MAX - strong.length, 0))
    const data = [...hostItems.value, ...sysItems.value, ...svcItems.value]
    const hostFirst = !!res.value?.top && !strong.some(h => h.tier <= TIER.NAME_EQ)
    list = hostFirst ? [...data, ...strong.map(featItem), ...weakShown.map(featItem)] : [...strong.map(featItem), ...data, ...weakShown.map(featItem)]
  }
  // 輸入像 IP／網段時是在找設備，不放「看全部功能」那一列（半夜查告警 IP 畫面越乾淨越好）
  return looksLikeIp(q.value) ? list : [...list, { kind: 'allfeat' as const, n: total }]
})
const realCount = computed(() => flat.value.filter(x => x.kind !== 'allfeat').length)
const scopes = computed(() => [
  { k: 'all' as Scope, label: '全部', n: null as number | null },
  { k: 'feat' as Scope, label: '功能', n: featHits.value.length },
  { k: 'host' as Scope, label: '主機', n: (res.value?.segments?.length ?? 0) + (res.value?.total ?? 0) + (res.value?.services?.length ?? 0) },
  { k: 'sys' as Scope, label: '系統', n: res.value?.systems?.length ?? 0 },
])
// 「全部功能」面板（可搜尋、可排序、可匯出）：頂端按鈕與下拉最下面那一列都開它
const panelOpen = ref(false)
const panelQ = ref('')
function openPanel(initial = '') { panelQ.value = initial; panelOpen.value = true; done() }
function openItem(it: any) {
  if (it.kind === 'machine') return openMachine(it.m.key, it.m.hostname, it.m.asset_serial)
  if (it.kind === 'system') return openSystem(it.s.api_id)
  if (it.kind === 'service') return openMachine(it.v.key, it.v.hostname)
  if (it.kind === 'segment') { remember(q.value.trim(), it.g.cidr); done(); return navigateTo(`/v2/settings?st=segments&sq=${encodeURIComponent(it.g.cidr)}&cidr=${encodeURIComponent(it.g.cidr)}`) }
  if (it.kind === 'allfeat') return openPanel(q.value.trim())
  done()
  navigateTo(it.h.e.to)
}
function onInput() {
  hi.value = 0
  if (timer) clearTimeout(timer)
  const v = q.value.trim()
  if (!v) scope.value = 'all'
  if (v.length < 2) { res.value = null; return }
  timer = setTimeout(async () => {
    const my = ++seq
    busy.value = true
    try {
      const r = await apiFetch<Res>('/api/v2/search', { query: { q: v } })
      if (my === seq) { res.value = r; err.value = '' }
    } catch (e: any) {
      if (my === seq) err.value = `搜尋失敗：${e?.data?.detail ?? e?.message ?? '未知錯誤'}`
    } finally { if (my === seq) busy.value = false }
  }, 200)
}
// 2.066.3（使用者 11-13）：點「近期查詢」用 mousedown.prevent，輸入框沒失焦→下拉一直蓋在頁面上，看起來像點了沒反應；選完一律收起下拉並讓輸入框失焦
function done() {
  res.value = null; if (props.compact) q.value = ''
  focused.value = false
  if (import.meta.client) (document.activeElement as HTMLElement | null)?.blur?.()
}
// 用資產編號（或 machine_key）去開主機履歷，不用顯示名：沒有主機名的設備顯示名是分類（例「虛擬化平台」），拿它去查會查無（使用者 11-03 回報，一台 ESXi）
function openMachine(key: string, label: string, serial?: string | null) { const q = serial || key || label; remember(q, label || q); done(); navigateTo(`/v2/machine/${encodeURIComponent(q)}`) }
function openSystem(api: string) { remember(api, api); done(); navigateTo(`/v2/system/${encodeURIComponent(api)}`) }
function go() {
  const v = q.value.trim()
  if (!v) return
  const pick = realCount.value ? flat.value[hi.value] : undefined       // 一筆都沒有時，「看全部功能」那列只能用點的；Enter 照舊去查主機履歷
  if (res.value?.top && hi.value === 0 && (!pick || pick.kind === 'machine' || pick.kind === 'system' || pick.kind === 'service')) {
    const t = res.value.top
    return t.kind === 'machine' ? openMachine(t.key, t.hostname, t.asset_serial) : openSystem(t.api_id)
  }
  if (pick) return openItem(pick)
  remember(v, v)
  done()
  navigateTo(`/v2/machine/${encodeURIComponent(v)}`)        // 沒有提示也照樣去查（主機履歷會說明查無或列出候選）
}
function key(e: KeyboardEvent) {
  if (e.key === 'ArrowDown') { hi.value = Math.min(hi.value + 1, Math.max(flat.value.length - 1, 0)); e.preventDefault() }
  else if (e.key === 'ArrowUp') { hi.value = Math.max(hi.value - 1, 0); e.preventDefault() }
  else if (e.key === 'Escape') res.value = null
}
</script>

<template>
  <div class="sb" :class="{ big }">
    <div class="row">
      <label for="v2q" class="sr">搜尋</label>
      <input id="v2q" v-model="q" :autofocus="autofocus" autocomplete="off" placeholder="輸入 IP、主機名稱、資產編號、業務系統、服務、埠號或功能（例：10.99.1.18、nginx、1521、盤點）"
             @input="onInput" @keydown.enter.prevent="go" @keydown="key" @focus="readRecent(); refreshVis(); focused = true" @blur="blurLater">
      <button type="button" class="go" @click="go">搜尋</button>
      <button type="button" class="all" data-testid="feature-panel-open" @click="openPanel('')">全部功能</button>
    </div>
    <div v-if="err" class="err">{{ err }}</div>
    <div v-if="(res && q.trim().length >= 2) || featHits.length" class="drop" :class="{ float: compact }">
      <div class="scope" data-testid="search-scope">
        <button v-for="s in scopes" :key="s.k" type="button" class="chip" :class="{ on: scope === s.k }" @mousedown.prevent="scope = s.k; hi = 0">{{ s.label }}<span v-if="s.n !== null" class="muted"> {{ s.n }}</span></button>
      </div>
      <div v-if="!realCount" class="none">{{ busy ? '查詢中…' : '查無符合的網段、主機、業務系統、服務或功能；按 Enter 進一步查詢' }}</div>
      <template v-for="(it, i) in flat" :key="it.kind === 'segment' ? 'g' + it.g.cidr : it.kind === 'machine' ? it.m.key : it.kind === 'system' ? 's' + it.s.api_id : it.kind === 'service' ? `v${it.v.ip}:${it.v.port}` : it.kind === 'feature' ? 'f' + it.h.e.id : 'allfeat'">
        <div v-if="it.kind === 'segment' && i === 0" class="grp">網段</div>
        <div v-if="it.kind === 'machine' && (i === 0 || flat[i - 1].kind !== 'machine')" class="grp">主機{{ res.total > res.machines.length ? `（${res.total} 台，先列 ${res.machines.length}）` : '' }}</div>
        <div v-if="it.kind === 'system' && (i === 0 || flat[i - 1].kind !== 'system')" class="grp">業務系統</div>
        <div v-if="it.kind === 'service' && (i === 0 || flat[i - 1].kind !== 'service')" class="grp">服務／埠</div>
        <div v-if="it.kind === 'feature' && (i === 0 || flat[i - 1].kind !== 'feature')" class="grp">功能</div>
        <button v-if="it.kind === 'segment'" type="button" class="opt" :class="{ on: i === hi }" @mouseenter="hi = i" @click="openItem(it)">
          <span class="l"><span class="sys">網段</span><span><b>{{ it.g.location || '機房未填' }}</b>　{{ it.g.environment || '' }}{{ it.g.vlan ? `・VLAN ${it.g.vlan}` : '' }}{{ it.g.purpose ? `・${it.g.purpose}` : '' }}<br><span class="ver">{{ it.g.vc ? `VC ${it.g.vc}（這段 ${it.g.vc_n} 台 VM${it.g.vc_other ? `，另 ${it.g.vc_other} 台在別的 VC` : ''}）` : '這段沒有登記 VM，查不到 VC' }}</span></span></span>
          <span class="r">{{ i === hi ? 'Enter 開啟 ›' : it.g.cidr }}</span>
        </button>
        <button v-else-if="it.kind === 'machine'" type="button" class="opt" :class="{ on: i === hi }" @mouseenter="hi = i" @click="openMachine(it.m.key, it.m.hostname, it.m.asset_serial)">
          <span class="l"><V2TypeBadge :badge="it.m.badge" size="s" /><span><b>{{ it.m.hostname }}</b>　<span class="ver">{{ it.m.badge.version_label || it.m.badge.label }}{{ it.m.badge.vm ? ' VM' : '' }}</span>　{{ it.m.system || '未對應業務系統' }}・{{ it.m.where || '位置不明' }}<span v-if="it.m.retired" class="muted">（已退役）</span></span></span>
          <span class="r">{{ i === hi ? 'Enter 開啟 ›' : it.m.ip || '' }}</span>
        </button>
        <button v-else-if="it.kind === 'service'" type="button" class="opt" :class="{ on: i === hi }" @mouseenter="hi = i" @click="openItem(it)">
          <span class="l"><span class="sys">埠 {{ it.v.port }}</span><span><b>{{ it.v.service }}</b>　{{ it.v.hostname }}<span v-if="it.v.local_only" class="muted">（僅本機）</span></span></span>
          <span class="r">{{ i === hi ? 'Enter 開啟 ›' : it.v.ip }}</span>
        </button>
        <button v-else-if="it.kind === 'feature'" type="button" class="opt" :class="{ on: i === hi }" @mouseenter="hi = i" @click="openItem(it)">
          <span class="l"><span class="sys">{{ it.h.e.no }}</span><span>{{ it.h.e.label }}　<span class="muted">{{ it.h.e.kind === 'page' ? it.h.e.group : `${it.h.e.parentLabel}・${KIND_LABEL[it.h.e.kind]}` }}</span></span></span>
          <span class="r">{{ i === hi ? 'Enter 開啟 ›' : '功能' }}</span>
        </button>
        <button v-else-if="it.kind === 'allfeat'" type="button" class="opt" :class="{ on: i === hi }" data-testid="search-allfeat" @mouseenter="hi = i" @click="openItem(it)">
          <span class="l">{{ it.n ? `看全部 ${it.n} 項功能` : '到全部功能找' }}</span>
          <span class="r">全部功能 ›</span>
        </button>
        <button v-else-if="it.kind === 'system'" type="button" class="opt" :class="{ on: i === hi }" @mouseenter="hi = i" @click="openSystem(it.s.api_id)">
          <span class="l"><span class="sys">系統</span><span>{{ it.s.api_id }} {{ it.s.name || '' }}　{{ it.s.machines }} 台主機</span></span>
          <span class="r">{{ i === hi ? 'Enter 開啟 ›' : '業務系統' }}</span>
        </button>
      </template>
    </div>
    <div v-if="compact && focused && !q.trim() && recentShown.length" class="drop float">
      <div class="grp">近期查詢（此瀏覽器）</div>
      <button v-for="r in recentShown" :key="r.q" type="button" class="opt" @mousedown.prevent="openMachine(r.q, r.q)"><span class="l">{{ r.label }}</span></button>
    </div>
    <div v-if="recentShown.length && !compact" class="recent">近期查詢：
      <NuxtLink v-for="r in recentShown" :key="r.q" :to="`/v2/machine/${encodeURIComponent(r.q)}`">{{ r.label }}</NuxtLink>
    </div>
    <V2FeaturePanel :open="panelOpen" :initial-q="panelQ" @close="panelOpen = false" />
  </div>
</template>

<style scoped>
.sb { display: flex; flex-direction: column; gap: 10px; position: relative; }
.row { display: flex; gap: 8px; }
.sr { position: absolute; left: -9999px; }
input { flex-grow: 1; min-width: 0; border: 2px solid var(--brand); border-radius: 12px; padding: 12px 14px; font-size: 15px; font-family: inherit; outline: none; background: var(--card); color: var(--ink); }
.big input { border-radius: 14px; padding: 16px 18px; font-size: 18px; }
.go { border: 0; background: var(--brand); color: var(--type-on); border-radius: 12px; padding: 0 22px; font-size: 15px; font-family: inherit; cursor: pointer; }
.big .go { border-radius: 14px; padding: 0 26px; font-size: 18px; }
.go:hover { background: var(--brand-hover); }
.all { border: 1px solid var(--brand); background: var(--card); color: var(--brand-dark); border-radius: 12px; padding: 0 16px; font-size: 14px; font-family: inherit; cursor: pointer; white-space: nowrap; }
.big .all { border-radius: 14px; padding: 0 20px; font-size: 16px; }
.all:hover { background: var(--mint); }
.scope { display: flex; gap: 6px; padding: 2px 4px 6px; }
.chip { border: 1px solid var(--border-strong); background: var(--card); color: var(--ink); border-radius: 999px; padding: 2px 10px; font-size: 12px; font-family: inherit; cursor: pointer; }
.chip.on { background: var(--mint); border-color: var(--brand); color: var(--brand-dark); }
.drop.float { position: absolute; top: 100%; left: 0; right: 0; margin-top: 4px; z-index: 60; box-shadow: var(--shadow); max-height: 70vh; overflow-y: auto; }
.drop { background: var(--card); border: 1px solid var(--border); border-radius: 12px; padding: 8px; display: flex; flex-direction: column; gap: 2px; }
.grp { font-size: 12px; color: var(--ink-aux); padding: 6px 12px 2px; }
.opt { display: flex; justify-content: space-between; align-items: center; gap: 10px; padding: 10px 12px; border-radius: 8px; border: 0; background: none; text-align: left; font-family: inherit; font-size: 14px; color: var(--ink); cursor: pointer; }
.opt.on { background: var(--st-online-bg); }
.l { display: inline-flex; align-items: center; gap: 10px; min-width: 0; }
.r { color: var(--brand-dark); white-space: nowrap; font-size: 13px; }
.sys { width: 32px; height: 32px; border-radius: 8px; background: var(--card); border: 1px solid var(--border); display: inline-flex; align-items: center; justify-content: center; font-size: 11px; flex: none; }
.none { padding: 10px 12px; color: var(--ink-aux); font-size: 14px; }
.recent { font-size: 13px; color: var(--ink-aux); display: flex; gap: 12px; flex-wrap: wrap; }
.recent a { color: var(--link); }
.muted { color: var(--muted); }
.ver { font-size: 12px; color: var(--ink-aux); }
.err { color: var(--bad); font-size: 13px; }
</style>
