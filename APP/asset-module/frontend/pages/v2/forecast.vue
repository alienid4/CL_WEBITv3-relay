<script setup lang="ts">
// 趨勢預警（影子）：磁碟預估幾天滿＋CPU／記憶體持續吃緊。資料：/api/daily-check/forecast（管理員；只記錄、不寄信、不送 Teams）。
// 數字卡＝表格篩選（網址 ?tab=&view= 可分享）；台數一律後端 machine（machine_key）去重。依據（每日最高／盤中高峰與 P95）在「依據」欄點開。
// 開關與門檻在 ⚙ 系統設定 → 通知設定 → 趨勢預警（影子）。
definePageMeta({ layout: 'v2' })
const { apiFetch } = useApi()
const route = useRoute()
const router = useRouter()
const fc = ref<any>(null)
const err = ref('')
try { fc.value = await apiFetch<any>('/api/daily-check/forecast') } catch (e: any) { err.value = `趨勢預警載入失敗：${e?.data?.detail ?? e?.message ?? '未知錯誤'}` }
const disk = computed(() => fc.value?.disk ?? null)
const perf = computed(() => fc.value?.perf ?? null)
const TABS = computed(() => [
  { k: 'disk', label: `磁碟預估滿 ${disk.value?.summary?.total?.machines ?? ''}` },
  { k: 'perf', label: `CPU／記憶體吃緊 ${perf.value?.summary?.total?.machines ?? ''}` },
])
const tab = computed({ get: () => (route.query.tab === 'perf' ? 'perf' : 'disk'),
  set: (v: string) => router.replace({ query: { ...route.query, tab: v, view: undefined } }) })
const view = computed(() => (typeof route.query.view === 'string' ? route.query.view : ''))
const viewTo = (v: string) => ({ query: { ...route.query, view: v || undefined } })
const SET_TO = '/v2/settings?st=notify&sub=forecast'

const diskCards = computed(() => {
  const s = disk.value?.summary ?? {}
  return [
    { k: 'now', label: '3 天內滿（立即）', tone: 'bad', m: s.now?.machines ?? 0, d: s.now?.disks ?? 0 },
    { k: 'red', label: '14 天內滿', tone: 'bad', m: s.red?.machines ?? 0, d: s.red?.disks ?? 0 },
    { k: 'yellow', label: '30 天內滿', tone: 'warn', m: s.yellow?.machines ?? 0, d: s.yellow?.disks ?? 0 },
  ]
})
const diskRows = computed(() => (disk.value?.rows ?? []).filter((r: any) => !view.value || r.level === view.value))
const diskCols = [
  { k: 'level_text', label: '燈號', tone: (r: any) => (r.level === 'yellow' ? 'warn' : 'bad') },
  { k: 'days_to_full', label: '預計幾天後滿', mono: true, text: (r: any) => `${r.days_to_full} 天` },
  { k: 'host', label: '主機', text: (r: any) => r.host || '—' },
  { k: 'ip', label: 'IP', mono: true },
  { k: 'disk', label: '硬碟' },
  { k: 'pct', label: '目前（當天最高）', mono: true, text: (r: any) => `${r.pct}%` },
  { k: 'slope', label: '每天增加', mono: true, text: (r: any) => `+${r.slope}%` },
  { k: 'n_days', label: '用了幾天', mono: true },
  { k: 'basis', label: '依據', brief: (r: any) => r.note },
  { k: 'day', label: '資料日', mono: true },
]

const perfCards = computed(() => {
  const s = perf.value?.summary ?? {}
  return [
    { k: 'long', label: '長期吃緊', tone: 'bad', m: s.long?.machines ?? 0, d: s.long?.rows ?? 0 },
    { k: 'rising', label: '連續上升', tone: 'warn', m: s.rising?.machines ?? 0, d: s.rising?.rows ?? 0 },
    { k: 'cpu', label: 'CPU', tone: '', m: s.cpu?.machines ?? 0, d: s.cpu?.rows ?? 0 },
    { k: 'mem', label: '記憶體', tone: '', m: s.mem?.machines ?? 0, d: s.mem?.rows ?? 0 },
  ]
})
const perfRows = computed(() => (perf.value?.rows ?? []).filter((r: any) => !view.value
  || (view.value === 'cpu' || view.value === 'mem' ? r.metric === view.value : (r.reason_list ?? []).includes(view.value))))
const perfCols = [
  { k: 'reason_text', label: '狀況', tone: (r: any) => ((r.reason_list ?? []).includes('long') ? 'bad' : 'warn') },
  { k: 'metric_text', label: '項目' },
  { k: 'host', label: '主機', text: (r: any) => r.host || '—' },
  { k: 'ip', label: 'IP', mono: true, text: (r: any) => r.ip || '—' },
  { k: 'peak', label: '盤中高峰', mono: true, text: (r: any) => `${r.peak}%` },
  { k: 'p95', label: 'P95', mono: true, text: (r: any) => `${r.p95}%` },
  { k: 'days_over', label: '超過門檻天數', mono: true, text: (r: any) => `${r.days_over}／${r.n_days}` },
  { k: 'basis', label: '依據', brief: (r: any) => r.note },
  { k: 'day', label: '資料日', mono: true },
]

const concl = computed(() => {
  if (!fc.value) return ''
  if (tab.value === 'disk') {
    if (!disk.value.enabled) return '磁碟趨勢預警尚未開啟'
    const s = disk.value.summary
    return disk.value.day ? `資料日 ${disk.value.day}：${s.total.machines} 台、${s.total.disks} 顆硬碟 30 天內可能滿（立即 ${s.now.machines} 台）` : '還沒算過'
  }
  if (!perf.value.enabled) return 'CPU／記憶體吃緊預警尚未開啟'
  const s = perf.value.summary
  return perf.value.day ? `資料日 ${perf.value.day}：${s.total.machines} 台持續吃緊（門檻 ${perf.value.threshold}%）` : '還沒算過'
})
// 要你處理：沒開啟＝去設定打開；開了＝3 天內會滿、長期吃緊各一件，按鈕＝只看那幾台
const todos = computed(() => {
  const t: { text: string; label: string; to: any }[] = []
  if (!fc.value) return t
  if (!disk.value?.enabled) t.push({ text: '磁碟趨勢預警還沒開啟', label: '去設定開啟', to: SET_TO })
  else {
    const ds = disk.value.summary ?? {}
    if (ds.now?.machines) t.push({ text: `${ds.now.machines} 台的硬碟 3 天內會滿`, label: '只看這幾台', to: { query: { ...route.query, tab: 'disk', view: 'now' } } })
    if (ds.red?.machines) t.push({ text: `${ds.red.machines} 台的硬碟 14 天內會滿`, label: '只看這幾台', to: { query: { ...route.query, tab: 'disk', view: 'red' } } })
  }
  if (!perf.value?.enabled) t.push({ text: 'CPU／記憶體吃緊預警還沒開啟', label: '去設定開啟', to: SET_TO })
  else {
    const ps = perf.value.summary ?? {}
    if (ps.long?.machines) t.push({ text: `${ps.long.machines} 台長期吃緊`, label: '只看這幾台', to: { query: { ...route.query, tab: 'perf', view: 'long' } } })
    if (ps.rising?.machines) t.push({ text: `${ps.rising.machines} 台連續上升`, label: '只看這幾台', to: { query: { ...route.query, tab: 'perf', view: 'rising' } } })
  }
  return t
})
// 沒開啟時數字卡不是「0 台」（0 會被看成沒事），比照 1.1 改大字「—」
const cardNum = (on: boolean, m: number) => (on ? `${m} 台` : '—')
</script>

<template>
  <V2Page v-model="tab" :tabs="TABS">
    <template #title><h1 class="h1">1.7 趨勢預警（影子）</h1></template>
    <template #conclusion>
      <span data-testid="fc-concl">{{ concl }}</span>
      <NuxtLink class="setlink" :to="SET_TO">⚙ 設定</NuxtLink>
      <InfoNote>影子模式＝只記錄、不寄信、不送 Teams：先累積 7～14 天看基準，再決定門檻與要不要正式通知。磁碟：近 14 天每日最高值（WhatsUp 每日中繼）用最小平方法推到 100%，至少 7 天才估；單日掉 10 個百分點以上視為擴容／清理，只用之後的點。CPU／記憶體：WhatsUp 上次輪循每 30 分鐘一批，只看平日 08:30～15:00；最近 7 個盤中日有 5 天高峰超過門檻＝長期吃緊，P95 連 4 天上升且超過門檻＝連續上升；記憶體不算 SWAP。台數以同一台（machine_key）去重。</InfoNote>
      <div v-if="fc" class="todo" :class="{ ok: !todos.length }" data-testid="fc-todo">
        <b v-if="todos.length">要你處理（{{ todos.length }} 件）</b><b v-else>沒有要你處理的事</b>
        <div v-for="(t, i) in todos" :key="i" class="it"><span class="sp">{{ t.text }}</span><NuxtLink class="lnk" :to="t.to">{{ t.label }}</NuxtLink></div>
      </div>
    </template>
    <template #tab>
      <p v-if="err" class="err">{{ err }}</p>
      <template v-else-if="fc && tab === 'disk'">
        <div class="cards">
          <NuxtLink v-for="c in diskCards" :key="c.k" class="kc" :class="[disk.enabled ? c.tone : 'off', { on: view === c.k }]" :to="disk.enabled ? viewTo(view === c.k ? '' : c.k) : SET_TO" :data-testid="`fc-k-${c.k}`">
            <b>{{ cardNum(disk.enabled, c.m) }}</b><span>{{ c.label }}<template v-if="disk.enabled">（{{ c.d }} 顆）</template><template v-else>・未開啟</template></span></NuxtLink>
        </div>
        <V2Table :rows="diskRows" :cols="diskCols" prefix="D" row-key="id" unit="顆" export-name="磁碟趨勢預警" :empty="disk.enabled ? '沒有 30 天內會滿的硬碟' : '尚未開啟'" />
        <p class="meta">{{ disk.last_run ? `上次算：${disk.last_run.at}；評估 ${disk.last_run.disks ?? 0} 顆，點不夠 ${disk.last_run.few ?? 0}、沒在上升 ${disk.last_run.flat ?? 0}、30 天以上 ${disk.last_run.far ?? 0}` : '還沒算過' }}</p>
      </template>
      <template v-else-if="fc && tab === 'perf'">
        <div class="cards">
          <NuxtLink v-for="c in perfCards" :key="c.k" class="kc" :class="[perf.enabled ? c.tone : 'off', { on: view === c.k }]" :to="perf.enabled ? viewTo(view === c.k ? '' : c.k) : SET_TO" :data-testid="`fc-k-${c.k}`">
            <b>{{ cardNum(perf.enabled, c.m) }}</b><span>{{ c.label }}<template v-if="perf.enabled">（{{ c.d }} 項）</template><template v-else>・未開啟</template></span></NuxtLink>
        </div>
        <V2Table :rows="perfRows" :cols="perfCols" prefix="P" row-key="id" unit="項" export-name="CPU記憶體吃緊預警" :empty="perf.enabled ? '沒有持續吃緊的主機' : '尚未開啟'" />
        <p class="meta">{{ perf.last_run ? `上次算：${perf.last_run.at}；評估 ${perf.last_run.series ?? 0} 項，盤中日不足 ${perf.last_run.few ?? 0}` : '還沒算過' }}</p>
      </template>
    </template>
  </V2Page>
</template>

<style scoped>
.h1 { margin: 0; font-size: 22px; font-weight: 700; }
.err { color: var(--bad); }
.setlink { margin-left: 10px; font-size: 13px; color: var(--brand-dark); }
.cards { display: grid; grid-template-columns: repeat(auto-fit, minmax(140px, 1fr)); gap: 8px; margin: 0 0 10px; }
.kc { display: block; text-decoration: none; color: var(--ink); background: var(--card); border: 1px solid var(--border); border-radius: 12px; padding: 8px 12px; }
.kc b { display: block; font-family: var(--disp); font-size: 20px; } .kc span { font-size: 12px; color: var(--ink-aux); }
.kc.on { border-color: var(--brand); background: var(--mint); } .kc.bad b { color: var(--bad); } .kc.warn b { color: var(--warn-text); }
.kc.off b { color: var(--muted); }
.todo { background: var(--card); border: 1px solid var(--border); border-left: 4px solid var(--warn); border-radius: 12px; padding: 8px 12px; margin: 10px 0 0; font-size: 14px; }
.todo.ok { border-left-color: var(--good); }
.todo .it { display: flex; gap: 10px; align-items: center; padding: 5px 0; border-top: 1px solid var(--line); }
.todo .sp { flex: 1; } .todo .lnk { color: var(--brand-dark); font-size: 13px; }
.meta { font-size: 12px; color: var(--ink-aux); margin-top: 6px; }
</style>
