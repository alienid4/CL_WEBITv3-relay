<script setup lang="ts">
// ⚙ 系統使用概況（U68，2.105.0）：每人每月用了幾天、幾次、多久、最常用哪些功能；管理員專用。
// 口徑在後端 usage_stats.py 檔頭；設計與 Antigravity 檢核：AI/設計草稿_U68_使用分析_2026-12-11.md。
// 網址：?st=usage&um=YYYY-MM&uu=帳號（點一個人＝看他每天；可分享）。排除帳號（測試／排程）只影響統計，改回來就恢復。
import { V2_NAV, V2_PINNED } from '~/composables/useNavV2'
interface Top { page: string; minutes: number }
interface URow { username: string; days: number; sessions: number; minutes: number; logins: number; last_day: string | null; top_pages: Top[] }
interface PRow { page: string; minutes: number; users: number }
interface Month { month: string; since: string | null; months: string[]; excluded: string[]; rule: { bucket_min: number; gap_min: number; retain_days: number; login_retain_days: number }
  totals: { users: number; login_users: number; minutes: number; days: number; sessions: number; logins: number }; users: URow[]; pages: PRow[] }
interface DRow { day: string; minutes: number; sessions: number; first: string | null; last: string | null; logins: number; top_pages: Top[] }
interface UserMonth { username: string; month: string; excluded: boolean; days: DRow[]; totals: { minutes: number; sessions: number; days: number; logins: number } }
const { apiFetch } = useApi()
const { guardedFetch } = useGuardedFetch()
const { showToast } = useToast()
const route = useRoute()
const router = useRouter()
const q = (k: string) => (typeof route.query[k] === 'string' ? String(route.query[k]) : '')
const set = (patch: Record<string, string | undefined>) => router.replace({ query: { ...route.query, ...patch } })
const month = computed(() => (/^\d{4}-\d{2}$/.test(q('um')) ? q('um') : ''))
const who = computed(() => q('uu'))
const data = ref<Month | null>(null)
const detail = ref<UserMonth | null>(null)
const err = ref('')
const loading = ref(false)
const errMsg = (e: any) => { const d = e?.data?.detail; return typeof d === 'string' ? d : d?.message ?? e?.message ?? '未知錯誤' }
const begin = useLatest()
// 換月份／重新整理：月總表＋（有選人時）他的每天；只換人：只抓那個人（不重抓月總表，檢核第 9 點）
async function load(onlyDetail = false) {
  const isLatest = begin()
  loading.value = true
  try {
    const m = onlyDetail && data.value ? data.value : await apiFetch<Month>(`/api/v2/usage${month.value ? `?month=${month.value}` : ''}`)
    const d = who.value ? await apiFetch<UserMonth>(`/api/v2/usage/user?username=${encodeURIComponent(who.value)}&month=${m.month}`) : null
    if (!isLatest()) return
    data.value = m; detail.value = d; err.value = ''
  } catch (e: any) { if (isLatest()) err.value = `使用概況載入失敗：${errMsg(e)}` } finally { if (isLatest()) loading.value = false }
}
watch(month, () => load(), { immediate: true })
watch(who, () => load(true))

// 選單路徑 → 「2.1 主機查詢」；不在 2.x 選單的（舊頁）照路徑顯示
const NAV_LABEL: Record<string, string> = Object.fromEntries([[V2_PINNED.to, `${V2_PINNED.no} ${V2_PINNED.label}`],
  ...V2_NAV.flatMap(g => g.items.map(it => [it.to, `${it.no} ${it.label}`]))])
const pageName = (p: string) => NAV_LABEL[p] ?? p
const hm = (min: number) => (min >= 60 ? `${Math.floor(min / 60)} 時 ${String(min % 60).padStart(2, '0')} 分` : `${min} 分`)
const topText = (t: Top[]) => t.map(x => `${pageName(x.page)}（${hm(x.minutes)}）`).join('、')
const monthLabel = computed(() => data.value?.month ?? '')
const noTime = computed(() => !!data.value && (!data.value.since || data.value.since.slice(0, 7) > data.value.month))
// 上線當月：使用時間從起算日才有（不是整個月），頁首直接講
const partial = computed(() => !!data.value?.since && data.value.since.slice(0, 7) === data.value.month && !data.value.since.endsWith('-01'))

const urows = computed(() => (data.value?.users ?? []).map(u => ({ ...u, time: hm(u.minutes), top: topText(u.top_pages) || '—', avg: u.days ? Math.round(u.minutes / u.days) : 0 })))
const UCOLS = [
  { k: 'username', label: '帳號', min: 130, link: (r: any) => `/v2/settings?st=usage&um=${monthLabel.value}&uu=${encodeURIComponent(r.username)}` },
  { k: 'days', label: '使用天數', mono: true }, { k: 'sessions', label: '使用次數', mono: true },
  { k: 'minutes', label: '使用時間', mono: true, text: (r: any) => r.time }, { k: 'avg', label: '使用日均', mono: true, text: (r: any) => (r.days ? hm(r.avg) : '—'), note: '使用時間 ÷ 使用天數（沒用的天不算）' },
  { k: 'logins', label: '登入次數', mono: true }, { k: 'last_day', label: '最後使用日', mono: true }, { k: 'top', label: '最常用功能' },
]
const prows = computed(() => (data.value?.pages ?? []).map(p => ({ ...p, name: pageName(p.page), time: hm(p.minutes) })))
const PCOLS = [{ k: 'name', label: '功能' }, { k: 'minutes', label: '使用時間', mono: true, text: (r: any) => r.time }, { k: 'users', label: '使用人數', mono: true }]
const drows = computed(() => (detail.value?.days ?? []).map(d => ({ ...d, time: hm(d.minutes), span: d.first ? `${d.first}–${d.last}` : '—', top: topText(d.top_pages) || '—' })))
const DCOLS = [
  { k: 'day', label: '日期', mono: true }, { k: 'minutes', label: '使用時間', mono: true, text: (r: any) => r.time },
  { k: 'sessions', label: '使用次數', mono: true }, { k: 'span', label: '最早–最晚', mono: true },
  { k: 'logins', label: '登入次數', mono: true }, { k: 'top', label: '最常用功能' },
]
const topPage = computed(() => prows.value[0]?.name ?? '—')

// 排除帳號（測試／排程帳號）：只影響統計，原始紀錄照留
const exOpen = ref(false)
const exText = ref('')
const saving = ref(false)
function openEx() { exText.value = (data.value?.excluded ?? []).join('\n'); exOpen.value = true }
async function saveEx() {
  saving.value = true
  try {
    const exclude = exText.value.split(/[\n,，、\s]+/).map(s => s.trim()).filter(Boolean)
    await guardedFetch('/api/v2/usage/settings', { method: 'PUT', body: { exclude } })
    showToast('已更新不列入統計的帳號', 'success')
    exOpen.value = false
    await load()
  } catch (e: any) { showToast(`儲存失敗：${errMsg(e)}`, 'error') } finally { saving.value = false }
}
</script>

<template>
  <div>
    <p v-if="err" class="err">{{ err }}</p>
    <template v-else-if="data">
      <div class="bar">
        <select :value="data.month" aria-label="月份" data-testid="usage-month" @change="set({ um: ($event.target as HTMLSelectElement).value, uu: undefined })">
          <option v-for="m in data.months" :key="m" :value="m">{{ m }}</option>
        </select>
        <b v-if="noTime">{{ data.month }}：登入 {{ data.totals.login_users }} 人、{{ data.totals.logins }} 次</b>
        <b v-else>{{ data.month }}：{{ data.totals.users }} 人使用，共 {{ hm(data.totals.minutes) }}</b>
        <InfoNote>
          使用時間：5 分鐘一格，有送出任何請求的格子加總（畫面自動刷新也算；左上目前使用人數每分鐘的自動查詢不算）。
          使用次數：連續使用算一次，中間停 {{ data.rule.gap_min }} 分鐘以上再回來算下一次；跨午夜沒停算在開始那天。
          登入次數只當參考：登入一次可用 8 小時、有在用會自動延長，所以常比使用次數少。
          功能排行也是算格數：同一格開兩個分頁在不同功能會各算一次，所以功能時間加起來可能大於總時間。
          不記查了哪台主機、輸入什麼、逐分鐘軌跡；只有管理員看得到；使用紀錄保留 {{ data.rule.retain_days }} 天，登入次數（來自操作紀錄）保留 {{ data.rule.login_retain_days }} 天。
          使用時間自 {{ data.since ?? '（尚無資料）' }} 起才有；更早的月份只有登入次數。
        </InfoNote>
        <span v-if="data.excluded.length" class="muted">不列入：{{ data.excluded.join('、') }}</span>
        <button type="button" class="lb" data-testid="usage-exclude" @click="openEx">⚙ 不列入統計的帳號</button>
        <button type="button" class="btn2" :disabled="loading" @click="load()">重新整理</button>
      </div>
      <p v-if="noTime" class="muted">這個月還沒有使用時間資料（只有登入次數）。</p>
      <p v-else-if="partial" class="muted">使用時間自 {{ data.since }} 起算（之前的日子只有登入次數）。</p>
      <div class="cards">
        <div class="card"><span class="k">使用人數</span><b class="n">{{ data.totals.users }}</b></div>
        <div class="card"><span class="k">總使用時間</span><b class="n">{{ hm(data.totals.minutes) }}</b></div>
        <div class="card"><span class="k">使用次數</span><b class="n">{{ data.totals.sessions }}</b></div>
        <div class="card"><span class="k">登入次數</span><b class="n">{{ data.totals.logins }}</b></div>
        <div class="card"><span class="k">最常用功能</span><b class="n sm">{{ topPage }}</b></div>
      </div>

      <div v-if="who" class="detail" data-testid="usage-detail">
        <div class="bar">
          <b class="h3">{{ who }}｜{{ data.month }} 每天</b>
          <span v-if="detail" class="muted">{{ detail.totals.days }} 天、{{ detail.totals.sessions }} 次、{{ hm(detail.totals.minutes) }}、登入 {{ detail.totals.logins }} 次</span>
          <span v-if="detail?.excluded" class="muted">（此帳號目前不列入統計）</span>
          <button type="button" class="lb" @click="set({ uu: undefined })">‹ 回全部人</button>
        </div>
        <V2Table :rows="drows" :cols="DCOLS" prefix="D" row-key="day" :export-name="`使用概況_${who}_${data.month}`" :empty="loading ? '載入中…' : '這個月沒有使用紀錄'" />
      </div>
      <template v-else>
        <h3 class="h3">每人</h3>
        <V2Table :rows="urows" :cols="UCOLS" prefix="U" row-key="username" :export-name="`使用概況_每人_${data.month}`" :empty="loading ? '載入中…' : '這個月沒有人使用'" />
        <h3 class="h3">功能排行</h3>
        <V2Table :rows="prows" :cols="PCOLS" prefix="F" row-key="page" :export-name="`使用概況_功能_${data.month}`" :empty="loading ? '載入中…' : '這個月還沒有功能資料'" />
      </template>
    </template>
    <p v-else class="muted">載入中…</p>

    <div v-if="exOpen" class="mask" @click.self="exOpen = false">
      <div class="dlg" role="dialog" aria-label="不列入統計的帳號">
        <b>不列入統計的帳號</b>
        <InfoNote>一行一個（測試帳號、排程帳號）。只影響這頁怎麼算，原始紀錄照留，刪掉就恢復；每次修改記在操作紀錄。</InfoNote>
        <textarea v-model="exText" rows="6" data-testid="usage-exclude-text" />
        <div class="bar">
          <button type="button" class="btn" :disabled="saving" @click="saveEx">儲存</button>
          <button type="button" class="btn2" @click="exOpen = false">取消</button>
        </div>
      </div>
    </div>
  </div>
</template>

<style scoped>
.bar { display: flex; gap: 8px; align-items: center; flex-wrap: wrap; margin: 6px 0 10px; font-size: 13px; }
.h3 { font-size: 15px; margin: 14px 0 6px; }
.cards { display: flex; gap: 8px; flex-wrap: wrap; margin-bottom: 12px; }
.card { display: flex; flex-direction: column; gap: 2px; border: 1px solid var(--border); border-radius: 8px; padding: 8px 14px; background: var(--card); min-width: 120px; }
.card .k { color: var(--ink-aux); font-size: 12px; }
.card .n { font-family: var(--disp); font-size: 20px; color: var(--brand-dark); }
.card .n.sm { font-size: 14px; }
.detail { border: 1px solid var(--border); border-radius: var(--radius); padding: 8px 12px; background: var(--card); }
.btn { border: 0; background: var(--brand); color: #fff; border-radius: 8px; padding: 5px 14px; font-size: 13px; font-family: inherit; cursor: pointer; }
.btn2 { border: 1px solid var(--border-strong); background: var(--card); color: var(--ink); border-radius: 8px; padding: 4px 12px; font-size: 13px; font-family: inherit; cursor: pointer; }
.btn:disabled, .btn2:disabled { opacity: .5; }
.lb { border: 0; background: none; color: var(--link); cursor: pointer; font-family: inherit; font-size: 12px; }
select { font-family: inherit; font-size: 13px; padding: 3px 6px; border: 1px solid var(--border-strong); border-radius: 6px; }
textarea { width: 100%; font-family: inherit; font-size: 13px; border: 1px solid var(--border-strong); border-radius: 6px; padding: 6px; }
.mask { position: fixed; inset: 0; background: rgba(0, 0, 0, .25); display: flex; align-items: center; justify-content: center; z-index: 50; }
.dlg { background: var(--card); border-radius: var(--radius); padding: 16px; width: min(420px, 92vw); display: flex; flex-direction: column; gap: 8px; }
.muted { color: var(--muted); font-size: 12px; }
.err { color: var(--bad); }
</style>
