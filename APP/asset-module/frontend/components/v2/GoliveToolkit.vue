<script setup lang="ts">
// 系統設定 › 收集身分 › 新機上線按 A › 工具包（第二批）：上傳 → 另一位管理員啟用（腳本／安裝檔親手輸入發布方 SHA256；
// 設定檔看過差異才啟用）→ 目前啟用中的版本與檢查碼。設定檔的秘密欄位一律只顯示「有／空」「變了／沒變」，值不會送到畫面。
// 後端：golive_toolkit（雙人控管、檢查碼、加密存放都在後端擋，畫面只是照實顯示）。
const emit = defineEmits<{ changed: [] }>()
const { apiFetch } = useApi()
const { showToast } = useToast()
const st = ref<any>(null)
const err = ref('')
const kind = ref('menu')
const file = ref<File | null>(null)
const fileInput = ref<HTMLInputElement | null>(null)
const uploading = ref(false)
const act = ref<any>(null)            // 正在啟用的那一份
const shaIn = ref('')
const diff = ref<any>(null)
const fieldsOf = ref<any>(null)       // 正在看欄位的那一份
const fields = ref<any[]>([])
const busy = ref(false)

const detail = (e: any, d = '失敗') => { const x = e?.data?.detail; return typeof x === 'string' ? x : x?.message ?? e?.message ?? d }
async function load() {
  try { st.value = await apiFetch<any>('/api/golive-run/toolkit'); err.value = '' } catch (e: any) { err.value = `讀不到工具包：${detail(e, '未知錯誤')}` }
}
onMounted(load)

const kinds = computed(() => st.value?.kinds ?? [])
const label = (k: string) => kinds.value.find((x: any) => x.kind === k)?.label ?? k
const short = (s: string) => (s ? `${s.slice(0, 12)}…${s.slice(-6)}` : '—')
const size = (b: number) => (b == null ? '—' : b < 1024 ? `${b} B` : b < 1048576 ? `${(b / 1024).toFixed(1)} KB` : `${(b / 1048576).toFixed(1)} MB`)
const t16 = (s: string) => (s ? String(s).slice(0, 16) : '—')

const activeRows = computed(() => kinds.value.map((k: any, i: number) => ({
  __no: i + 1, key: k.kind, kindLabel: k.label, need: k.required ? '必要' : '選用', fn: k.active?.filename ?? '未啟用',
  sha: k.active ? short(k.active.sha256) : '—', shaFull: k.active?.sha256 ?? '', sz: k.active ? size(k.active.size) : '—',
  up: k.active ? `${k.active.uploaded_by}・${t16(k.active.uploaded_at)}` : '—', on: k.active ? `${k.active.activated_by}・${t16(k.active.activated_at)}` : '—',
  pend: k.pending.length, conf: k.conf, activeId: k.active?.id ?? null,
})))
const activeCols = [
  { k: 'kindLabel', label: '種類' }, { k: 'need', label: '必要' }, { k: 'fn', label: '啟用中', tone: (r: any) => (r.activeId ? '' : r.need === '必要' ? 'bad' : 'none') },
  { k: 'sha', label: 'SHA256', mono: true, xtext: (r: any) => r.shaFull }, { k: 'sz', label: '大小', mono: true },
  { k: 'up', label: '上傳' }, { k: 'on', label: '啟用' }, { k: 'pend', label: '待啟用' }, { k: 'act', label: '' },
]
const pendRows = computed(() => kinds.value.flatMap((k: any) => k.pending.map((p: any) => ({ ...p, __no: p.id, kindLabel: k.label,
  shaS: p.sha256_prefix ? `${p.sha256_prefix}…` : '—', sz: size(p.size), when: t16(p.uploaded_at), conf: k.conf, need_sha: k.need_sha,
  info: k.conf ? `${p.field_count} 個欄位（秘密 ${p.secret_count}）` : '' }))))
const pendCols = [
  { k: 'kindLabel', label: '種類' }, { k: 'filename', label: '檔名' }, { k: 'shaS', label: 'SHA256 前 8 碼', mono: true },
  { k: 'sz', label: '大小', mono: true }, { k: 'info', label: '內容' }, { k: 'uploaded_by', label: '上傳的人' }, { k: 'when', label: '上傳時間', mono: true },
  { k: 'act', label: '' },
]
const histRows = computed(() => (st.value?.history ?? []).map((h: any) => ({ ...h, __no: h.id, kindLabel: label(h.kind), shaS: short(h.sha256),
  stt: h.status === 'retired' ? '已換下' : '已作廢', on: h.activated_by ? `${h.activated_by}・${t16(h.activated_at)}` : '—' })))
const histCols = [{ k: 'kindLabel', label: '種類' }, { k: 'filename', label: '檔名' }, { k: 'shaS', label: 'SHA256', mono: true, xtext: (r: any) => r.sha256 },
  { k: 'stt', label: '狀態' }, { k: 'uploaded_by', label: '上傳的人' }, { k: 'on', label: '啟用' }]

function pick(e: Event) { file.value = (e.target as HTMLInputElement).files?.[0] ?? null }
async function upload() {
  if (uploading.value) return
  if (!file.value) { showToast('請先選檔案', 'warn'); return }
  uploading.value = true
  try {
    // 原始位元組串流（不是 multipart）：伺服器一段一段直接加密寫檔，不會先明文落在系統暫存目錄
    const r = await apiFetch<any>('/api/golive-run/toolkit/upload', { method: 'POST', query: { kind: kind.value }, body: file.value,
      headers: { 'X-Filename': encodeURIComponent(file.value.name), 'Content-Type': 'application/octet-stream' } })
    showToast(`已上傳 ${r.filename}，待另一位管理員啟用`, 'success')
    file.value = null; if (fileInput.value) fileInput.value.value = ''
    await load()
  } catch (e: any) { showToast(detail(e, '上傳失敗'), 'error') } finally { uploading.value = false }
}
async function openAct(row: any) {
  act.value = row; shaIn.value = ''; diff.value = null
  if (row.conf) {
    try { diff.value = await apiFetch<any>(`/api/golive-run/toolkit/${row.id}/diff`) } catch (e: any) { showToast(detail(e, '讀不到差異'), 'error'); act.value = null }
  }
}
async function doActivate() {
  if (!act.value || busy.value) return
  busy.value = true
  try {
    const body = act.value.conf ? { confirm: true, base_id: diff.value?.base_id ?? 0 } : { sha256: shaIn.value }
    await apiFetch(`/api/golive-run/toolkit/${act.value.id}/activate`, { method: 'POST', body })
    showToast(`已啟用 ${act.value.filename}，異動已留紀錄`, 'success')
    act.value = null; await load(); emit('changed')
  } catch (e: any) { showToast(detail(e, '啟用失敗'), 'error') } finally { busy.value = false }
}
async function discard(row: any) {
  if (!confirm(`作廢 ${row.filename}？（還沒啟用的這一份會從伺服器移除）`)) return
  try { await apiFetch(`/api/golive-run/toolkit/${row.id}/discard`, { method: 'POST' }); showToast('已作廢', 'success'); if (act.value?.id === row.id) act.value = null; load() } catch (e: any) { showToast(detail(e, '作廢失敗'), 'error') }
}
async function showFields(id: number, name: string) {
  try { fields.value = (await apiFetch<any>(`/api/golive-run/toolkit/${id}/fields`)).items; fieldsOf.value = { id, name } } catch (e: any) { showToast(detail(e, '讀不到欄位'), 'error') }
}
const fieldRows = computed(() => fields.value.map((f: any, i: number) => ({ ...f, __no: i + 1, kindS: f.secret ? '秘密（遮罩）' : f.array ? '清單' : '一般' })))
const fieldCols = [{ k: 'name', label: '欄位' }, { k: 'kindS', label: '類型' }, { k: 'value', label: '值', tone: (r: any) => (r.secret ? 'none' : '') }]
const diffRows = computed(() => (diff.value?.rows ?? []).map((r: any, i: number) => ({ ...r, __no: i + 1, kindS: r.secret ? '秘密' : '一般' })))
const diffCols = [{ k: 'name', label: '欄位' }, { k: 'kindS', label: '類型' }, { k: 'change', label: '變動', tone: (r: any) => (r.change === '沒變' ? '' : 'test') },
  { k: 'before', label: '改前' }, { k: 'after', label: '改後' }]
</script>

<template>
  <section class="tk" data-testid="golive-toolkit">
    <div class="hd"><b>工具包</b>
      <span v-if="st" class="tag" :class="st.ready ? 'on' : 'warn'" data-testid="tk-ready">{{ st.ready ? '已備齊' : `還缺：${st.missing.join('、')}` }}</span>
      <InfoNote>正式執行器要「選單、主程式、正式設定檔、測試設定檔」都已啟用。上傳的人不能自己啟用（雙人控管）：腳本與安裝檔要另一位管理員親手輸入發布方公布的 SHA256；
        設定檔要看過差異才啟用（秘密欄位只標有沒有、變了沒變）。檔案存在伺服器的檔案區，設定檔與 EDR／防毒檔加密存放；每次按 A 前與放檔前都再驗一次檢查碼，不符就不跑。</InfoNote>
    </div>
    <p v-if="err" class="err">{{ err }}</p>
    <template v-else-if="st">
      <V2Table :rows="activeRows" :cols="activeCols" prefix="T" export-name="新機上線工具包" :search="false">
        <template #cell-act="{ row }"><button v-if="row.conf && row.activeId" type="button" class="lnk" @click="showFields(row.activeId, row.fn)">看欄位</button></template>
      </V2Table>

      <div class="up">
        <select v-model="kind" class="inp" data-testid="tk-kind"><option v-for="k in kinds" :key="k.kind" :value="k.kind">{{ k.label }}</option></select>
        <input ref="fileInput" type="file" class="inp" data-testid="tk-file" @change="pick">
        <button type="button" class="btn pri" :disabled="uploading" data-testid="tk-upload" @click="upload">{{ uploading ? '上傳中…' : '上傳（待啟用）' }}</button>
      </div>

      <h4 class="h4">待啟用<span class="muted">（{{ pendRows.length }} 份）</span></h4>
      <V2Table :rows="pendRows" :cols="pendCols" prefix="P" export-name="新機上線工具包_待啟用" empty="沒有待啟用的檔案" :search="false">
        <template #cell-act="{ row }">
          <button type="button" class="lnk" :data-testid="`tk-act-${row.id}`" @click="openAct(row)">啟用…</button>
          <button v-if="row.conf" type="button" class="lnk" @click="showFields(row.id, row.filename)">看欄位</button>
          <button type="button" class="lnk" @click="discard(row)">作廢</button>
        </template>
      </V2Table>

      <div v-if="act" class="card2" data-testid="tk-activate">
        <b>啟用 P{{ act.id }} {{ act.kindLabel }}・{{ act.filename }}</b><span class="muted">上傳：{{ act.uploaded_by }}</span>
        <template v-if="act.conf">
          <span class="muted">跟目前啟用中的比：{{ diff ? `${diff.changed} 項不同` : '讀取中…' }}</span>
          <V2Table v-if="diff" :rows="diffRows" :cols="diffCols" prefix="D" export-name="新機上線設定檔差異" :search="false" />
        </template>
        <template v-else>
          <label class="muted">發布方公布的 SHA256</label>
          <input v-model="shaIn" class="inp mono w" maxlength="80" placeholder="貼上 64 碼" data-testid="tk-sha">
        </template>
        <div class="row">
          <button type="button" class="btn pri" :disabled="busy || (!act.conf && !shaIn.trim()) || (act.conf && !diff)" data-testid="tk-act-ok" @click="doActivate">
            {{ act.conf ? '看過差異，確認啟用' : '核對並啟用' }}</button>
          <button type="button" class="lnk" @click="act = null">取消</button>
        </div>
      </div>

      <div v-if="fieldsOf" class="card2" data-testid="tk-fields">
        <div class="row"><b>欄位：{{ fieldsOf.name }}</b><span class="muted">唯讀・秘密欄位只顯示有／空</span><button type="button" class="lnk" @click="fieldsOf = null">關閉</button></div>
        <V2Table :rows="fieldRows" :cols="fieldCols" prefix="F" export-name="新機上線設定檔欄位" :search="false" />
      </div>

      <details class="more"><summary>換下與作廢的版本（{{ histRows.length }} 份）</summary>
        <V2Table :rows="histRows" :cols="histCols" prefix="R" export-name="新機上線工具包_歷史" empty="沒有" :search="false" />
      </details>
    </template>
    <p v-else class="muted">讀取中…</p>
  </section>
</template>

<style scoped>
.tk { display: flex; flex-direction: column; gap: 10px; border-top: 1px solid var(--line); padding-top: 10px; }
.hd, .row, .up { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; }
.inp { font: inherit; font-size: 13px; padding: 4px 8px; border: 1px solid var(--border-strong); border-radius: 6px; background: var(--card); color: var(--ink); max-width: 360px; }
.inp.w { width: 100%; max-width: 560px; }
.mono { font-family: var(--disp); }
.tag { font-size: 12px; padding: 2px 8px; border-radius: 999px; background: var(--sub); color: var(--ink-soft); }
.tag.on { background: var(--good-soft); color: var(--good); }
.tag.warn { background: var(--warn-soft); color: var(--warn-text); }
.btn { font: inherit; font-size: 13px; padding: 5px 14px; border-radius: 8px; border: 1px solid var(--border-strong); background: var(--card); color: var(--ink); cursor: pointer; }
.btn.pri { background: var(--brand); border-color: var(--brand); color: #fff; }
.btn:disabled { opacity: .6; cursor: not-allowed; }
.lnk { font: inherit; font-size: 13px; color: var(--link, var(--brand-dark)); background: none; border: 0; cursor: pointer; text-decoration: underline; padding: 0 4px; }
.card2 { border: 1px solid var(--border); border-radius: 10px; padding: 10px 12px; display: flex; flex-direction: column; gap: 8px; }
.h4 { margin: 4px 0 0; font-size: 14px; }
.err { color: var(--bad); margin: 0; }
.muted { color: var(--ink-aux); font-size: 13px; margin-left: 6px; }
.more summary { cursor: pointer; font-size: 13px; color: var(--ink-soft); }
</style>
