<script setup lang="ts">
// 1.4 追蹤處理（2.044.0，需求 R10）：原首頁「待處理事項」搬來這裡，展開成一筆一列。第一版唯讀彙整（指派／回覆／結案是第二階段）。
// 資料＝/api/v2/track（v2_today.track）：進行中事件、掃描無回應、保固（已過期＋90 天內）、單點風險、逾期未重開機、容量預警、硬體異常，
// 每一類跟它原本那一頁同一支計算（點「原頁」看完整頁籤）。
// 加總＝下鑽：上面每張卡的數字＝這一類的列數；點卡片＝把下面清單篩成這一類（同一份 rows）。
// 篩選（類別、等級、今日新增、關鍵字）都寫進網址，可以分享。項次＝預設排序的固定編號，篩選、重排後同一筆還是同一號。
// 畫面重看（2026-11-15）：一行結論＋要你處理；「今日」「IP」兩欄收進對象格（標籤＋灰字），匯出照舊有這兩欄。
// 2026-12-04（戰情室第 3 線）：頁籤「要追的清單／經常出事主機／處理時效」；高風險滿 N 個工作日＝逾期（卡片＋要你處理，可下鑽）；
// 標已處理改兩種：「處理完，請系統再檢查」（轉綠才結案，人不能直接結案）、「延遲生效，觀察中 N 天」；再檢查仍在＝標「處理後仍未轉綠」。
import { navCatalog, newNumbering } from '~/composables/useNav'
import { ticketDraft, ticketText } from '~/utils/trackTicket'
import { ENTRY_PATH } from '~/utils/navVisibility'
definePageMeta({ layout: 'v2' })
interface Cat { key: string; label: string; link: string; n: number; high: number; status: string; note: string | null }
interface Track { generated_at: string; categories: Cat[]; rows: any[]; total: number; high: number; follow?: { overdue: number; escalate_enabled: boolean; workdays: number; tracked: boolean }; changes: { prev_day: string | null; new: number | null; resolved: number | null; reason: string | null; resolved_items: any[]; latest_at?: string | null; baseline_at?: string | null } }
const { apiFetch } = useApi()
const route = useRoute()
const router = useRouter()
const data = ref<Track | null>(null)
const err = ref('')
async function load() { try { data.value = await apiFetch<Track>('/api/v2/track'); err.value = '' } catch (e: any) { err.value = `追蹤處理載入失敗：${e?.data?.detail ?? e?.message ?? '未知錯誤'}` } }
// 第一次載入走 useAsyncData（驗收 A3）：伺服器端抓一次，瀏覽器 hydration 沿用同一份。
// 原本兩邊各 await load() 一次，後端每次重算 generated_at，「資料時間」差幾秒 → Hydration mismatch。之後的重新整理照舊用 load()。
const { data: first, error: firstErr } = await useAsyncData('v2-track', () => apiFetch<Track>('/api/v2/track'))
if (first.value) data.value = first.value
else if (firstErr.value) { const e: any = firstErr.value; err.value = `追蹤處理載入失敗：${e?.data?.detail ?? e?.message ?? '未知錯誤'}` }
const { canWrite } = useAuth()
// 2.118.0（W-U100）：連到被藏的頁（選單管理隱藏）就不顯示連結；「到原本那頁看」沒值時退回系統入口
const { canSee } = useNavVisibility()
const { showToast } = useToast()

const q1 = (k: string) => (typeof route.query[k] === 'string' ? String(route.query[k]) : '')
const cat = computed({ get: () => q1('cat'), set: (v: string) => setQ({ cat: v }) })
const level = computed({ get: () => q1('level'), set: (v: string) => setQ({ level: v }) })
const kw = computed({ get: () => q1('q'), set: (v: string) => setQ({ q: v }) })
const onlyNew = computed({ get: () => q1('new') === '1', set: (v: boolean) => setQ({ new: v ? '1' : '' }) })
const onlyOver = computed({ get: () => q1('over') === '1', set: (v: boolean) => setQ({ over: v ? '1' : '' }) })
const onlyStill = computed({ get: () => q1('still') === '1', set: (v: boolean) => setQ({ still: v ? '1' : '' }) })
const TABS = [{ k: 'list', label: '要追的清單' }, { k: 'frequent', label: '經常出事主機' }, { k: 'stats', label: '處理時效' }]
const tab = computed({ get: () => (TABS.some(t => t.k === q1('tab')) ? q1('tab') : 'list'), set: (v: string) => setQ({ tab: v === 'list' ? '' : v }) })
// 標已處理（2.066.24）：預設不列已處理的；?ack=1 只看已處理的。卡片、結論、要你處理都只算沒標的（＝清單筆數）
const showAck = computed(() => q1('ack') === '1')
const live = computed(() => (data.value?.rows ?? []).filter((r: any) => !r.acked))
const ackN = computed(() => (data.value?.rows ?? []).length - live.value.length)
const highN = computed(() => live.value.filter((r: any) => r.level === '高').length)
const overN = computed(() => live.value.filter((r: any) => r.overdue).length)
const stillN = computed(() => live.value.filter((r: any) => r.recheck_failed).length)
const cats = computed(() => (data.value?.categories ?? []).map(c => {
  const rs = live.value.filter((r: any) => r.cat === c.key)
  return { ...c, n: rs.length, high: rs.filter((r: any) => r.level === '高').length }
}))
const ackFor = ref<any>(null)
const ackForm = reactive({ note: '', days: 7, mode: 'verify' as 'verify' | 'observe' })
const busy = ref(false)
function openAck(r: any) { ticketFor.value = null; ackFor.value = r; ackForm.note = ''; ackForm.days = 7; ackForm.mode = 'verify' }
async function doAck() {
  const r = ackFor.value
  if (!r) return
  busy.value = true
  try {
    await apiFetch('/api/v2/track/ack', { method: 'POST', body: { item: r.id, note: ackForm.note || null, days: ackForm.mode === 'observe' ? ackForm.days : null, mode: ackForm.mode } })
    showToast(ackForm.mode === 'verify' ? `已送系統再檢查：${r.target}（轉綠才結案）` : `觀察中：${r.target}`, 'success'); ackFor.value = null; await load()
  } catch (e: any) { showToast(`標已處理失敗：${e?.data?.detail ?? e?.message ?? '未知錯誤'}`, 'error') } finally { busy.value = false }
}
async function recheck(r: any) {
  busy.value = true
  try {
    const res = await apiFetch<{ result: string }>('/api/v2/track/recheck', { method: 'POST', body: { item: r.id } })
    const msg: Record<string, [string, string]> = { green: [`已轉綠，結案：${r.target}`, 'success'], still: [`還沒轉綠：${r.target}（回到清單）`, 'warn'], gone: [`${r.target} 已不在清單`, 'success'] }
    const [m, t] = msg[res.result] ?? [res.result, 'warn']
    showToast(m, t as any); await load()
  } catch (e: any) { showToast(`再檢查失敗：${errMsg(e)}`, 'error') } finally { busy.value = false }
}
// WR-N5（2.087.0）一鍵開工單：產生草稿給人複製貼到公司工單系統；不送出、不寫入（沒串工單系統）
const ticketFor = ref<any>(null)
const ticket = computed(() => (ticketFor.value
  ? ticketText(ticketDraft(ticketFor.value, { origin: import.meta.client ? window.location.origin : '', no: ticketFor.value.__no ? `T${ticketFor.value.__no}` : '', now: new Date().toLocaleString('sv-SE').slice(0, 16) }))
  : ''))
function openTicket(r: any) { ackFor.value = null; ticketFor.value = r }
// 221／公司機走 http，瀏覽器不給 navigator.clipboard → 退回 execCommand
async function copyTicket() {
  try {
    if (navigator.clipboard && window.isSecureContext) await navigator.clipboard.writeText(ticket.value)
    else {
      const t = document.createElement('textarea'); t.value = ticket.value; t.style.position = 'fixed'; t.style.opacity = '0'
      document.body.appendChild(t); t.select(); const ok = document.execCommand('copy'); t.remove()
      if (!ok) throw new Error('copy')
    }
    showToast('工單草稿已複製，貼到工單系統即可', 'success')
  } catch { showToast('複製失敗，請在草稿框內全選後複製', 'error') }
}
const errMsg = (e: any) => { const d = e?.data?.detail; return typeof d === 'string' ? d : e?.message ?? '未知錯誤' }
async function unAck(r: any) {
  busy.value = true
  try {
    const res = await apiFetch<any>('/api/v2/track/unack', { method: 'POST', body: { item: r.id } })
    showToast(res?.cleared ? `已取消：${r.target}` : `${r.target} 本來就沒有標記`, res?.cleared ? 'success' : 'warn'); await load()
  } catch (e: any) { showToast(`取消失敗：${e?.data?.detail ?? e?.message ?? '未知錯誤'}`, 'error') } finally { busy.value = false }
}
// 今日解除（2.044.3，GPT B2）：首頁「今日解除 N」點進來＝?view=resolved，列出快照之間消失的那幾件（排程快照存了對象與說明）
const view = computed({ get: () => (q1('view') === 'resolved' ? 'resolved' : ''), set: (v: string) => setQ({ view: v }) })
const RES_COLS = [{ k: 'cat_label', label: '類別' }, { k: 'level', label: '等級' }, { k: 'target', label: '對象', link: (r: any) => r.link }, { k: 'ip', label: 'IP', mono: true }, { k: 'detail', label: '說明' }, { k: 'was_in', label: '原本出現在' }]
function setQ(p: Record<string, string>) {
  const next: Record<string, any> = { ...route.query }
  for (const [k, v] of Object.entries(p)) next[k] = v || undefined
  router.replace({ query: next })
}
function pickCat(k: string) { cat.value = cat.value === k ? '' : k }
const LEVELS = computed(() => [...new Set((data.value?.rows ?? []).map((r: any) => String(r.level)))])
const rows = computed(() => {
  const t = kw.value.trim().toLowerCase()
  return (data.value?.rows ?? []).filter((r: any) => (showAck.value ? !!r.acked : !r.acked) && (!cat.value || r.cat === cat.value) && (!level.value || r.level === level.value)
    && (!onlyNew.value || r.is_new) && (!onlyOver.value || r.overdue) && (!onlyStill.value || r.recheck_failed)
    && (!t || [r.target, r.ip, r.systems, r.detail, r.notify, r.cat_label].some(x => String(x ?? '').toLowerCase().includes(t))))
    .map((r: any) => ({ ...r, new_text: r.is_new ? '今日新增' : '', ack_text: r.acked ? `${r.acked.mode_label ?? ''} ${r.acked.by} ${String(r.acked.at).slice(5, 16)}${r.acked.note ? '・' + r.acked.note : ''}（到 ${r.acked.until}）`.trim() : '',
      over_text: r.overdue ? '逾期' : '', still_text: r.recheck_failed ? `處理後仍未轉綠（${String(r.recheck_failed.result_at).slice(5, 16)}）` : '' }))
})
const changeText = computed(() => {
  const c = data.value?.changes
  if (!c) return ''
  // 還沒有可比較的快照時只寫一句「還不能比」，原因（含排程說明）收進註——不然會跟「高風險 N 件」並列成「有 N 件又無資料」
  return c.new == null ? '今天增減：還沒有可比的資料' : `今天新增 ${c.new}、解除 ${c.resolved}`
})
const changeWhy = computed(() => (data.value?.changes?.new == null ? data.value?.changes?.reason || '' : ''))
// 卡片小字：後端說明的括號部分收進滑鼠提示，卡上只留前半句
const shortNote = (s: string | null) => String(s ?? '').split('（')[0]
// 「到原本那一頁看」寫出頁名（選單編號＋名稱；查不到就寫通稱）
const origLink = computed(() => data.value?.categories.find(c => c.key === cat.value)?.link || '')
const origLabel = computed(() => {
  const p = origLink.value.split('?')[0]
  const it = navCatalog()[p]
  return it ? `到 ${newNumbering()[p] ?? ''} ${it.label} 看這一類 ›`.replace('  ', ' ') : '到原本那一頁看 ›'
})
// 要你處理：有高風險的類別，各一件，按鈕＝只看這一類的高風險；算不出來的類別也列，按鈕到原本那一頁
interface Todo { text: string; label: string; to?: string; fn?: () => void }
const todos = computed<Todo[]>(() => {
  const t: Todo[] = []
  if (overN.value) t.push({ text: `逾期 ${overN.value} 件（高風險滿 ${data.value?.follow?.workdays ?? 2} 個工作日未轉綠）${data.value?.follow?.escalate_enabled ? '・已通知主管' : ''}`, label: '只看逾期', fn: () => setQ({ over: '1', still: '', cat: '', level: '', view: '', ack: '' }) })
  if (stillN.value) t.push({ text: `處理後仍未轉綠 ${stillN.value} 件`, label: '只看這幾件', fn: () => setQ({ still: '1', over: '', cat: '', level: '', view: '', ack: '' }) })
  for (const c of cats.value) {
    if (c.status === 'error') t.push({ text: `${c.label}算不出來`, label: '到原本那一頁看', to: c.link })
    else if (c.high) t.push({ text: `${c.label} 高風險 ${c.high} 件`, label: '只看這幾件', fn: () => setQ({ cat: c.key, level: '高', view: '' }) })
  }
  return t
})
const topCat = computed(() => [...cats.value].sort((a, b) => b.high - a.high)[0])
const COLS = [
  { k: 'cat_label', label: '類別' }, { k: 'level', label: '等級' }, { k: 'target', label: '對象', link: (r: any) => r.link },
  { k: 'systems', label: '業務系統' }, { k: 'detail', label: '說明', brief: (r: any) => String(r.detail ?? '').slice(0, 60) },
  { k: 'notify', label: '通知誰', brief: (r: any) => String(r.notify ?? '').slice(0, 30) },
  { k: 'ops', label: '處理' },
]
const EXPORT_COLS = [{ k: 'ip', label: 'IP' }, { k: 'new_text', label: '今日新增' }, { k: 'ack_text', label: '已處理' }, { k: 'first_seen', label: '第一次出現' }, { k: 'deadline', label: '期限' }, { k: 'over_text', label: '逾期' }, { k: 'still_text', label: '再檢查' }]
</script>

<template>
  <V2Page v-model="tab" :tabs="TABS">
    <template #title><h1 class="h1">1.4 追蹤處理</h1></template>
    <template #conclusion>
      <span v-if="data" data-testid="track-conclusion"><b>{{ highN ? `高風險 ${highN} 件` : '沒有高風險的項目' }}</b><template v-if="highN && topCat?.high">，最多在「{{ topCat.label }}」{{ topCat.high }} 件</template>
        <span class="aside">共 {{ live.length }} 件要追<template v-if="overN">・逾期 {{ overN }} 件</template><template v-if="ackN">・已處理 {{ ackN }} 件</template>・{{ changeText }}<InfoNote v-if="changeWhy">{{ changeWhy }}</InfoNote>・資料時間 {{ data.generated_at }}</span>
        <InfoNote>長期要追的事：進行中事件、掃描無回應、保固／維護合約（已過期與 90 天內到期）、單點風險、逾期未重開機、容量預警、硬體異常。每一類跟它原本那一頁同一份計算，卡片上的數字＝這一類在下面清單的筆數，點卡片就只看那一類。<br>「今天新增」＝今天出現、{{ data.changes.prev_day || '前一個有紀錄的日子' }} 沒有的項目；「今天解除」＝{{ data.changes.prev_day || '前一個有紀錄的日子' }} 有、今天沒有的。</InfoNote>
      </span>
    </template>
    <template #actions><NuxtLink to="/v2/settings?st=notify&sub=trackesc" class="orig">⚙ 設定</NuxtLink></template>
    <p v-if="err" class="err">{{ err }}</p>
    <template #tab>
    <V2TrackFrequent v-if="tab === 'frequent'" />
    <V2TrackStats v-else-if="tab === 'stats'" />
    <template v-else-if="data">
      <div class="todo" :class="{ ok: !todos.length }" data-testid="track-todo">
        <b v-if="todos.length">要你處理（{{ todos.length }} 件）</b><b v-else>沒有要你處理的事</b>
        <div v-for="(t, i) in todos" :key="i" class="it">
          <span>{{ t.text }}</span><span class="sp" />
          <NuxtLink v-if="t.to && canSee(t.to)" class="btn" :to="t.to">{{ t.label }}</NuxtLink>
          <button v-else-if="!t.to" type="button" class="btn" @click="t.fn && t.fn()">{{ t.label }}</button>
          <span v-else class="na" data-testid="todo-closed">未開放</span>
        </div>
      </div>
      <div class="cards">
        <button type="button" class="card" :class="{ on: onlyOver, bad: overN }" data-testid="track-over" @click="onlyOver = !onlyOver">
          <span class="cl">逾期</span><b class="cn">{{ data.follow?.tracked === false && !overN ? '—' : overN }}</b><span class="cs">高風險滿 {{ data.follow?.workdays ?? 2 }} 個工作日</span>
        </button>
        <button v-for="c in cats" :key="c.key" type="button" class="card" :class="{ on: cat === c.key, na: c.status !== 'ok' }" @click="pickCat(c.key)">
          <span class="cl">{{ c.label }}</span>
          <b class="cn">{{ c.status === 'ok' || c.n ? c.n : '—' }}</b>
          <span class="cs" :title="c.note || ''"><template v-if="c.high">高 {{ c.high }}</template><template v-if="c.note">{{ c.high ? '・' : '' }}{{ shortNote(c.note) }}</template></span>
        </button>
      </div>
      <!-- 類別與逾期直接點上面的卡片（再點一次取消）；原本下拉與勾選是同一件事的第二個入口，2026-12-05 拿掉 -->
      <div class="bar">
        <select v-model="level" aria-label="等級"><option value="">全部等級</option><option v-for="l in LEVELS" :key="l" :value="l">{{ l }}</option></select>
        <label class="ck"><input v-model="onlyNew" type="checkbox"> 只看今日新增</label>
        <label v-if="stillN || onlyStill" class="ck"><input v-model="onlyStill" type="checkbox"> 只看處理後仍未轉綠</label>
        <input v-model.lazy="kw" type="search" placeholder="搜尋對象、IP、系統、說明" aria-label="搜尋">
        <NuxtLink v-if="cat && canSee(origLink || ENTRY_PATH)" :to="origLink || ENTRY_PATH" class="orig">{{ origLabel }}</NuxtLink>
        <button v-if="data.changes.resolved" type="button" class="lb" @click="view = 'resolved'">今天解除 {{ data.changes.resolved }} 件 ›</button>
        <button v-if="ackN || showAck" type="button" class="lb" data-testid="track-acked" @click="setQ({ ack: showAck ? '' : '1' })">{{ showAck ? '‹ 回到要追的清單' : `已處理 ${ackN} 件 ›` }}</button>
        <span class="shown">顯示 {{ rows.length }}／{{ showAck ? ackN : live.length }} 項</span>
      </div>
      <template v-if="view === 'resolved'">
        <p class="muted">今天解除 {{ data.changes.resolved ?? '—' }} 件，跟 {{ (data.changes.baseline_at || data.changes.prev_day || '—').slice(0, 16) }} 比<InfoNote>比較的兩個時間點：{{ data.changes.baseline_at || '—' }} 與 {{ data.changes.latest_at || '—' }}。</InfoNote><button type="button" class="lb" @click="view = ''">‹ 回到目前清單</button></p>
        <p v-if="data.changes.reason" class="muted">{{ data.changes.reason }}</p>
        <V2Table :rows="data.changes.resolved_items" prefix="R" :max="50" empty="今天沒有解除的項目" :cols="RES_COLS" />
      </template>
      <V2Table v-else :rows="rows" prefix="T" :max="50" empty="沒有符合條件的項目" :cols="COLS" :export-cols="EXPORT_COLS">
        <template #cell-target="{ row }">
          <NuxtLink v-if="row.link && canSee(row.link)" :to="row.link" class="tg">{{ row.target }}</NuxtLink><b v-else>{{ row.target }}</b>
          <span v-if="row.is_new" class="newtag">今天新增</span>
          <span v-if="row.overdue" class="overtag">逾期</span>
          <span v-if="row.recheck_failed" class="overtag">處理後仍未轉綠</span>
          <span v-if="row.ip" class="sub mono">{{ row.ip }}</span>
          <span v-if="row.acked" class="sub">{{ row.ack_text }}</span>
          <span v-if="row.first_seen" class="sub">{{ row.first_seen.slice(5, 16) }} 起<template v-if="row.deadline">・期限 {{ row.deadline.slice(5, 16) }}</template></span>
          <!-- WR-N4（2.084.7）：建議處理＋上次怎麼解決（同一項目上次標已處理時寫的說明），收在註裡，不佔畫面 -->
          <span v-if="row.advice || row.last_fix" class="sub" data-testid="track-advice"><InfoNote label="怎麼處理"><template v-if="row.advice">建議：{{ row.advice }}</template><template v-if="row.last_fix"><br>上次（{{ row.last_fix.at }}，{{ row.last_fix.by }}）：{{ row.last_fix.note }}</template></InfoNote></span>
        </template>
        <template #cell-ops="{ row }">
          <button type="button" class="lb" data-testid="track-ticket-btn" @click="openTicket(row)">開工單</button>
          <template v-if="canWrite">
            <template v-if="row.acked"><button type="button" class="lb" :disabled="busy" data-testid="track-recheck" @click="recheck(row)">現在再檢查</button><button type="button" class="lb" :disabled="busy" @click="unAck(row)">取消</button></template>
            <button v-else type="button" class="lb" :disabled="busy" data-testid="track-ack-btn" @click="openAck(row)">標已處理</button>
          </template>
        </template>
      </V2Table>
      <div v-if="ticketFor" class="ackbox tk" data-testid="track-ticket-box">
        <b>工單草稿：{{ ticketFor.target }}</b>
        <InfoNote>系統沒有串接工單系統：這裡只產生草稿，按「複製」後貼到公司的工單系統。開好單之後回來按「標已處理」，備註寫工單號碼，下次同一件事會出現在「上次怎麼解決」。</InfoNote>
        <span class="sp" />
        <button type="button" class="btn" data-testid="track-ticket-copy" @click="copyTicket">複製</button>
        <button type="button" class="lb" @click="ticketFor = null">關閉</button>
        <textarea :value="ticket" readonly rows="12" aria-label="工單草稿" @focus="($event.target as HTMLTextAreaElement).select()" />
      </div>
      <div v-if="ackFor" class="ackbox" data-testid="track-ack-box">
        <b>標已處理：{{ ackFor.target }}</b>
        <input v-model="ackForm.note" type="text" maxlength="500" placeholder="備註（例：已通知負責人、已開單）" aria-label="備註">
        <label class="ck"><input v-model="ackForm.mode" type="radio" value="verify" data-testid="ack-verify"> 處理完，請系統再檢查</label>
        <label class="ck"><input v-model="ackForm.mode" type="radio" value="observe" data-testid="ack-observe"> 延遲生效，觀察中</label>
        <select v-if="ackForm.mode === 'observe'" v-model.number="ackForm.days" aria-label="觀察幾天"><option :value="3">3 天</option><option :value="7">7 天</option><option :value="14">14 天</option><option :value="30">30 天</option></select>
        <InfoNote>結案要系統判定轉綠：選「請系統再檢查」，下一次整點重算時這一項不見了就結案，還在就回到清單並標「處理後仍未轉綠」；也可以按「現在再檢查」不等整點。要過一段時間才會生效的（例：等重開機、等下次收集），選「觀察中」，期間內轉綠就結案，到期還在就回到清單。</InfoNote>
        <span class="sp" />
        <button type="button" class="btn" :disabled="busy" @click="doAck">確定</button>
        <button type="button" class="lb" @click="ackFor = null">取消</button>
      </div>
    </template>
    </template>
  </V2Page>
</template>

<style scoped>
.ackbox { position: sticky; bottom: 8px; display: flex; flex-wrap: wrap; gap: 8px; align-items: center; padding: 10px 14px; margin-top: 8px; background: var(--card); border: 1px solid var(--brand); border-radius: var(--radius); box-shadow: var(--shadow); font-size: 13.5px; }
.ackbox input[type=text] { flex: 1; min-width: 220px; border: 1px solid var(--border); border-radius: 8px; padding: 6px 10px; font-family: inherit; }
.ackbox select { border: 1px solid var(--border); border-radius: 8px; padding: 4px 8px; font-family: inherit; }
.ackbox .sp { flex: 1; }
.tk textarea { flex-basis: 100%; border: 1px solid var(--border); border-radius: 8px; padding: 8px 10px; font-family: inherit; font-size: 13px; line-height: 1.6; resize: vertical; background: var(--card); color: var(--ink); }
.h1 { margin: 0; font-size: 22px; font-weight: 700; }
.err { color: var(--bad); }
.cards { display: grid; grid-template-columns: repeat(auto-fill, minmax(150px, 1fr)); gap: 10px; }
.card { text-align: left; background: var(--card); border: 1px solid var(--border); border-radius: var(--radius); padding: 10px 14px; display: flex; flex-direction: column; gap: 2px; cursor: pointer; font-family: inherit; color: var(--ink); }
.card:hover { border-color: var(--border-strong); }
.card.on { border-color: var(--brand); background: var(--mint); }
.cl { font-size: 13px; color: var(--ink-soft); }
.cn { font-family: var(--disp); font-size: 24px; }
.cs { font-size: 12px; color: var(--ink-aux); min-height: 16px; }
.card.na .cs { color: var(--warn-text); }
.bar { display: flex; flex-wrap: wrap; gap: 8px 12px; align-items: center; }
.bar select, .bar input[type=search] { border: 1px solid var(--border); border-radius: 8px; padding: 6px 10px; font-family: inherit; background: var(--card); color: var(--ink); }
.bar input[type=search] { min-width: 220px; }
.ck { font-size: 14px; display: flex; gap: 4px; align-items: center; }
.orig { font-size: 13px; color: var(--link); text-decoration: none; }
.shown { margin-left: auto; font-size: 13px; color: var(--ink-aux); }
.lb { background: none; border: 0; color: var(--link); cursor: pointer; font: inherit; font-size: 13px; padding: 0 6px; }
.muted { color: var(--muted); font-size: 13px; margin: 0; }
.mono { font-family: var(--disp); }
.aside { margin-left: 12px; font-size: 13px; color: var(--ink-aux); }
.tg { color: var(--link); font-weight: 600; text-decoration: none; }
.sub { display: block; font-size: 12px; color: var(--muted); }
.overtag { display: inline-block; margin-left: 6px; font-size: 11px; padding: 0 7px; border-radius: 10px; background: var(--bad-soft); color: var(--bad); white-space: nowrap; }
.card.bad .cn { color: var(--bad); }
.newtag { display: inline-block; margin-left: 6px; font-size: 11px; padding: 0 7px; border-radius: 10px; background: var(--warn-soft); color: var(--warn-text); white-space: nowrap; }
.todo { display: flex; flex-direction: column; gap: 4px; padding: 10px 14px; background: var(--card); border: 1px solid var(--border); border-left: 5px solid var(--warn); border-radius: var(--radius); font-size: 13.5px; }
.todo.ok { border-left-color: var(--good); }
.todo .it { display: flex; gap: 10px; align-items: center; padding: 4px 0; border-top: 1px solid var(--line); }
.todo .n { font-weight: 700; white-space: nowrap; }
.todo .sp { flex: 1; }
/* 2.118.0 R1：要你處理的目標頁被藏（未開放）時，按鈕位置改成不可點的小標 */
.todo .na { font-size: 12px; color: var(--muted); border: 1px solid var(--border); border-radius: 8px; padding: 3px 10px; white-space: nowrap; }
.btn { font-family: inherit; font-size: 13px; padding: 3px 12px; border-radius: 8px; border: 1px solid var(--brand); background: var(--brand); color: var(--type-on); cursor: pointer; text-decoration: none; }
</style>
