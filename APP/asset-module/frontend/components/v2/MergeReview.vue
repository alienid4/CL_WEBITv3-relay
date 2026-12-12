<script setup lang="ts">
// 「待人工審核」處理區（H16：由資料匯入／RVTools 頁搬到 9.1 待補資料；要人處理的事放在做事的地方）。
// 從 ImportRv.vue 原樣搬來（⚠D4 不改寫入邏輯）：GET /api/merge-reviews/auto-matchable；批次合併 POST /api/merge-reviews/batch-merge
// （先 confirm 講清楚筆數與只寫哪幾欄，確認句、body 一字不改）。合併後 emit('changed')，筆數即時更新。
const emit = defineEmits<{ changed: [] }>()
const { apiFetch } = useApi()
const { showToast } = useToast()
const { canWrite } = useAuth()
const detail = (e: any, d: string) => { const x = e?.data?.detail; return (typeof x === 'string' ? x : x?.message) ?? d }

const review = ref<any>(null)
const loadErr = ref('')
const loaded = ref(false)
const merging = ref(false)
const reviewMsg = ref('')
const show = ref<'' | 'short' | 'uuid' | 'tidy' | 'own' | 'gone'>('')
async function loadReview() {
  try { review.value = await apiFetch('/api/merge-reviews/auto-matchable'); loadErr.value = '' }
  catch (e: any) { review.value = null; loadErr.value = `待人工審核載入失敗：${detail(e, '未知錯誤')}` }
  finally { loaded.value = true }
}
onMounted(loadReview)
// 裁判 12-09：四種整理風險不同（前兩種只清佇列，後兩種會把匯入紀錄標成已對上）→ 分項勾選、後兩種先看範例
const TIDY_KINDS = [
  { k: 'dup', label: '同一筆重複排隊（留最新一筆）' },
  { k: 'stale', label: '來源後來已自動對上（結案）' },
  { k: 'own', label: '只有 IP 的紀錄，對到的就是自己上次建的那筆（配對）' },
  { k: 'gone', label: '候選資產已不存在（重新比對：對得上就配對，對不上留著）' },
] as const
const tidyPick = ref<Record<string, boolean>>({ dup: true, stale: true, own: true, gone: true })
const tidyN = (k: string) => Number(review.value?.tidy_rule?.[k] ?? 0)
const tidySel = computed(() => TIDY_KINDS.filter(x => tidyPick.value[x.k] && tidyN(x.k)).map(x => x.k))
async function tidy() {
  const t = review.value?.tidy_rule
  const ks = tidySel.value
  if (!t?.matchable || !ks.length) return
  const lines = TIDY_KINDS.filter(x => ks.includes(x.k)).map(x => `・${tidyN(x.k)} 筆：${x.label}`).join('\n')
  if (!confirm(`即將整理：\n${lines}\n\n不動任何資產；配對的會把那筆匯入紀錄標成已對上（查得到、可還原）。確定執行嗎？`)) return
  merging.value = true; reviewMsg.value = ''
  try {
    const r = await apiFetch<any>('/api/merge-reviews/batch-merge', { method: 'POST', body: { rule: t.rule, kinds: ks } })
    reviewMsg.value = `已整理 ${r.closed_dup + r.closed_stale + (r.closed_own ?? 0) + (r.closed_gone ?? 0)} 筆（重複排隊 ${r.closed_dup}、已自動對上 ${r.closed_stale}、對到自己 ${r.closed_own ?? 0}、重新比對對上 ${r.closed_gone ?? 0}），剩餘待審 ${r.remaining_open} 筆`
    showToast(reviewMsg.value, 'success')
    await loadReview(); emit('changed')
  } catch (e: any) { showToast(detail(e, '整理失敗，請稍後再試'), 'error') } finally { merging.value = false }
}
const ownRows = computed(() => (review.value?.tidy_rule?.own_samples ?? []).map((s: any, i: number) => ({ ...s, __no: i + 1 })))
const goneRows = computed(() => (review.value?.tidy_rule?.gone_samples ?? []).map((s: any, i: number) => ({ ...s, __no: i + 1 })))
async function batchMerge(which: 'short' | 'uuid') {
  const base = review.value
  if (!base) return
  const info = which === 'uuid' && base.uuid_rule
    ? { rule: base.uuid_rule.rule, rule_label: base.uuid_rule.rule_label, matchable: base.uuid_rule.matchable,
        note: `這 ${base.uuid_rule.matchable.toLocaleString()} 筆其實是 ${base.uuid_rule.distinct_assets.toLocaleString()} 台機器（重複匯入讓同一台被記了好幾筆），而且只寫入 vm_uuid 這一個欄位。` }
    : { rule: base.rule, rule_label: base.rule_label, matchable: base.matchable, note: '只會寫入 OS／虛實／VM 識別碼。' }
  if (!info.matchable) return
  if (!confirm(`即將把 ${info.matchable} 筆併進既有資產。\n\n配對條件：${info.rule_label}\n${info.note}你填的用途、保管者、機房不會被改動。\n\n確定執行嗎？`)) return
  merging.value = true; reviewMsg.value = ''
  try {
    const r = await apiFetch<any>('/api/merge-reviews/batch-merge', { method: 'POST', body: { rule: info.rule } })
    reviewMsg.value = `已合併 ${r.merged} 筆，剩餘待審 ${r.remaining_open} 筆`
    showToast(reviewMsg.value, 'success')
    await loadReview(); emit('changed')
  } catch (e: any) { showToast(detail(e, '批次合併失敗，請稍後再試'), 'error') } finally { merging.value = false }
}
const tidyRows = computed(() => (review.value?.tidy_rule?.samples ?? []).map((s: any, i: number) => ({ ...s, __no: i + 1 })))
const shortRows = computed(() => (review.value?.samples ?? []).map((s: any, i: number) => ({ ...s, __no: i + 1, target: `${s.target_hostname}（${s.target_serial}）` })))
const uuidRows = computed(() => (review.value?.uuid_rule?.samples ?? []).map((s: any, i: number) => ({ ...s, __no: i + 1, incoming: s.incoming_hostname || s.incoming_ip || '', target: `${s.target_hostname}（${s.target_serial}）` })))
</script>

<template>
  <div data-testid="merge-review">
    <p v-if="loadErr" class="err">{{ loadErr }}</p>
    <p v-else-if="!loaded" class="muted">載入中…</p>
    <template v-else-if="review && review.total_open">
      <h4 class="h4">待人工審核 {{ review.total_open.toLocaleString() }} 筆<InfoNote>匯入時判不準是否同一台的案子，系統不自動合併。有「先整理」時請先按：整理完才會出現可安全批次配對的規則，其他要逐筆判斷。</InfoNote></h4>
      <div v-if="review.tidy_rule && review.tidy_rule.matchable" class="box" data-testid="merge-review-tidy">
        <p>先整理：<b>{{ review.tidy_rule.matchable.toLocaleString() }}</b> 筆不是判不準，是佇列沒整理（同一筆重複排隊 {{ review.tidy_rule.dup.toLocaleString() }}、來源已自動對上 {{ review.tidy_rule.stale.toLocaleString() }}、只有 IP 的紀錄對到自己 {{ (review.tidy_rule.own ?? 0).toLocaleString() }}、候選已不存在 {{ (review.tidy_rule.gone ?? 0).toLocaleString() }}）。
          <InfoNote>同一筆資料每次重匯都會再排一次，來源後來已經自動對上的也沒有關掉，才會越積越多（2.092.0 起重匯不再重複排隊、對上會自動結案）。整理不動任何資產：重複的留最新一筆、已對上的結案、只有 IP 的紀錄對到自己上次建的那筆就配對、候選已不存在的重新比對（對不上留給人看）；配對的會把那筆匯入紀錄標成已對上，每筆記錄誰、何時、原因。</InfoNote></p>
        <button type="button" class="lnk" @click="show = show === 'tidy' ? '' : 'tidy'">{{ show === 'tidy' ? '收合範例' : '先看幾筆已對上的範例' }}</button>
        <V2Table v-if="show === 'tidy'" :rows="tidyRows" :cols="[{ k: 'hostname', label: '主機名', mono: true }, { k: 'ip', label: 'IP', mono: true }, { k: 'asset_serial', label: '已對上的資產', mono: true }, { k: 'result', label: '結果' }, { k: 'reason', label: '當初為什麼判不準' }]" prefix="T" />
        <div class="tk" data-testid="merge-review-tidy-kinds">
          <label v-for="x in TIDY_KINDS" :key="x.k" v-show="tidyN(x.k)"><input v-model="tidyPick[x.k]" type="checkbox"> {{ tidyN(x.k).toLocaleString() }} 筆：{{ x.label }}
            <button v-if="x.k === 'own' || x.k === 'gone'" type="button" class="lnk" @click.prevent="show = show === x.k ? '' : x.k">{{ show === x.k ? '收合' : '看範例' }}</button></label>
        </div>
        <V2Table v-if="show === 'own'" :rows="ownRows" :cols="[{ k: 'ip', label: 'IP', mono: true }, { k: 'asset_serial', label: '會配對到', mono: true }]" prefix="O" />
        <V2Table v-if="show === 'gone'" :rows="goneRows" :cols="[{ k: 'hostname', label: '主機名', mono: true }, { k: 'ip', label: 'IP', mono: true }, { k: 'result', label: '重新比對結果' }]" prefix="G" />
        <button v-if="canWrite" type="button" class="btn" :disabled="merging || !tidySel.length" @click="tidy">{{ merging ? '整理中…' : `整理勾選的 ${tidySel.reduce((n, k) => n + tidyN(k), 0).toLocaleString()} 筆` }}</button>
      </div>
      <template v-if="!review.tidy_rule?.matchable">
      <div v-if="review.matchable" class="box">
        <p>其中 <b>{{ review.matchable.toLocaleString() }}</b> 筆可用「{{ review.rule_label }}」安全配對，剩 {{ review.remaining.toLocaleString() }} 筆仍需逐筆判斷。
          <button type="button" class="lnk" @click="show = show === 'short' ? '' : 'short'">{{ show === 'short' ? '收合範例' : '先看幾筆範例' }}</button>
          <InfoNote>只寫入 OS／虛實／VM 識別碼。你填的用途、保管者、機房、盤點單位一律不動，主機名也維持現有寫法（不會被改成 FQDN）。</InfoNote></p>
        <V2Table v-if="show === 'short'" :rows="shortRows" :cols="[{ k: 'incoming_hostname', label: 'vCenter 給的名稱', mono: true }, { k: 'incoming_ip', label: 'IP', mono: true }, { k: 'target', label: '要併進的資產' }]" prefix="A" />
        <button v-if="canWrite" type="button" class="btn" :disabled="merging" @click="batchMerge('short')">{{ merging ? '合併中…' : `確認合併這 ${review.matchable.toLocaleString()} 筆` }}</button>
      </div>
      <div v-if="review.uuid_rule && review.uuid_rule.matchable" class="box">
        <p>另有 <b>{{ review.uuid_rule.matchable.toLocaleString() }}</b> 筆（＝{{ review.uuid_rule.distinct_assets.toLocaleString() }} 台機器）是「{{ review.uuid_rule.rule_label }}」。
          <button type="button" class="lnk" @click="show = show === 'uuid' ? '' : 'uuid'">{{ show === 'uuid' ? '收合範例' : '先看幾筆範例' }}</button>
          <InfoNote>這條規則只寫入 vm_uuid 一個欄位——補完之後每次 vCenter 同步都能精準對上，不會再一直生新的待審核。資產那邊 uuid 已經有值而且跟 vCenter 不同（衝突）的，一律不碰、留給人看。</InfoNote></p>
        <V2Table v-if="show === 'uuid'" :rows="uuidRows" :cols="[{ k: 'incoming', label: 'vCenter 給的名稱', mono: true }, { k: 'target', label: '要併進的資產' }, { k: 'target_ip', label: '資產目前 IP', mono: true }, { k: 'matched_on', label: '靠什麼對上' }]" prefix="U" />
        <button v-if="canWrite" type="button" class="btn" :disabled="merging" @click="batchMerge('uuid')">{{ merging ? '合併中…' : `確認補上這 ${review.uuid_rule.distinct_assets.toLocaleString()} 台的 VM 識別碼` }}</button>
      </div>
      </template>
      <p v-if="!review.matchable && !review.uuid_rule?.matchable && !review.tidy_rule?.matchable" class="muted">目前沒有可安全批次配對的案子，這些需要逐筆判斷。</p>
      <p v-if="!canWrite" class="muted" data-testid="merge-review-readonly">你的帳號是唯讀，不能批次合併。</p>
      <p v-if="reviewMsg" class="ok">{{ reviewMsg }}</p>
    </template>
    <p v-else class="muted" data-testid="merge-review-none">沒有待人工審核的案子</p>
  </div>
</template>

<style scoped>
.tk { display: flex; flex-direction: column; gap: 4px; margin: 6px 0; font-size: 13px; }
.muted { color: var(--muted); font-size: 13px; }
.err { color: var(--bad); font-size: 13px; }
.ok { color: var(--good); font-size: 13px; }
.h4 { font-size: 14px; margin: 8px 0 6px; display: flex; align-items: center; gap: 6px; }
.box { border: 1px solid var(--border); border-radius: var(--radius); padding: 8px 12px; margin: 6px 0; font-size: 13px; background: var(--sub); }
.btn { padding: 5px 12px; border: 1px solid var(--brand); background: var(--brand); color: var(--card); border-radius: 8px; cursor: pointer; font-family: inherit; font-size: 13px; }
.btn:disabled { opacity: .55; cursor: default; }
.lnk { border: 0; background: none; padding: 0 4px; font: inherit; color: var(--link); cursor: pointer; }
</style>
