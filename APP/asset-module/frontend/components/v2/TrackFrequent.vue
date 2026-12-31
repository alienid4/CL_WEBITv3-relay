<script setup lang="ts">
// 1.4 追蹤處理 → 經常出事主機（2026-12-04 戰情室第 3 線）：近 N 天 WhatsUp 告警降噪後 ≥ 門檻次數的主機，前 10 名＋全部可匯出。
// API：/api/v2/wug-alerts/frequent（alert_frequent.frequent）；點次數＝/frequent/events 下鑽（同一份計算，不同「第幾件」個數＝次數）。
// 篩選（天數、門檻、原因、只看前 10）寫進網址，可分享。
interface Reason { k: string; label: string; n: number; hosts?: number; __no?: number }
interface Host { __no: number; key: string; who: string; ip: string | null; machine_key: string | null; api_id: string | null; system_name: string | null
  owner: string | null; incidents: number; events: number; open: number; minutes: number; reasons: Reason[]; reason_keys: string[]; reason_text: string
  main_reason: string; top_monitor: string; last_at: string; top: boolean; environment: string | null; department: string | null }
interface Out { known: boolean; days: number; min: number; merge_min: number; top_n: number; hosts: Host[]; over: number; events: number; incidents: number; reasons: Reason[]; generated_at: string }
const { apiFetch } = useApi()
const route = useRoute()
const router = useRouter()
const q1 = (k: string) => (typeof route.query[k] === 'string' ? String(route.query[k]) : '')
function setQ(p: Record<string, string>) {
  const next: Record<string, any> = { ...route.query }
  for (const [k, v] of Object.entries(p)) next[k] = v || undefined
  router.replace({ query: next })
}
const days = computed({ get: () => Number(q1('fd') || 7), set: (v: number) => setQ({ fd: v === 7 ? '' : String(v) }) })
const minN = computed({ get: () => Number(q1('fm') || 5), set: (v: number) => setQ({ fm: v === 5 ? '' : String(v) }) })
const reason = computed({ get: () => q1('fr'), set: (v: string) => setQ({ fr: v }) })
const showAll = computed({ get: () => q1('fall') === '1', set: (v: boolean) => setQ({ fall: v ? '1' : '' }) })
const data = ref<Out | null>(null)
const err = ref('')
const errMsg = (e: any) => { const d = e?.data?.detail; return typeof d === 'string' ? d : e?.message ?? '未知錯誤' }
async function load() {
  try { data.value = await apiFetch<Out>(`/api/v2/wug-alerts/frequent?days=${days.value}&min=${minN.value}`); err.value = '' } catch (e: any) { err.value = `載入失敗：${errMsg(e)}` }
}
watch([days, minN], load)
onMounted(load)
const rows = computed(() => (data.value?.hosts ?? []).filter(h => (showAll.value || h.top || !!reason.value) && (!reason.value || h.reason_keys.includes(reason.value))))
const mlink = (h: Host) => (h.machine_key ? `/v2/machine/${encodeURIComponent(h.machine_key)}` : null)
// 下鑽：一台的原始事件
const drill = ref<Host | null>(null)
const drillRows = ref<any[]>([])
const drillN = ref(0)
async function openDrill(h: Host) {
  drill.value = h; drillRows.value = []
  try {
    const r = await apiFetch<{ rows: any[]; incidents: number }>(`/api/v2/wug-alerts/frequent/events?key=${encodeURIComponent(h.key)}&days=${days.value}`)
    drillRows.value = r.rows; drillN.value = r.incidents
  } catch (e: any) { err.value = `明細載入失敗：${errMsg(e)}` }
}
const COLS = [
  { k: 'who', label: '主機', link: mlink },
  { k: 'ip', label: 'IP', mono: true },
  { k: 'system_name', label: '業務系統', text: (h: Host) => [h.api_id, h.system_name].filter(Boolean).join(' ') || '—' },
  { k: 'owner', label: '負責人' },
  { k: 'incidents', label: '次數', mono: true },
  { k: 'main_reason', label: '主要原因' },
  { k: 'reason_text', label: '原因分布' },
  { k: 'minutes', label: '總分鐘', mono: true },
  { k: 'open', label: '未恢復', mono: true },
  { k: 'last_at', label: '最近一次', mono: true, text: (h: Host) => String(h.last_at).slice(5, 16) },
]
const EXPORT_COLS = [{ k: 'events', label: '原始告警筆數' }, { k: 'top_monitor', label: '最常出現的監控項目' }, { k: 'environment', label: '環境' }, { k: 'department', label: '部門' }, { k: 'machine_key', label: '資產代號' }]
const DCOLS = [
  { k: 'incident', label: '第幾件', mono: true },
  { k: 'started_at', label: '開始', mono: true },
  { k: 'ended_at', label: '恢復', mono: true, text: (r: any) => r.ended_at || '未恢復' },
  { k: 'monitor', label: '監控項目' },
  { k: 'reason', label: '原因' },
  { k: 'duration_min', label: '分鐘', mono: true },
  { k: 'tier_label', label: '分級' },
  { k: 'status_text', label: '狀態', brief: (r: any) => String(r.status_text ?? '').slice(0, 40) },
]
</script>

<template>
  <div class="wrap" data-testid="track-frequent">
    <p v-if="err" class="err">{{ err }}</p>
    <template v-if="data">
      <div class="bar">
        <label>期間 <select v-model.number="days" aria-label="期間"><option :value="7">近 7 天</option><option :value="14">近 14 天</option><option :value="30">近 30 天</option></select></label>
        <label>門檻 <select v-model.number="minN" aria-label="門檻"><option v-for="n in [3, 5, 10, 20]" :key="n" :value="n">≥ {{ n }} 次</option></select></label>
        <label class="ck"><input v-model="showAll" type="checkbox"> 看全部 {{ data.over }} 台（不只前 {{ data.top_n }}）</label>
        <span class="aside">資料時間 {{ data.generated_at }}</span>
        <InfoNote>次數＝告警降噪後的件數：同一台的告警跟前一件重疊、或前一件恢復後 {{ data.merge_min }} 分鐘內又開始，算同一件事。不算 WhatsUp 維護中、監控明細讀取失敗（收集問題）、人工回報為假告警的。原因依監控項目名稱分類，一件事含多類就每類各算一次，所以原因分布加總可能大於次數。匯出＝目前篩選的全部列，可當第二批防火牆申請名單。</InfoNote>
      </div>
      <p v-if="!data.known || !data.events" class="muted" data-testid="freq-nodata">沒有資料（{{ data.known ? `近 ${data.days} 天沒有收到 WhatsUp 告警` : '這台還沒有 WhatsUp 告警事件' }}）</p>
      <template v-else>
      <div class="cards">
        <button type="button" class="card" :class="{ on: !reason && showAll }" data-testid="freq-over" @click="reason = ''; showAll = true"><span class="cl">經常出事（≥ {{ data.min }} 次）</span><b class="cn">{{ data.over }}</b><span class="cs">台</span></button>
        <button type="button" class="card" :class="{ on: !reason && !showAll }" @click="reason = ''; showAll = false"><span class="cl">前 {{ data.top_n }} 名</span><b class="cn">{{ Math.min(data.top_n, data.over) }}</b><span class="cs">台</span></button>
        <div class="card static"><span class="cl">降噪</span><b class="cn">{{ data.incidents }}</b><span class="cs">件（原始 {{ data.events }} 筆告警）</span></div>
        <button v-for="r in data.reasons" :key="r.k" type="button" class="card" :class="{ on: reason === r.k }" :data-testid="`freq-r-${r.k}`" @click="reason = reason === r.k ? '' : r.k">
          <span class="cl">{{ r.label }}</span><b class="cn">{{ r.n }}</b><span class="cs">件・{{ r.hosts }} 台</span>
        </button>
      </div>
      <V2Table :rows="rows" prefix="F" :max="50" :cols="COLS" :export-cols="EXPORT_COLS" export-name="經常出事主機" :empty="`近 ${data.days} 天沒有告警 ≥ ${data.min} 次的主機`">
        <template #cell-incidents="{ row }"><button type="button" class="lb mono" data-testid="freq-drill" @click="openDrill(row)">{{ row.incidents }}</button></template>
      </V2Table>
      <div v-if="drill" class="drill" data-testid="freq-drill-box">
        <p class="dh"><b>{{ drill.who }}</b> 近 {{ data.days }} 天 {{ drillN }} 件（原始 {{ drillRows.length }} 筆告警）<span class="sp" /><button type="button" class="lb" @click="drill = null">關閉</button></p>
        <V2Table :rows="drillRows" prefix="E" :max="50" :cols="DCOLS" empty="沒有事件" export-name="經常出事主機_明細" />
      </div>
      </template>
    </template>
  </div>
</template>

<style scoped>
.wrap { display: flex; flex-direction: column; gap: 10px; }
.err { color: var(--bad); }
.muted { color: var(--muted); font-size: 13px; margin: 0; }
.bar { display: flex; flex-wrap: wrap; gap: 8px 14px; align-items: center; font-size: 14px; }
.bar select { border: 1px solid var(--border); border-radius: 8px; padding: 4px 8px; font-family: inherit; background: var(--card); color: var(--ink); }
.ck { display: flex; gap: 4px; align-items: center; }
.aside { margin-left: auto; font-size: 13px; color: var(--ink-aux); }
.cards { display: grid; grid-template-columns: repeat(auto-fill, minmax(140px, 1fr)); gap: 10px; }
.card { text-align: left; background: var(--card); border: 1px solid var(--border); border-radius: var(--radius); padding: 10px 14px; display: flex; flex-direction: column; gap: 2px; cursor: pointer; font-family: inherit; color: var(--ink); }
.card.static { cursor: default; }
.card:hover:not(.static) { border-color: var(--border-strong); }
.card.on { border-color: var(--brand); background: var(--mint); }
.cl { font-size: 13px; color: var(--ink-soft); }
.cn { font-family: var(--disp); font-size: 24px; }
.cs { font-size: 12px; color: var(--ink-aux); }
.lb { background: none; border: 0; color: var(--link); cursor: pointer; font: inherit; font-size: 13px; padding: 0 6px; }
.mono { font-family: var(--disp); }
.drill { border: 1px solid var(--brand); border-radius: var(--radius); padding: 10px 14px; background: var(--card); }
.dh { display: flex; align-items: center; gap: 8px; margin: 0 0 8px; font-size: 14px; }
.sp { flex: 1; }
</style>
