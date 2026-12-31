<script setup lang="ts">
// 6.2 設備收集四個頁籤共用的兩個視窗（U139，2026-12-20）：
//  ① 依據：這台為什麼是「在用／待確認／疑似沒在用」——理由白話、各證據的時間與來源、所在網段與最近掃描、同網段活著幾台、人工確認的人／時間／備註與歷史。
//  ② 人工確認：確定在用／確認沒在用（備註必填）／取消確認；送出前寫明台數、前幾台名稱。只有管理員看得到按鈕，寫入與稽核由後端做。
// 狀態與送出邏輯在 composables/useDeviceScope（每個頁籤一份），這裡只畫視窗。
import { checkResult, checkedOf, deviceReport, latestText, markConflictText, markIneffective, markOf, canMarkOut, cannotReason, registeredExtraCols, registeredRows, safeFileName, scopeText, segCover } from '~/utils/deviceScope'
import { deviceErrMsg, type DeviceScope } from '~/composables/useDeviceScope'

const props = defineProps<{ ds: DeviceScope }>()
const { apiFetch } = useApi()
const errMsg = deviceErrMsg
const { exportTable, busy: exporting } = useTableExport()
const { showToast } = useToast()
const { isViewer } = useAuth()

const row = computed(() => props.ds.basisRow)
const b = computed(() => row.value?.basis ?? {})
const evRows = computed(() => ((b.value.evidence ?? []) as any[]).map((e: any, i: number) => ({ ...e, __no: i + 1 })))
const segRows = computed(() => ((b.value.segments ?? []) as any[]).map((s: any, i: number) => ({ ...s, __no: i + 1, cover_text: segCover(s), net_text: s.net ?? '—', alive_text: s.covered ? s.alive_others : '—' })))
// 查證清單（後端 basis.checked）：每個來源一列；沒有 checked（舊後端）就退回原本的證據表
const checked = computed(() => checkedOf(row.value))
const chkRows = computed(() => (checked.value ?? []).map((c, i) => { const x = checkResult(c); return { ...c, __no: i + 1, kind: x.kind, res_text: x.text, at_text: x.at || '—', latest_text: latestText(c) } }))
const regRows = computed(() => registeredRows(row.value).map((x, i) => ({ ...x, __no: i + 1 })))
const regExtra = computed(() => registeredExtraCols(registeredRows(row.value)))
const hasReg = computed(() => !!b.value.registered_as)
const mk = computed(() => markOf(row.value))
const STATE_TEXT: Record<string, string> = { in_use: '確定在用', not_in_use: '確認沒在用' }
// 同一台對到的其餘確認（後端 basis.mark.others；舊後端沒有就不列）
const others = computed<any[]>(() => (Array.isArray((mk.value as any)?.others) ? (mk.value as any).others : []))
// 確認不生效（後端 A5）：標記之後又看到它活著，或同一台有互相矛盾的確認；範圍照系統判定，要請人重新確認或取消
const ineffective = computed(() => markIneffective(row.value))
const conflictText = computed(() => markConflictText(row.value))
const contradict = computed(() => mk.value?.conflict === 'contradict')
const canOut = computed(() => canMarkOut(row.value))
const whyNot = computed(() => cannotReason(row.value))
const oneText = (o: any) => `${o.state_label || STATE_TEXT[o.state] || o.state}・${o.by || '—'}・${o.at}${o.note ? `・備註：${o.note}` : ''}`

// ---- 人工確認歷史（開視窗時才抓） ----
const hist = ref<any[]>([])
const histErr = ref('')
const begin = useLatest()
watch(row, async (r) => {
  const isLatest = begin()
  hist.value = []; histErr.value = ''
  if (!r?.scope_key) return
  try {
    // 歷史只傳這一列的 scope_key：後端會把舊鍵（改名、改位址前）的紀錄一起串進來，不重複、不漏
    const x = await apiFetch<any>(`/api/device-scope/marks/history?kind=${encodeURIComponent(props.ds.kind)}&key=${encodeURIComponent(r.scope_key)}`)
    const items = (x.items ?? []) as any[]
    if (isLatest()) hist.value = items.map((h: any, i: number) => ({ ...h, __no: i + 1, act_text: h.action === 'clear' ? '取消確認' : h.action === 'rematch' ? '重新對上' : (STATE_TEXT[h.state] ?? h.state), before_text: h.action === 'rematch' ? '—' : (STATE_TEXT[h.before_state] ?? '（自動判定）') }))
  } catch (e: any) { if (isLatest()) histErr.value = `歷史載入失敗：${errMsg(e)}` }
})

const nowText = () => { const d = new Date(); const p = (n: number) => String(n).padStart(2, '0'); return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}:${p(d.getSeconds())}` }
/** 匯出這台的查證結果：一個檔（設備、登記資料、每個來源一列、網段、人工確認與歷史、匯出時間），拿去請登記的人更正 */
async function exportOne() {
  const r = row.value
  if (!r) return
  const name = props.ds.nameOf(r)
  try {
    const rep = deviceReport(r, name, r.retired ? '已退役（備查）' : scopeText(r), nowText(), hist.value)
    await exportTable(`${safeFileName(name)}_查證結果_${nowText().slice(0, 10)}`, rep.headers, rep.rows)
  } catch (e: any) { showToast(`匯出失敗：${errMsg(e)}`, 'error') }
}

const ASK_TITLE: Record<string, string> = { in_use: '確定在用', not_in_use: '確認沒在用', clear: '取消人工確認（回到系統自動判定）' }
const names = computed(() => props.ds.ask.rows.slice(0, 5).map((r: any) => props.ds.nameOf(r)).join('、') + (props.ds.ask.rows.length > 5 ? `…等 ${props.ds.ask.rows.length} 台` : ''))
</script>

<template>
  <div>
    <template v-if="row">
      <div class="mask" @click="ds.closeBasis()" />
      <div class="modal wide" role="dialog" aria-label="判定依據" data-test="basis">
        <h3 class="h3">{{ ds.nameOf(row) }}<span class="muted">（{{ row.ip }}）</span></h3>
        <div class="kv" data-test="basis-kv">
          <span class="k">範圍</span><span>{{ row.retired ? '已退役（備查）' : (scopeText(row) || '在用') }}<span v-if="ineffective" class="tag warn" data-test="basis-ineffective">確認不生效</span></span>
          <span class="k">判定依據</span><span data-test="basis-reason">{{ b.reason_text || '—' }}</span>
          <span class="k">存在等級</span><span>{{ b.level_label || '—' }}</span>
          <span class="k">資產庫登記</span><span>{{ b.registered ? '有' : '沒有' }}</span>
          <span class="k">上次收集成功</span><span class="mono">{{ b.collected_at || '—' }}</span>
          <span class="k">最近主機回應</span><span class="mono">{{ b.alive_at || '—' }}</span>
        </div>
        <div class="bar"><b>檢查了什麼</b>
          <InfoNote>每個來源一列。看到＝這台在那個來源裡；沒看到＝那個來源查過、但裡面沒有這台；沒查過＝那個來源還沒有可以比對的資料（不是「沒有」，要先補資料來源）。最近一次查：DY、vCenter、掃描、納管收集是那個來源最近一次更新；6.2 收集與測連線是這台自己最近一次。
            疑似沒在用的門檻：只有 CIA 登記、所在網段近期有掃描涵蓋、同一次掃描同網段至少有一台別台活著，唯獨這台沒有；網段沒掃過、掃描已過期或整段沒人活著，系統無法判斷，一律留在待確認。</InfoNote></div>
        <V2Table v-if="checked" :rows="chkRows" prefix="E" row-key="__no" unit="個來源" :search="false" :export-name="`${ds.nameOf(row)}_查證結果`" empty="沒有來源"
                 :cols="[{ k: 'label', label: '來源' }, { k: 'res_text', label: '結果' }, { k: 'at_text', label: '看到的時間', mono: true }, { k: 'latest_text', label: '最近一次查', mono: true }]">
          <template #cell-res_text="{ row: c }"><span :class="c.kind === 'never' ? 'never' : ''" :data-test="`chk-${c.source}`" :data-kind="c.kind">{{ c.res_text }}</span></template>
        </V2Table>
        <V2Table v-else :rows="evRows" prefix="E" row-key="__no" unit="筆" :search="false" :export-name="`${ds.nameOf(row)}_證據`" empty="沒有任何來源看過這台"
                 :cols="[{ k: 'label', label: '來源' }, { k: 'at', label: '時間', mono: true }]" />
        <template v-if="hasReg">
          <div class="bar"><b>登記資料</b>
            <InfoNote>資產庫裡對得上這台的登記列（資產序號、登記主機名、登記位址）；保管人等欄位有值才列。拿去跟登記的人核對：這台到底有沒有、登記對不對。</InfoNote></div>
          <V2Table :rows="regRows" prefix="R" row-key="__no" unit="筆" :search="false" :export-name="`${ds.nameOf(row)}_登記資料`" empty="資產庫沒有這台的登記"
                   :cols="[{ k: 'asset_serial', label: '資產序號', mono: true }, { k: 'hostname', label: '登記主機名' }, { k: 'ip', label: '登記位址', mono: true }, ...regExtra.map(([k, lab]) => ({ k, label: lab }))]" />
        </template>
        <template v-if="segRows.length">
          <div class="bar"><b>所在網段</b></div>
          <V2Table :rows="segRows" prefix="N" row-key="__no" unit="個" :search="false" :export-name="`${ds.nameOf(row)}_網段`" empty="沒有位址"
                   :cols="[{ k: 'ip', label: '位址', mono: true }, { k: 'net_text', label: '網段', mono: true }, { k: 'cover_text', label: '近期掃描涵蓋' }, { k: 'scanned_at', label: '最近掃描', mono: true }, { k: 'alive_text', label: '同網段別台活著', mono: true }]" />
        </template>
        <div class="bar"><b>人工確認</b>
          <span v-if="mk && !contradict" data-test="basis-mark">{{ mk.state_label || STATE_TEXT[mk.state] }}・{{ mk.by || '—' }}・{{ mk.at }}<template v-if="mk.note">・備註：{{ mk.note }}</template></span>
          <span v-else-if="!mk" class="muted">沒有（照系統自動判定）</span></div>
        <div v-if="mk?.conflict" class="conflict" data-test="basis-conflict" :data-kind="mk.conflict">
          <b>這筆確認目前不生效</b>：{{ conflictText }}。範圍照系統判定顯示；請重新確認，或取消確認。
          <ul v-if="contradict" class="cl"><li v-for="(o, i) in others" :key="i" data-test="basis-conflict-item">{{ oneText(o) }}</li></ul>
        </div>
        <p v-if="others.length && !contradict" class="others" data-test="basis-others">這台另有 {{ others.length }} 筆確認：<span v-for="(o, i) in others" :key="i">{{ i ? '；' : '' }}{{ o.state_label || STATE_TEXT[o.state] || o.state }}・{{ o.by || '—' }}・{{ o.at }}<template v-if="o.note">・備註：{{ o.note }}</template></span>。取消時會一次全部清掉。</p>
        <p v-if="histErr" class="err">{{ histErr }}</p>
        <V2Table v-if="hist.length" :rows="hist" prefix="H" row-key="id" unit="筆" :search="false" :export-name="`${ds.nameOf(row)}_人工確認歷史`" empty="沒有歷史"
                 :cols="[{ k: 'acted_at', label: '時間', mono: true }, { k: 'acted_by', label: '誰' }, { k: 'act_text', label: '動作' }, { k: 'before_text', label: '改前' }, { k: 'note', label: '備註', wrap: true }]" />
        <div class="bar">
          <template v-if="ds.isAdmin && row.scope_key && !row.retired">
            <button v-if="mk?.state !== 'in_use' || mk?.conflict" type="button" class="btn2" data-test="basis-in" @click="ds.askMark('in_use', [row])">{{ mk?.conflict ? '重新確認：確定在用' : '確定在用' }}</button>
            <span v-if="mk?.state !== 'not_in_use' || mk?.conflict" class="outblk">
  <button type="button" class="btn2" :class="{ off: !canOut }" :disabled="!canOut" data-test="basis-out" @click="ds.askMark('not_in_use', [row])"><template v-if="!canOut">⊘ </template>{{ mk?.conflict ? '重新確認：確認沒在用' : '確認沒在用' }}</button>
              <span v-if="!canOut" class="cannot" data-test="basis-cannot">{{ whyNot }}</span>
            </span>
            <button v-if="mk" type="button" class="btn2" data-test="basis-clear" @click="ds.askMark('clear', [row])">取消確認</button>
          </template>
          <span v-else-if="!ds.isAdmin" class="muted">人工確認限管理員</span>
          <button v-if="!isViewer" type="button" class="btn2" data-test="basis-export" :disabled="exporting" @click="exportOne">{{ exporting ? '匯出中…' : '匯出這台的查證結果' }}</button>
          <button type="button" class="btn2" data-test="basis-close" @click="ds.closeBasis()">關閉</button>
        </div>
      </div>
    </template>

    <template v-if="ds.ask.open">
      <div class="mask top" @click="ds.cancelMark()" />
      <div class="modal sm" role="dialog" aria-label="人工確認" data-test="mk-dialog">
        <h3 class="h3">{{ ASK_TITLE[ds.ask.state] }}：{{ ds.ask.rows.length }} 台</h3>
        <p class="names" data-test="mk-names">{{ names }}</p>
        <label v-if="ds.ask.state !== 'clear'">備註<template v-if="ds.noteNeeded">（必填）</template>
          <textarea v-model="ds.ask.note" class="in" rows="3" data-test="mk-note" aria-label="備註" /></label>
        <p v-if="ds.ask.err" class="err" data-test="mk-err">{{ ds.ask.err }}</p>
        <div class="bar"><button type="button" class="btn" data-test="mk-submit" :disabled="ds.ask.busy" @click="ds.submitMark()">{{ ds.ask.busy ? '送出中…' : `送出（${ds.ask.rows.length} 台）` }}</button>
          <button type="button" class="btn2" data-test="mk-cancel" @click="ds.cancelMark()">取消</button></div>
      </div>
    </template>
  </div>
</template>

<style scoped>
.mask { position: fixed; inset: 0; background: rgba(0,0,0,.45); z-index: 39; }
.mask.top { z-index: 41; }
.modal { position: fixed; left: 50%; top: 50%; transform: translate(-50%, -50%); max-width: 94vw; max-height: 90vh; overflow: auto; background: var(--card); border: 1px solid var(--border-strong); border-radius: var(--radius); box-shadow: var(--shadow); z-index: 40; padding: 18px 20px; }
.modal.wide { width: 760px; }
.modal.sm { width: 420px; z-index: 42; }
.h3 { margin: 0 0 8px; font-size: 15px; }
.kv { display: grid; grid-template-columns: 110px 1fr; gap: 4px 12px; font-size: 13px; margin-bottom: 8px; }
.kv .k { color: var(--ink-aux); }
.bar { display: flex; gap: 8px; align-items: center; flex-wrap: wrap; margin: 10px 0 6px; font-size: 13px; }
.mono { font-family: var(--disp); }
.muted { color: var(--muted); font-size: 12px; }
.err { color: var(--bad); font-size: 13px; }
.never { color: var(--muted); }
.tag.warn { margin-left: 8px; font-size: 12px; padding: 1px 8px; border-radius: 999px; background: var(--warn-soft); color: var(--warn-text); }
.conflict { margin: 4px 0; padding: 8px 10px; border: 1px solid var(--warn); border-left-width: 4px; border-radius: 8px; background: var(--warn-soft); color: var(--warn-text); font-size: 13px; }
.conflict .cl { margin: 4px 0 0; padding-left: 18px; }
.btn2.off, .btn2.off:disabled { border: 1.5px dashed var(--border-strong); background: repeating-linear-gradient(135deg, var(--sub) 0 5px, var(--border-strong) 5px 6px); color: var(--ink-aux); cursor: not-allowed; opacity: 1; }
.outblk { display: inline-flex; flex-direction: column; align-items: flex-start; gap: 3px; }
.cannot { font-size: 12px; color: var(--ink-aux); max-width: 330px; }
.others { font-size: 13px; color: var(--ink-soft); margin: 4px 0; }
.names { font-size: 13px; color: var(--ink-soft); margin: 4px 0 8px; }
.modal label { display: block; font-size: 12px; color: var(--muted); margin-top: 8px; }
.in { width: 100%; box-sizing: border-box; margin-top: 3px; padding: 5px 10px; border: 1px solid var(--border-strong); border-radius: 8px; background: var(--card); color: var(--ink); font: inherit; font-size: 13px; }
.btn { border: 1px solid var(--brand); background: var(--brand); color: var(--type-on); border-radius: 8px; padding: 5px 14px; font-size: 13px; font-family: inherit; cursor: pointer; }
.btn2 { font-family: inherit; font-size: 13px; padding: 4px 12px; border-radius: 8px; border: 1px solid var(--border-strong); background: var(--card); cursor: pointer; }
.btn:disabled, .btn2:disabled { opacity: .5; cursor: default; }
</style>
