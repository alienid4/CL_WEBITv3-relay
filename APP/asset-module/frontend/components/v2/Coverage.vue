<script setup lang="ts">
// 頁首資料覆蓋率（同步碼 ESJE 第 2 點，2026-11-12）：「只涵蓋已納管主機」類頁面共用。
// 後端單一判定 data_coverage.coverage（/api/v2/coverage）：每台只落一格，格子數字＝點進去的清單（同一份計算）。
// 未知不算成 0 或正常：沒納管、不支援、收集失敗、過期都各自一格，點了看是哪幾台、原因、來源、更新時間。
// W-U102C：算出來的「已收幾台／有沒有收到」用 state 事件交給頁面（空表要分「沒收到」「沒有符合」「真的沒有」），數字不在頁面另算；kind 變了就重讀。
import { covStatus, type CovStatus } from '~/utils/coverageGate'
const props = defineProps<{ kind: string }>()
const emit = defineEmits<{ state: [s: CovStatus] }>()
const { apiFetch } = useApi()
const sum = ref<any>(null)
const err = ref('')
const pick = ref('')
const rows = ref<any[] | null>(null)
const dErr = ref('')
function why(e: any, what: string) {
  const s = e?.statusCode ?? e?.status ?? e?.response?.status
  if (s === 401 || s === 403) return `${what}：權限不足，無法查看`
  return `${what}載入失敗：${e?.data?.detail ?? e?.message ?? '未知錯誤'}`
}
async function load() {
  err.value = ''
  const k = props.kind
  try {
    const r = await apiFetch<any>('/api/v2/coverage', { query: { kind: k } })
    if (k === props.kind) sum.value = r
  } catch (e: any) { if (k === props.kind) { sum.value = null; err.value = why(e, '資料覆蓋率') } }
}
watch([sum, err, () => props.kind], () => emit('state', covStatus(props.kind, sum.value, err.value)), { immediate: true })
watch(() => props.kind, () => { sum.value = null; pick.value = ''; rows.value = null; load() })
defineExpose({ reload: load })
async function drill(st: string) {
  if (pick.value === st) { pick.value = ''; rows.value = null; return }
  pick.value = st
  rows.value = null
  dErr.value = ''
  try { rows.value = (await apiFetch<any>('/api/v2/coverage', { query: { kind: props.kind, state: st } })).rows } catch (e: any) { dErr.value = why(e, '覆蓋率明細') }
}
onMounted(load)
// U134（2026-12-18 使用者定）：應收＝已納管四態；未納管跟不支援、排除並排在範圍外，三格各自可點
const TONE: Record<string, string> = { ok: 'good', stale: 'warn', pending: 'warn', failed: 'bad', unmanaged: 'mute', unsupported: 'mute', excluded: 'mute' }
const OUT_DEFAULT = ['unmanaged', 'unsupported', 'excluded']
const chip = (s: any, k: string) => ({ k, label: s.state_labels[k], n: s.counts[k] ?? 0, tone: TONE[k] })
const outStates = computed<string[]>(() => sum.value?.out_scope_states ?? OUT_DEFAULT)
const chips = computed(() => {
  const s = sum.value
  if (!s) return []
  return (s.in_scope_states as string[]).filter(k => !outStates.value.includes(k)).map(k => chip(s, k))
})
const outChips = computed(() => (sum.value ? outStates.value.map(k => chip(sum.value, k)) : []))
const pickLabel = computed(() => (pick.value === 'scope' ? '應收全部' : pick.value === 'out' ? '範圍外' : sum.value?.state_labels?.[pick.value] ?? ''))
const COLS = [
  { k: 'name', label: '主機', link: (r: any) => ((r.key || r.serial) ? `/v2/machine/${encodeURIComponent(r.key || r.serial)}` : null) },
  { k: 'ip', label: 'IP', mono: true }, { k: 'family', label: '作業系統大類' }, { k: 'state_label', label: '狀態' },
  { k: 'reason', label: '原因' }, { k: 'source', label: '資料來源' }, { k: 'updated_at', label: '最後更新', mono: true },
]
</script>

<template>
  <div class="cov" data-test="coverage">
    <p v-if="err" class="err">{{ err }}</p>
    <p v-else-if="!sum" class="muted">資料覆蓋率載入中…</p>
    <template v-else>
      <div class="line">
        <b class="pct" data-test="cov-recv">已收 <a href="#" data-test="cov-valid" @click.prevent="drill('ok')">{{ sum.valid.toLocaleString() }}</a> 台／應收
          <a href="#" data-test="cov-scope" @click.prevent="drill('scope')">{{ sum.scope_total.toLocaleString() }}</a> 台</b>
        <span class="muted" data-test="cov-pct">{{ sum.pct == null || !sum.scope_total ? '—' : `${sum.pct}%` }}</span>
        <button v-for="c in chips" :key="c.k" type="button" class="chip" :class="[c.tone, { on: pick === c.k }]" :data-test="`cov-${c.k}`" @click="drill(c.k)">
          {{ c.label }} {{ c.n.toLocaleString() }}</button>
        <span class="sep" data-test="cov-out-group">
          <a href="#" data-test="cov-out" @click.prevent="drill('out')">範圍外 {{ Number(sum.out_of_scope ?? 0).toLocaleString() }}</a>
          <button v-for="o in outChips" :key="o.k" type="button" class="chip" :class="[o.tone, { on: pick === o.k }]" :data-test="`cov-${o.k}`" @click="drill(o.k)">
            {{ o.label }} {{ o.n.toLocaleString() }}</button>
        </span>
        <InfoNote>只有已納管、收集成功的主機才有資料；沒收到的主機不代表沒有。{{ sum.label }}：{{ sum.formula }}。資料來源：{{ sum.source }}。過期門檻 {{ sum.stale_days }} 天。每台只算一格。應收＝已納管的主機：有資料（門檻內）／資料過期／收集失敗（連不上、指令全失敗＝多半權限不足、已納管但失聯、匯入失敗或截斷）／已納管尚無資料；百分比＝有資料 ÷ 應收，應收 0 台時顯示「—」。範圍外不計入應收：未納管（本來就收不到）、不支援（平台不在 {{ sum.platforms.join('／') }}，VMware 設備依規定一律不收）、排除。台數一台一列，與 2.1 主機查詢同一份分組；計算時間 {{ sum.generated_at }}。</InfoNote>
      </div>
      <div v-if="pick" class="drill">
        <div class="line"><b>{{ pickLabel }}</b><button type="button" class="chip mute" @click="drill(pick)">收起 ✕</button></div>
        <p v-if="dErr" class="err">{{ dErr }}</p>
        <p v-else-if="!rows" class="muted">載入中…</p>
        <V2Table v-else :rows="rows" prefix="C" :max="50" :cols="COLS" :export-name="`資料覆蓋率_${kind}_${pick}`" empty="這一格沒有主機" />
      </div>
    </template>
  </div>
</template>

<style scoped>
.cov { margin-bottom: 10px; padding: 8px 10px; border: 1px solid var(--border); border-radius: 8px; background: var(--sub); font-size: 13px; }
.line { display: flex; gap: 8px; align-items: center; flex-wrap: wrap; }
.pct { font-family: var(--disp); }
.muted { color: var(--muted); }
.err { color: var(--bad); margin: 0; }
.chip { border: 1px solid var(--border-strong); background: var(--card); color: var(--ink); border-radius: 999px; padding: 2px 10px; font-size: 12px; cursor: pointer; }
.chip.good { border-color: var(--good); background: var(--good-soft); }
.chip.warn { border-color: var(--warn); background: var(--warn-soft); }
.chip.bad { border-color: var(--bad); background: var(--bad-soft); }
.chip.mute { color: var(--ink-soft); }
.chip.on { outline: 2px solid var(--brand); }
.drill { margin-top: 8px; }
.sep { display: inline-flex; gap: 6px; align-items: center; flex-wrap: wrap; padding-left: 8px; border-left: 1px solid var(--line); color: var(--ink-soft); }
</style>
