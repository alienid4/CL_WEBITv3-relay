<script setup lang="ts">
// U76（2026-12-12）系統履歷「營運持續・聯絡」頁籤上半：業務系統的營運持續資訊（核心、RTO／RPO／MTPD、備援、備份、演練）。
// 資料：GET /api/business-systems/{api_id}/bcp（bs_info.system_info）；人改：PUT 同路徑（管理員），一列多欄一個交易，空白＝還原清冊值。
// 來源檔＝資訊資產清冊_軟體類資產合併版本（資料匯入 → 系統類別，同一個檔分級與這些一起匯）。重匯不沖掉人改，跟清冊一樣了自動收掉。
// 匯出：中斷替代方案含內部 IP，只有可編輯角色（管理員）匯得出來（裁判 12-12 第 3 題）。
const props = defineProps<{ apiId: string }>()
const { apiFetch } = useApi()
const { showToast } = useToast()
const errMsg = (e: any) => { const d = e?.data?.detail; return typeof d === 'string' ? d : d?.message ?? e?.message ?? '未知錯誤' }

const info = ref<any>(null)
const err = ref('')
async function load() {
  try { info.value = await apiFetch<any>(`/api/business-systems/${encodeURIComponent(props.apiId)}/bcp`); err.value = '' } catch (e: any) { err.value = `營運持續資訊載入失敗：${errMsg(e)}` }
}
watch(() => props.apiId, load, { immediate: true })

const sys = computed(() => info.value?.system ?? {})
const SHOW = ['orig_name', 'rto', 'rpo', 'mtpd', 'core_status', 'drill_priority']
const DR = ['ap_local_dr', 'ap_remote_dr', 'db_local_dr', 'db_remote_dr']
const restricted = computed<string[]>(() => info.value?.restricted_fields ?? [])
const origRows = computed(() => (info.value?.orig ?? []).map((o: any, i: number) => {
  const r: any = { __no: i + 1, orig_id: o.orig_id, orphaned: o.orphaned, cells: o.cells }
  for (const [k, c] of Object.entries<any>(o.cells)) { r[k] = c.value; r[`${k}__m`] = c.manual }
  r.dr = DR.map(k => o.cells[k]?.value || '—').join(' ')
  r.manual_n = Object.values<any>(o.cells).filter(c => c.manual).length
  return r
}))
const label = (k: string) => (info.value?.orig?.[0]?.cells?.[k]?.label) ?? k
const exportCols = computed(() => Object.keys(info.value?.orig?.[0]?.cells ?? {})
  .filter(k => !SHOW.includes(k) && (info.value?.can_export_restricted || !restricted.value.includes(k)))
  .map(k => ({ k, label: label(k) })))
const coreText = computed(() => sys.value.is_core?.value || '—')
const rtoMin = computed(() => {
  const toMin = (s: string) => { const m = /([\d.]+)\s*(分鐘|分|小時|hr|h|天|日)/i.exec(s || ''); if (!m) return null; const n = parseFloat(m[1]); return /小時|hr|h/i.test(m[2]) ? n * 60 : /天|日/.test(m[2]) ? n * 1440 : n }
  const v = origRows.value.map((r: any) => [toMin(r.rto), r.rto]).filter((x: any) => x[0] != null).sort((a: any, b: any) => a[0] - b[0])
  return v.length ? v[0][1] : '—'
})

// ---- 編輯（同一時間只改一列：系統層級或某個原系統）----
const ed = ref<{ level: 'sys' | 'orig', orig_id: string, cells: any, vals: Record<string, string>, note: string } | null>(null)
const busy = ref(false)
function open(level: 'sys' | 'orig', orig_id: string, cells: any) {
  const vals: Record<string, string> = {}
  for (const [k, c] of Object.entries<any>(cells)) vals[k] = c.value ?? ''
  ed.value = { level, orig_id, cells, vals, note: '' }
}
const changed = computed(() => (ed.value ? Object.keys(ed.value.vals).filter(k => (ed.value!.vals[k] ?? '') !== (ed.value!.cells[k].value ?? '')) : []))
const needNote = computed(() => changed.value.some(k => ed.value?.cells[k]?.note_required))
async function save() {
  if (!ed.value || !changed.value.length) return
  if (needNote.value && !ed.value.note.trim()) { showToast('改核心／RTO／RPO／MTPD 要填變更說明', 'error'); return }
  busy.value = true
  try {
    const fields: Record<string, string> = {}
    for (const k of changed.value) fields[k] = ed.value.vals[k]
    info.value = await apiFetch<any>(`/api/business-systems/${encodeURIComponent(props.apiId)}/bcp`, { method: 'PUT', body: { level: ed.value.level, orig_id: ed.value.orig_id, fields, note: ed.value.note || null } })
    showToast(`已更新 ${changed.value.length} 欄`, 'success')
    ed.value = null
    if (auditOpen.value) loadAudit()
  } catch (e: any) { showToast(`更新失敗：${errMsg(e)}`, 'error', 10000) } finally { busy.value = false }
}

// ---- 異動紀錄（診斷層，預設收起）----
const auditOpen = ref(false)
const auditRows = ref<any[]>([])
async function loadAudit() {
  try { auditRows.value = ((await apiFetch<any>(`/api/business-systems/${encodeURIComponent(props.apiId)}/bcp/audit`)).rows ?? []).map((r: any, i: number) => ({ ...r, __no: i + 1 })) } catch (e: any) { showToast(`異動紀錄載入失敗：${errMsg(e)}`, 'error') }
}
watch(auditOpen, v => { if (v) loadAudit() })
const ACT: Record<string, string> = { set: '人改', revert: '還原清冊值', synced: '清冊已同步', import: '匯入' }
</script>

<template>
  <div data-testid="system-bcp">
    <p v-if="err" class="err">{{ err }}</p>
    <template v-else-if="info">
      <div class="bar"><h3 class="h3">營運持續</h3>
        <span class="muted">核心 <b>{{ coreText }}</b>・最短 RTO <b>{{ rtoMin }}</b>・原系統 {{ origRows.length }} 個</span>
        <InfoNote>來源：資訊資產清冊（軟體類資產合併版本），在「資料匯入 › 系統類別」匯入，分級與這些資訊一起更新。
          標「人改」的格子以人改為準，重匯清冊不會蓋掉；清冊改成一樣的值後自動回到清冊。改欄位時留空＝還原清冊值，要表示「沒有」請填「無」。
          改核心／RTO／RPO／MTPD 要寫變更說明。中斷替代方案含內部位址，只有管理員匯出得到。
          分級定義：S1 第一類（對客戶網路服務及核心系統）、S2 第二類（存放客戶資料）、S3 第三類（其餘）、S4 測試設備相關、S5 個人套裝軟體、S6 IT 管理性系統。</InfoNote>
      </div>
      <dl class="kv" data-testid="bcp-sys">
        <template v-for="(c, k) in sys" :key="k"><dt>{{ c.label }}</dt><dd>{{ c.value || '—' }}<span v-if="c.manual" class="tg" :title="`清冊：${c.import_value || '（空）'}・${c.updated_by || ''} ${String(c.updated_at || '').slice(0, 16)}`">人改</span></dd></template>
      </dl>
      <button v-if="info.can_edit" type="button" class="btn2" data-test="bcp-edit-sys" @click="open('sys', '', sys)">改系統層級</button>

      <div v-if="ed" class="ed" data-testid="bcp-editor">
        <b>{{ ed.level === 'sys' ? '系統層級' : `原系統 ${ed.orig_id}` }}</b>
        <div class="grid">
          <label v-for="(c, k) in ed.cells" :key="k">{{ c.label }}<span v-if="c.note_required" class="req">＊</span>
            <select v-if="c.choices?.length" v-model="ed.vals[k]" :disabled="busy"><option value="">（清冊值：{{ c.import_value || '空' }}）</option><option v-for="o in c.choices" :key="o" :value="o">{{ o }}</option><option v-if="ed.vals[k] && !c.choices.includes(ed.vals[k])" :value="ed.vals[k]">{{ ed.vals[k] }}</option></select>
            <input v-else v-model="ed.vals[k]" :disabled="busy" maxlength="300" :placeholder="`清冊：${c.import_value || '空'}`">
          </label>
        </div>
        <label class="note">變更說明<span v-if="needNote" class="req">＊</span><input v-model="ed.note" :disabled="busy" maxlength="300"></label>
        <div class="bar"><button type="button" class="btn" :disabled="busy || !changed.length" @click="save">{{ busy ? '儲存中…' : `儲存（${changed.length} 欄）` }}</button><button type="button" class="btn2" :disabled="busy" @click="ed = null">取消</button></div>
      </div>

      <V2Table :rows="origRows" prefix="B" unit="個" export-name="營運持續資訊" empty="清冊沒有這個系統的原系統資料" data-testid="bcp-orig"
               :cols="[{ k: 'orig_id', label: '原系統', mono: true }, ...SHOW.map(k => ({ k, label: label(k) })), { k: 'dr', label: '備援 AP本/異 DB本/異', xtext: (r: any) => r.dr }, { k: 'manual_n', label: '人改', text: (r: any) => (r.manual_n ? `${r.manual_n} 欄` : '') }, ...(info.can_edit ? [{ k: 'act', label: '操作', text: () => '' }] : [])]"
               :export-cols="[...exportCols, ...DR.map(k => ({ k, label: label(k) }))]">
        <template #cell-orig_id="{ row }">{{ row.orig_id }}<span v-if="row.orphaned" class="tg bad" title="清冊已沒有這個原系統，人改的值還留著">清冊已無</span></template>
        <template #cell-rto="{ row }">{{ row.rto || '—' }}<span v-if="row.rto__m" class="tg">人改</span></template>
        <template #cell-act="{ row }"><button type="button" class="lb" @click="open('orig', row.orig_id, row.cells)">改</button></template>
      </V2Table>

      <details class="more" @toggle="auditOpen = ($event.target as HTMLDetailsElement).open"><summary>異動紀錄</summary>
        <V2Table :rows="auditRows" prefix="A" export-name="營運持續異動紀錄" empty="沒有異動"
                 :cols="[{ k: 'updated_at', label: '時間', mono: true }, { k: 'updated_by', label: '誰' }, { k: 'orig_id', label: '原系統', mono: true }, { k: 'field', label: '欄位', text: (r: any) => (r.field ? (sys[r.field]?.label ?? label(r.field)) : '') }, { k: 'action', label: '動作', text: (r: any) => ACT[r.action] ?? r.action }, { k: 'before_value', label: '改前' }, { k: 'after_value', label: '改後' }, { k: 'note', label: '說明' }]" />
      </details>
    </template>
  </div>
</template>

<style scoped>
.h3 { margin: 0; font-size: 15px; }
.bar { display: flex; gap: 10px; align-items: center; flex-wrap: wrap; font-size: 13px; margin: 8px 0; }
.kv { display: grid; grid-template-columns: 120px minmax(0, 1fr) 120px minmax(0, 1fr); gap: 6px 16px; margin: 0 0 8px; font-size: 14px; }
@media (max-width: 1200px) { .kv { grid-template-columns: 120px minmax(0, 1fr); } }
.kv dt { color: var(--ink-aux); } .kv dd { margin: 0; overflow-wrap: anywhere; }
.muted { color: var(--muted); font-size: 13px; }
.err { color: var(--bad); }
.tg { display: inline-block; padding: 0 6px; border-radius: 10px; font-size: 11px; background: var(--mint); color: var(--brand-dark); margin-left: 4px; }
.tg.bad { background: var(--bad-soft); color: var(--bad); }
.btn { padding: 5px 12px; border: 1px solid var(--brand); background: var(--brand); color: var(--card); border-radius: 8px; cursor: pointer; font-family: inherit; font-size: 13px; }
.btn:disabled { opacity: .55; cursor: default; }
.btn2 { border: 1px solid var(--border-strong); background: var(--card); color: var(--ink); border-radius: 8px; padding: 4px 12px; font-size: 13px; cursor: pointer; font-family: inherit; }
.lb { border: 0; background: none; color: var(--link); cursor: pointer; font-family: inherit; font-size: 13px; padding: 0; }
.ed { background: var(--card); border: 1px solid var(--border); border-left: 4px solid var(--brand); border-radius: 12px; padding: 10px 12px; margin: 10px 0; font-size: 13px; }
.grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(220px, 1fr)); gap: 8px 12px; margin: 8px 0; }
.grid label, .note { display: flex; flex-direction: column; gap: 3px; color: var(--ink-aux); }
.grid input, .grid select, .note input { font-family: inherit; font-size: 13px; padding: 4px 6px; border: 1px solid var(--border-strong); border-radius: 6px; color: var(--ink); background: var(--card); }
.req { color: var(--bad); }
.more { margin-top: 12px; font-size: 13px; } .more summary { cursor: pointer; color: var(--ink-aux); }
</style>
