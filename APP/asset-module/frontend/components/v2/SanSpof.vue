<script setup lang="ts">
// G7 SAN 單點（2.102.0）：1.3 設備風險 › 單點風險 › 「SAN 單點」。三個數字（R14）＋清單：哪台主機的哪幾顆碟，
// 所有活路徑都經過同一台交換器／VIOS／HBA／儲存節點，或只剩一條活路徑。判不出的另列，不算單點也不算沒有。
// 判定在後端 san_impact.spof（跟主機頁 SAN 路徑卡同一份路徑）。
// 資料由 1.3 頁傳進來（同一份也拿來算晶片上的數字，不打兩次）；三張卡各自下鑽到筆數相同的清單（審查第 7 點）
// G9-R13 例外（2.109.0）：管理員可對單點列「刻意設計／暫時容忍」例外；不改判定，只把它移到「已列例外」、高風險單點數不算它。
// 過期回主清單、即將到期／待結案／認不回進「要你處理」。寫入後通知 1.3 重抓（emit reload）。
const { canSee } = useNavVisibility()   // 2.118.0（W-U100）：連到被選單管理藏起來的頁就不顯示
const props = defineProps<{ data: any, err?: string }>()
const emit = defineEmits<{ reload: [] }>()
const route = useRoute()
const { guardedFetch } = useGuardedFetch()
const { showToast } = useToast()
const { isAdmin } = useAuth()
const { apiFetch } = useApi()
const d = computed(() => props.data)
const err = computed(() => props.err ?? '')
const PARTS = ['core', 'high', 'highall', 'unknown', 'stale', 'notok', 'exc']
// 一台都沒有「收齊且沒過舊」：判不出，不是沒有（G9：過舊也算判不出）
const noneDone = computed(() => !!d.value && d.value.kpi.coverage[1] > 0 && d.value.kpi.coverage[0] === 0)
const part = computed(() => (PARTS.includes(String(route.query.part)) ? String(route.query.part)
  : noneDone.value ? (d.value.kpi.incomplete ? 'unknown' : 'stale') : ''))
const partTo = (p: string) => ({ query: { ...route.query, part: p || undefined } })
const host = (r: any) => `/v2/machine/${encodeURIComponent(r.serial || r.hostname)}?tab=hw&sec=san_path`
const pct = (a: number, b: number) => (b ? `${Math.round((a / b) * 100)}%` : '—')
const allRows = computed(() => (d.value?.rows ?? [])
  .slice().sort((a: any, b: any) => (a.severity === '重大' ? 0 : 1) - (b.severity === '重大' ? 0 : 1) || String(a.hostname).localeCompare(String(b.hostname)))
  .map((r: any, i: number) => ({ ...r, __no: i + 1, sys: (r.api_ids ?? []).join('、') || '—', disksTx: `${r.disks.length} 顆：${r.disks.join('、')}`,
    staleTx: (r.stale ?? []).length ? `過舊：${r.stale.slice(0, 3).join('、')}` : '—',
    excTx: r.exc_state ? `${r.exc_state}（${r.exc?.until}）` : '—',
    sim: r.device === '只剩一條活路徑' || r.kind === 'HBA' ? '' : '模擬壞掉' })))
const exHigh = computed(() => (d.value?.excepted ?? []).filter((r: any) => r.severity === '重大').map((r: any) => ({ ...r, sys: (r.api_ids ?? []).join('、') || '—',
  disksTx: `${r.disks.length} 顆：${r.disks.join('、')}`, staleTx: '—', excTx: `${r.exc_state}（${r.exc?.until}）`, sim: '' })))
const rows = computed(() => (part.value === 'highall'
  ? [...allRows.value.filter((r: any) => r.severity === '重大'), ...exHigh.value].map((r: any, i: number) => ({ ...r, __no: i + 1 }))
  : allRows.value.filter((r: any) => part.value !== 'high' || r.severity === '重大')))
const coreRows = computed(() => (d.value?.core ?? []).map((c: any, i: number) => ({ ...c, __no: i + 1, state: c.ok ? '達成' : c.exc_only ? '未達成（只因已列例外）' : '未達成',
  whyTx: (c.why ?? []).join('；'), hostsTx: (c.hosts ?? []).join('、') })))
const coreCols = [{ k: 'api_id', label: '代號', mono: true, link: (r: any) => `/v2/system/${encodeURIComponent(r.api_id)}` },
  { k: 'state', label: '零單點' }, { k: 'whyTx', label: '沒達成的原因' }, { k: 'hostsTx', label: '重大主機' }]
const unkRows = computed(() => (d.value?.unknown ?? []).map((r: any, i: number) => ({ ...r, __no: i + 1, disksTx: (r.disks ?? []).join('、') || '—',
  gapsTx: (r.gaps ?? []).join('；') || '—', next: '看要補什麼' })))
const staleRows = computed(() => (d.value?.stale ?? []).map((r: any, i: number) => ({ ...r, __no: i + 1, disksTx: (r.disks ?? []).join('、') || '—',
  next: '看路徑' })))
// 覆蓋率卡下鑽：未收齊＋過舊（筆數＝分母減分子，審查 6）
const notokRows = computed(() => [...(d.value?.unknown ?? []).map((r: any) => ({ ...r, cat: '未收齊' })),
  ...(d.value?.stale ?? []).map((r: any) => ({ ...r, cat: '資料過舊' }))]
  .map((r: any, i: number) => ({ ...r, __no: i + 1, disksTx: (r.disks ?? []).join('、') || '—', next: '看路徑' })))
const notokCols = [{ k: 'cat', label: '類別' }, { k: 'hostname', label: '主機', link: host }, { k: 'ip', label: 'IP', mono: true },
  { k: 'why', label: '原因' }, { k: 'disksTx', label: '碟' }, { k: 'next', label: '下一步', link: host }]
const staleCols = [{ k: 'hostname', label: '主機', link: host }, { k: 'ip', label: 'IP', mono: true }, { k: 'why', label: '哪一段過舊' },
  { k: 'disksTx', label: '碟' }, { k: 'next', label: '下一步', link: host }]
const emptyTx = computed(() => (d.value && d.value.kpi.coverage[0] < d.value.kpi.coverage[1]
  ? `收齊且沒過舊的 ${d.value.kpi.coverage[0]} 台沒有 SAN 單點；另未收齊 ${d.value.kpi.incomplete ?? 0} 台、資料過舊 ${d.value.kpi.stale_hosts ?? 0} 台，無法判斷`
  : '沒有 SAN 單點'))
const cols = [{ k: 'hostname', label: '主機', link: host }, { k: 'sys', label: '業務系統' }, { k: 'severity', label: '重要度' },
  { k: 'kind', label: '單點在哪一層' }, { k: 'name', label: '設備' }, { k: 'disksTx', label: '受影響的碟' },
  { k: 'sim', label: '影響範圍', link: (r: any) => (r.sim && canSee('/v2/incident') ? `/v2/incident?tab=impact&sub=san&dev=${encodeURIComponent(r.device)}` : '') },
  { k: 'collected_at', label: '路徑收集時間', mono: true }, { k: 'staleTx', label: '資料', tone: (r: any) => (r.staleTx !== '—' ? 'none' : '') },
  { k: 'excTx', label: '例外', tone: (r: any) => (r.exc_state ? 'bad' : '') }, { k: 'act', label: '' }]
const unkCols = [{ k: 'hostname', label: '主機', link: host }, { k: 'ip', label: 'IP', mono: true }, { k: 'why', label: '為什麼判不出' },
  { k: 'gapsTx', label: '缺什麼' }, { k: 'disksTx', label: '碟' }, { k: 'next', label: '下一步', link: host }]

// ---------------------------------------------------------------- 例外（G9-R13）
const excRows = computed(() => [
  ...(d.value?.rows ?? []).filter((r: any) => r.exc_state).map((r: any) => ({ ...r.exc, hostname: r.hostname, serial: r.serial, name: r.name, severity: r.severity, cat: r.exc_state })),
  ...(d.value?.excepted ?? []).map((r: any) => ({ ...r.exc, hostname: r.hostname, serial: r.serial, name: r.name, severity: r.severity, cat: r.exc_state })),
  ...(d.value?.exc_pending ?? []).map((e: any) => ({ ...e, name: e.device_name })),
  ...(d.value?.exc_orphan ?? []).map((e: any) => ({ ...e, name: e.device_name })),
].map((e: any, i: number) => ({ ...e, __no: i + 1, kindTx: e.kind_label ?? e.kind, ext: e.extend_count ? `${e.extend_count} 次` : '—',
  sevTx: e.severity ?? '—', whyTx: e.why ?? e.reason })))
const excCols = [{ k: 'cat', label: '狀態', tone: (r: any) => (['有效', '暫無法確認'].includes(r.cat) ? '' : 'bad') }, { k: 'hostname', label: '主機', link: host },
  { k: 'sevTx', label: '重要度' }, { k: 'name', label: '單點設備' }, { k: 'kindTx', label: '種類' }, { k: 'until', label: '到期／覆核日', mono: true },
  { k: 'ticket', label: '工單' }, { k: 'basis', label: '核准依據' }, { k: 'whyTx', label: '原因' },
  { k: 'ext', label: '展延', tone: (r: any) => (r.ext_warn ? 'bad' : '') }, { k: 'created_by', label: '建立人' }, { k: 'act', label: '' }]
// 例外異動紀錄（管理員）：改前改後全文
const showAudit = ref(false)
const audit = ref<any[]>([])
const auditErr = ref('')
async function toggleAudit() {
  showAudit.value = !showAudit.value
  if (!showAudit.value) return
  try { audit.value = ((await apiFetch<any>('/api/v2/san-exceptions/audit')).items ?? []).map((a: any, i: number) => ({ ...a, __no: i + 1, before: a.before_json || '—', after: a.after_json || '—' })); auditErr.value = '' } catch (e: any) { auditErr.value = `異動紀錄載入失敗：${e?.data?.detail ?? e?.message ?? '未知錯誤'}` }
}
const auditCols = [{ k: 'at', label: '時間', mono: true }, { k: 'actor', label: '誰' }, { k: 'action', label: '動作' }, { k: 'exc_id', label: '例外 #', mono: true },
  { k: 'before', label: '改前' }, { k: 'after', label: '改後' }, { k: 'ip', label: '來源 IP', mono: true }]
const excTodo = computed(() => d.value?.exc_todo ?? 0)
const ymd = (n: number) => { const t = new Date(Date.now() + n * 86400000); return `${t.getFullYear()}-${String(t.getMonth() + 1).padStart(2, '0')}-${String(t.getDate()).padStart(2, '0')}` }
const form = reactive<any>({ open: false, id: 0, machine_key: '', device_key: '', title: '', kind: 'temporary', ticket: '', basis: '', until: ymd(90), reason: '' })
const busy = ref(false)
function startAdd(r: any) {
  Object.assign(form, { open: true, id: 0, machine_key: r.machine_key, device_key: r.device, title: `${r.hostname}：${r.name}`, kind: 'temporary', ticket: '', basis: '', until: ymd(90), reason: '' })
}
function startEdit(e: any) {
  Object.assign(form, { open: true, id: e.id, machine_key: e.machine_key, device_key: e.device_key, title: `${e.hostname}：${e.name ?? e.device_name}`,
    kind: e.kind, ticket: e.ticket ?? '', basis: e.basis ?? '', until: e.until, reason: e.reason ?? '' })
}
async function save() {
  busy.value = true
  const body = { kind: form.kind, ticket: form.ticket || null, basis: form.basis, until: form.until, reason: form.reason,
    ...(form.id ? {} : { machine_key: form.machine_key, device_key: form.device_key }) }
  try {
    await guardedFetch(form.id ? `/api/v2/san-exceptions/${form.id}` : '/api/v2/san-exceptions', { method: form.id ? 'PUT' : 'POST', body })
    showToast(form.id ? '例外已更新' : '已列為例外', 'success')
    form.open = false
    emit('reload')
  } catch (e: any) { showToast(`沒有存成：${e?.data?.detail ?? e?.message ?? '未知錯誤'}`, 'error') } finally { busy.value = false }
}
async function closeExc(e: any) {
  const why = window.prompt(`結案「${e.hostname}：${e.name ?? e.device_name}」的例外？\n結案後這個單點回到主清單、算進高風險單點數。結案原因：`, e.cat === '待結案' ? '單點已修好' : '')
  if (why === null) return
  try {
    await guardedFetch(`/api/v2/san-exceptions/${e.id}/close`, { method: 'POST', body: { reason: why } })
    showToast('已結案', 'success')
    emit('reload')
  } catch (x: any) { showToast(`沒有結案：${x?.data?.detail ?? x?.message ?? '未知錯誤'}`, 'error') }
}
</script>

<template>
  <div class="ss" data-testid="san-spof">
    <p v-if="err" class="err">{{ err }}</p>
    <template v-else-if="d">
      <div class="cards">
        <NuxtLink class="kc" :class="{ on: part === 'core' }" :to="partTo(part === 'core' ? '' : 'core')" data-testid="san-kpi-core"><b>{{ d.kpi.core_zero_spof[0] }} / {{ d.kpi.core_zero_spof[1] }} 套</b>
          <span>核心系統零單點（{{ pct(d.kpi.core_zero_spof[0], d.kpi.core_zero_spof[1]) }}）<template v-if="d.kpi.core_with_exc">・{{ d.kpi.core_with_exc }} 套只因已列例外</template>
            <InfoNote>核心＝有「重大」主機的業務系統（主機可用性 ≥3）；它的重大主機路徑都收齊、沒過舊、且沒有任何 SAN 單點才算達成。列了例外的單點照樣算沒達成。整台主機壞掉（HA 對）不在此算。</InfoNote></span></NuxtLink>
        <NuxtLink class="kc" :class="{ bad: d.kpi.high_risk, on: part === 'high' }" :to="partTo(part === 'high' ? '' : 'high')" data-testid="san-kpi-high"><b>{{ d.kpi.high_risk }} 個</b>
          <span>高風險單點（重大主機）</span></NuxtLink>
        <NuxtLink v-if="d.kpi.high_risk_all > d.kpi.high_risk" class="kc" :class="{ on: part === 'highall' }" :to="partTo(part === 'highall' ? '' : 'highall')" data-testid="san-kpi-highall"><b>{{ d.kpi.high_risk_all }} 個</b><span>高風險單點含例外</span></NuxtLink>
        <NuxtLink class="kc" :class="{ on: part === 'notok' }" :to="partTo(part === 'notok' ? '' : 'notok')" data-testid="san-kpi-cov">
          <b>{{ d.kpi.coverage[0] }} / {{ d.kpi.coverage[1] }} 台</b><span>路徑資料收齊且未過舊（{{ pct(d.kpi.coverage[0], d.kpi.coverage[1]) }}）</span></NuxtLink>
        <NuxtLink class="kc" :class="{ on: part === 'unknown' }" :to="partTo(part === 'unknown' ? '' : 'unknown')" data-testid="san-kpi-incomplete"><b>{{ d.kpi.incomplete ?? 0 }} 台</b><span>未收齊</span></NuxtLink>
        <NuxtLink class="kc" :class="{ on: part === 'stale' }" :to="partTo(part === 'stale' ? '' : 'stale')" data-testid="san-kpi-stale"><b>{{ d.kpi.stale_hosts ?? 0 }} 台</b>
          <span>資料過舊<InfoNote>收齊了，但路徑上有一段收集時間超過門檻（⚙ 系統設定 › 系統 › 設備風險）。單點照列、只標過舊；影響分析改判「資料不足」。</InfoNote></span></NuxtLink>
        <NuxtLink class="kc" :class="{ on: part === 'exc' }" :to="partTo(part === 'exc' ? '' : 'exc')" data-testid="san-kpi-exc"><b>{{ excRows.length }} 筆</b>
          <span>已列例外<InfoNote>管理員對單點列「刻意設計」（下次覆核日最長 365 天）或「暫時容忍」（要工單，最長 180 天；「只剩一條活路徑」不論種類最長 30 天），核准依據必填。例外只蓋當時那幾顆碟，之後新碟走同一個單點會回主清單。例外不改判定，只把單點移到這裡、高風險單點數不算它；過期回主清單。單點修好了要結案。</InfoNote></span></NuxtLink>
      </div>
      <p v-if="noneDone && d.kpi.incomplete === d.kpi.coverage[1]" class="warnline" data-testid="san-none-done">{{ d.kpi.coverage[1] }} 台 AIX 都還沒收齊路徑資料，無法判斷有沒有 SAN 單點</p>
      <p v-else-if="noneDone" class="warnline" data-testid="san-none-done">{{ d.kpi.coverage[1] }} 台 AIX 沒有一台收齊且未過舊（未收齊 {{ d.kpi.incomplete ?? 0 }}、過舊 {{ d.kpi.stale_hosts ?? 0 }}），無法判斷有沒有 SAN 單點</p>
      <p v-if="excTodo" class="warnline" data-testid="san-exc-todo">{{ excTodo }} 件例外要處理（過期、範圍外新碟、即將到期、待結案、主機認不回、展延 2 次以上）<NuxtLink :to="partTo('exc')">查看</NuxtLink></p>
      <p class="muted">{{ d.scope_note }}<template v-if="d.kpi.no_api_hosts">・{{ d.kpi.no_api_hosts }} 台 AIX 沒有業務系統代號</template></p>
      <form v-if="form.open" class="card" data-testid="san-exc-form" @submit.prevent="save">
        <div class="ct">{{ form.id ? '修改／延期例外' : '列為例外' }}：{{ form.title }}</div>
        <div class="bar">
          <label>種類<select v-model="form.kind"><option value="temporary">暫時容忍</option><option value="design">刻意設計</option></select></label>
          <label>{{ form.kind === 'design' ? '下次覆核日' : '到期日' }}<input v-model="form.until" type="date" required></label>
          <label>工單<input v-model="form.ticket" maxlength="100" :required="form.kind === 'temporary'" class="inp"></label>
          <label>核准依據<input v-model="form.basis" maxlength="200" required class="inp" placeholder="簽核／工單／會議文號"></label>
          <label>原因<input v-model="form.reason" maxlength="500" required minlength="4" class="inp wide"></label>
          <button type="submit" class="btn" :disabled="busy">{{ busy ? '儲存中…' : '儲存' }}</button>
          <button type="button" class="btn2" :disabled="busy" @click="form.open = false">取消</button>
        </div>
      </form>
      <V2Table v-if="part === 'core'" :rows="coreRows" :cols="coreCols" prefix="SC" row-key="api_id" unit="套" export-name="SAN 核心系統零單點_只含已盤點AIX" empty="沒有核心系統（沒有重大主機掛業務系統代號）" />
      <V2Table v-else-if="part === 'unknown'" :rows="unkRows" :cols="unkCols" prefix="SU" row-key="machine_key" unit="台" export-name="SAN 單點判不出_只含已盤點AIX" empty="沒有判不出的主機" />
      <V2Table v-else-if="part === 'notok'" :rows="notokRows" :cols="notokCols" prefix="SN" row-key="machine_key" unit="台" export-name="SAN 未收齊或過舊_只含已盤點AIX" empty="全部收齊且未過舊" />
      <V2Table v-else-if="part === 'stale'" :rows="staleRows" :cols="staleCols" prefix="SO" row-key="machine_key" unit="台" export-name="SAN 資料過舊_只含已盤點AIX" empty="沒有資料過舊的主機" />
      <template v-else-if="part === 'exc'">
        <div v-if="isAdmin" class="bar"><button type="button" class="btn2" data-testid="san-exc-audit" @click="toggleAudit">{{ showAudit ? '收起異動紀錄' : '異動紀錄' }}</button></div>
        <p v-if="auditErr" class="err">{{ auditErr }}</p>
        <V2Table v-if="showAudit" :rows="audit" :cols="auditCols" prefix="SXL" row-key="id" unit="筆" export-name="SAN 單點例外異動紀錄" empty="沒有異動紀錄" />
        <V2Table :rows="excRows" :cols="excCols" prefix="SX" row-key="id" unit="筆" export-name="SAN 單點例外_只含已盤點AIX" empty="沒有列例外的單點">
          <template #cell-act="{ row }">
            <template v-if="isAdmin"><button v-if="!['主機認不回', '重複'].includes(row.cat)" type="button" class="btn2" @click="startEdit(row)">改／延期</button> <button type="button" class="btn2" @click="closeExc(row)">結案</button></template>
          </template>
        </V2Table>
      </template>
      <V2Table v-else :rows="rows" :cols="cols" prefix="SS" unit="個" export-name="SAN 單點_只含已盤點AIX" :empty="emptyTx">
        <template #cell-act="{ row }">
          <template v-if="isAdmin">
            <template v-if="row.exc"><button type="button" class="btn2" @click="startEdit({ ...row.exc, name: row.name })">延期</button> <button type="button" class="btn2" @click="closeExc({ ...row.exc, name: row.name, cat: row.exc_state })">結案</button></template>
            <button v-else-if="part !== 'highall' || !row.exc_state" type="button" class="btn2" data-testid="san-exc-add" @click="startAdd(row)">列例外</button>
          </template>
        </template>
      </V2Table>
    </template>
  </div>
</template>

<style scoped>
.ss { display: flex; flex-direction: column; gap: 10px; }
.cards { display: flex; gap: 10px; flex-wrap: wrap; }
.kc { display: flex; flex-direction: column; min-width: 170px; padding: 10px 14px; border: 1px solid var(--border); border-radius: 12px; background: var(--card); color: var(--ink); text-decoration: none; }
.kc b { font-family: var(--disp); font-size: 20px; }
.kc span { font-size: 12.5px; color: var(--ink-aux); }
.kc.on { border-color: var(--brand); background: var(--mint); }
.kc.bad b { color: var(--bad); }
.muted { color: var(--muted); font-size: 13px; margin: 0; }
.err { color: var(--bad); }
.warnline { color: var(--warn-text); font-weight: 600; margin: 0; }
.card { border: 1px solid var(--border); border-radius: var(--radius); background: var(--card); padding: 10px 14px; }
.ct { font-size: 13px; font-weight: 700; color: var(--ink-soft); margin-bottom: 6px; }
.bar { display: flex; gap: 10px; align-items: center; flex-wrap: wrap; font-size: 13px; }
.bar label { display: flex; gap: 4px; align-items: center; }
.inp, select, input[type="date"] { font: inherit; padding: 3px 6px; border: 1px solid var(--border-strong); border-radius: 6px; background: var(--card); color: var(--ink); }
.inp.wide { width: 260px; }
.btn { border: 1px solid var(--brand); background: var(--brand); color: var(--card); border-radius: 8px; padding: 4px 12px; font-size: 13px; font-family: inherit; cursor: pointer; }
.btn2 { border: 1px solid var(--border-strong); background: var(--card); color: var(--ink); border-radius: 8px; padding: 2px 10px; font-size: 13px; font-family: inherit; cursor: pointer; }
</style>
