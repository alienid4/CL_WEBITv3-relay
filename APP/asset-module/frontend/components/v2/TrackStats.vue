<script setup lang="ts">
// 1.4 追蹤處理 → 處理時效（2026-12-04 戰情室第 3 線）：最近 N 天「轉綠結案」的項目，出現到結案幾小時、期限內比例、復發。
// API：/api/v2/track/stats（track_follow.stats）。每類一列；點數字＝下面明細篩成那一類（同一份 closed／reopened）。
// 成效看復發率（同類問題結案後 30 天內又出現），不跟個人績效掛鉤，所以明細不做「誰處理」排名。
interface Agg { __no?: number; key: string; label: string; closed: number; verified: number; avg_h: number | null; median_h: number | null
  in_time: number; in_time_pct: number | null; escalated: number; reopened: number; recur_pct: number | null }
interface Out { known: boolean; days: number; workdays: number; rows: Agg[]; total: Agg | null; closed: any[]; reopened: any[]; generated_at: string }
const { apiFetch } = useApi()
const data = ref<Out | null>(null)
const err = ref('')
const days = ref(30)
const pick = ref<{ cat: string; kind: 'closed' | 'reopen' | 'late' | 'verified' }>({ cat: '', kind: 'closed' })
const errMsg = (e: any) => { const d = e?.data?.detail; return typeof d === 'string' ? d : e?.message ?? '未知錯誤' }
async function load() { try { data.value = await apiFetch<Out>(`/api/v2/track/stats?days=${days.value}`); err.value = '' } catch (e: any) { err.value = `載入失敗：${errMsg(e)}` } }
watch(days, load)
onMounted(load)
const tot = computed(() => data.value?.total)
const allRows = computed(() => data.value?.rows ?? [])
const hrs = (v: number | null) => (v == null ? '—' : v >= 48 ? `${(v / 24).toFixed(1)} 天` : `${v} 小時`)
const pct = (v: number | null) => (v == null ? '—' : `${v}%`)
const COLS = [
  { k: 'label', label: '類別' },
  { k: 'closed', label: '轉綠結案', mono: true },
  { k: 'verified', label: '處理後再檢查轉綠', mono: true },
  { k: 'median_h', label: '中位時間', mono: true, text: (r: Agg) => hrs(r.median_h) },
  { k: 'avg_h', label: '平均時間', mono: true, text: (r: Agg) => hrs(r.avg_h) },
  { k: 'in_time_pct', label: '期限內結案', mono: true, text: (r: Agg) => (r.closed ? `${pct(r.in_time_pct)}（${r.in_time}）` : '—') },
  { k: 'escalated', label: '曾逾期升級', mono: true },
  { k: 'reopened', label: '復發', mono: true },
  { k: 'recur_pct', label: '復發率', mono: true, text: (r: Agg) => pct(r.recur_pct) },
]
const detail = computed(() => {
  const d = data.value
  if (!d) return []
  const p = pick.value
  const src = p.kind === 'reopen' ? d.reopened : d.closed
  return src.filter((x: any) => (!p.cat || x.cat === p.cat) && (p.kind !== 'late' || !x.in_time) && (p.kind !== 'verified' || x.verified))
})
const DCOLS = computed(() => (pick.value.kind === 'reopen'
  ? [{ k: 'cat_label', label: '類別' }, { k: 'target', label: '對象' }, { k: 'level', label: '等級' }, { k: 'first_seen', label: '上次結案', mono: true }, { k: 'at', label: '又出現', mono: true }]
  : [{ k: 'cat_label', label: '類別' }, { k: 'target', label: '對象' }, { k: 'level', label: '等級' }, { k: 'first_seen', label: '出現', mono: true },
      { k: 'at', label: '轉綠結案', mono: true }, { k: 'hours', label: '花多久', mono: true, text: (r: any) => hrs(r.hours) },
      { k: 'in_time_text', label: '期限內' }, { k: 'via', label: '怎麼結案' }]))
const KIND_LABEL = { closed: '轉綠結案', verified: '處理後再檢查轉綠', late: '超過期限才結案', reopen: '復發' } as const
const pickLabel = computed(() => `${pick.value.cat ? (data.value?.rows.find(r => r.key === pick.value.cat)?.label ?? pick.value.cat) + '・' : ''}${KIND_LABEL[pick.value.kind]}`)
function go(cat: string, kind: 'closed' | 'reopen' | 'late' | 'verified') { pick.value = { cat, kind } }
</script>

<template>
  <div class="wrap" data-testid="track-stats">
    <p v-if="err" class="err">{{ err }}</p>
    <template v-if="data">
      <div class="bar">
        <label>期間 <select v-model.number="days" aria-label="期間"><option :value="7">近 7 天</option><option :value="30">近 30 天</option><option :value="90">近 90 天</option></select></label>
        <span class="aside">資料時間 {{ data.generated_at }}</span>
        <InfoNote>只算系統判定「轉綠」的結案（排程每小時重算追蹤清單，項目不見了才算結案；人不能直接結案）。時間＝第一次出現到轉綠。期限＝第一次出現起 {{ data.workdays }} 個工作日（週末、休市日不算）。復發＝結案後 30 天內同一項又出現；復發率＝復發數 ÷ 結案數。這是看流程有沒有把問題根治，不跟個人績效掛鉤。</InfoNote>
      </div>
      <p v-if="!data.known" class="muted">還沒有處理時效資料（排程每小時寫一次，下一個整點後就有）</p>
      <template v-else-if="tot">
        <div class="cards">
          <button type="button" class="card" :class="{ on: !pick.cat && pick.kind === 'closed' }" @click="go('', 'closed')"><span class="cl">轉綠結案</span><b class="cn">{{ tot.closed }}</b><span class="cs">件</span></button>
          <div class="card static"><span class="cl">中位時間</span><b class="cn">{{ hrs(tot.median_h) }}</b><span class="cs">平均 {{ hrs(tot.avg_h) }}</span></div>
          <button type="button" class="card" :class="{ on: !pick.cat && pick.kind === 'late' }" @click="go('', 'late')"><span class="cl">期限內結案</span><b class="cn">{{ pct(tot.in_time_pct) }}</b><span class="cs">超過期限 {{ tot.closed - tot.in_time }} 件</span></button>
          <button type="button" class="card" :class="{ on: !pick.cat && pick.kind === 'reopen' }" data-testid="stats-reopen" @click="go('', 'reopen')"><span class="cl">復發率</span><b class="cn">{{ pct(tot.recur_pct) }}</b><span class="cs">復發 {{ tot.reopened }} 件</span></button>
        </div>
        <V2Table :rows="allRows" prefix="S" :cols="COLS" empty="這段期間沒有結案" export-name="處理時效">
          <template #cell-closed="{ row }"><button type="button" class="lb mono" @click="go(row.key, 'closed')">{{ row.closed }}</button></template>
          <template #cell-verified="{ row }"><button type="button" class="lb mono" @click="go(row.key, 'verified')">{{ row.verified }}</button></template>
          <template #cell-reopened="{ row }"><button type="button" class="lb mono" @click="go(row.key, 'reopen')">{{ row.reopened }}</button></template>
        </V2Table>
        <p class="dh"><b>明細：{{ pickLabel }}</b>（{{ detail.length }} 件）</p>
        <V2Table :rows="detail" prefix="C" :max="50" :cols="DCOLS" empty="沒有符合的項目" export-name="處理時效_明細" />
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
.aside { margin-left: auto; font-size: 13px; color: var(--ink-aux); }
.cards { display: grid; grid-template-columns: repeat(auto-fill, minmax(150px, 1fr)); gap: 10px; }
.card { text-align: left; background: var(--card); border: 1px solid var(--border); border-radius: var(--radius); padding: 10px 14px; display: flex; flex-direction: column; gap: 2px; cursor: pointer; font-family: inherit; color: var(--ink); }
.card.static { cursor: default; }
.card.on { border-color: var(--brand); background: var(--mint); }
.cl { font-size: 13px; color: var(--ink-soft); }
.cn { font-family: var(--disp); font-size: 24px; }
.cs { font-size: 12px; color: var(--ink-aux); }
.lb { background: none; border: 0; color: var(--link); cursor: pointer; font: inherit; font-size: 13px; padding: 0 6px; }
.mono { font-family: var(--disp); }
.dh { margin: 4px 0 0; font-size: 14px; }
</style>
