<script setup lang="ts">
// 主機頁「更多 › 上線檢查」（NB-Q6 新機上線按 A，第一批）：一行結論 → A／只檢查兩顆按鈕（不能按就寫原因）→ 鎖定原因與解鎖 →
// 表單 → 執行中進度 → 結果與報告 → 這台的執行紀錄、鎖定異動。能不能按一律聽後端（/api/golive-run/state），畫面不自己判。
// 執行端目前是示範執行器（不連任何主機）；工具呼叫介面定案後換真的，畫面靠 executor 欄位顯示「示範模式」。
const props = defineProps<{ serial: string; mkey: string; name?: string }>()
const { apiFetch } = useApi()
const { showToast } = useToast()
const route = useRoute()
const router = useRouter()
const apiBase = ((useRuntimeConfig().public as any).apiBase || '') as string

const st = ref<any>(null)
const err = ref('')
const audit = ref<any[] | null>(null)
const month = ref('')
const mode = ref<'' | 'a' | 'check'>('')
const sending = ref(false)
const showUnlock = ref(false)
const showPam = ref(false)
const pamNote = ref('')
const ul = reactive({ granted_to: '', ticket: '', reason: '' })
const f = reactive({ hostname: '', ticket: '', note: '', useNote: false, edr: true, reboot: true, login_account: 'root', password: '' })
const picked = ref<any>(null)
let seq = 0
let timer: ReturnType<typeof setTimeout> | null = null
let alive = true

// 工具裁定（規格 v1）：GO＝可以上線、CHECK＝需確認後上線、NOGO＝不可上線；結束碼 10＝有自動設定失敗
const VERDICT: Record<string, { t: string; tone: string }> = {
  pass: { t: '可以上線', tone: 'good' }, check: { t: '需確認', tone: 'warn' }, fail: { t: '不可上線', tone: 'bad' },
  autofix_failed: { t: '自動設定沒做到', tone: 'warn' }, gated: { t: '已交 PAM：只檢查、沒改設定', tone: 'warn' }, unknown: { t: '無法判斷', tone: 'warn' },
}
const warns = (j: any): string[] => (Array.isArray(j?.summary?.warnings) ? j.summary.warnings : [])
const STATUS: Record<string, string> = { queued: '排隊中', running: '執行中', ok: '完成', failed: '失敗', cancelled: '已取消', interrupted: '中斷' }
const ERR: Record<string, string> = { login: '登入失敗', connect: '連不上', identity: '主機身分不符，沒有改設定', tool: '工具執行失敗', timeout: '逾時', interrupted: '服務重啟中斷',
  busy: '這台已有 A 在跑或剛排重開（不自動重試）', toolkit: '工具包檢查碼不符，沒有執行', args: '參數不對，沒有執行', not_ready: '只檢查尚未接上', precheck: '開始前檢查沒過', store: '收回結果時出錯', start: '背景工作開不起來' }
const COUNT: Record<string, string> = { pass: '通過', fail: '沒過', warn: '警告', info: '資訊', na: '不適用', autofix_failed: '自動設定沒做到', skipped: '略過', unknown: '無法判斷' }

function stop() { if (timer) { clearTimeout(timer); timer = null } }
async function load() {
  const my = ++seq
  stop()
  try {
    const r = await apiFetch<any>('/api/golive-run/state', { query: { asset_serial: props.serial } })
    if (my !== seq || !alive) return
    const wasActive = !!st.value?.active
    st.value = r; err.value = ''
    if (wasActive && !r.active) loadAudit()              // 工作剛結束：異動紀錄多了「結束」那一筆
    if (!ul.granted_to && r.operators?.length) ul.granted_to = r.operators[0]
    syncPicked()
    if (r.active) timer = setTimeout(load, 2000)          // 執行中每 2 秒重讀（關掉畫面工作照跑，回來就看得到）
  } catch (e: any) { if (my === seq) err.value = `上線檢查讀取失敗：${e?.data?.detail ?? e?.message ?? '未知錯誤'}` }
}
async function loadAudit() {
  try { audit.value = (await apiFetch<any>('/api/golive-run/audit', { query: { asset_serial: props.serial, month: month.value || undefined } })).items } catch (e: any) { audit.value = []; showToast(`讀不到異動紀錄：${e?.data?.detail ?? e?.message ?? ''}`, 'error') }
}
function syncPicked() {
  const jobs = st.value?.jobs ?? []
  const want = Number(route.query.job || 0)
  picked.value = (want && jobs.find((j: any) => j.id === want)) || st.value?.active || jobs[0] || null
}
onMounted(() => { load(); loadAudit() })
onBeforeUnmount(() => { alive = false; stop() })
watch(() => props.serial, () => { mode.value = ''; st.value = null; picked.value = null; load(); loadAudit() })
watch(() => route.query.job, syncPicked)
watch(month, loadAudit)

const btn = computed(() => st.value?.buttons ?? null)
const lock = computed(() => btn.value?.lock ?? null)
const demo = computed(() => st.value?.executor === 'demo')
const asset = computed(() => st.value?.asset ?? {})
const prodA = computed(() => mode.value === 'a' && !asset.value.test_env)
const lastA = computed(() => (st.value?.jobs ?? []).find((j: any) => j.mode === 'a' && j.status === 'ok'))
const canPam = computed(() => (st.value?.is_operator || st.value?.is_admin) && lock.value && lock.value.code !== 'pam_marked')

const headline = computed(() => {
  const s = st.value
  if (!s) return ''
  if (!s.enabled) return '這個功能還沒開啟'
  if (s.active) return `執行中：${s.active.phase || STATUS[s.active.status]}`
  const last = s.jobs?.[0]
  if (lock.value?.locked) return `A 已鎖住：只能檢查（${lock.value.text}）`
  if (!last) return '還沒在這台跑過上線工具'
  return `上次 ${String(last.queued_at).slice(5, 16)} ${last.mode_label}：${verdictText(last)}`
})
function verdictText(j: any) {
  if (j.status === 'ok') return (VERDICT[j.verdict]?.t ?? '無法判斷') + (warns(j).length ? '（有警告）' : '') + (j.simulated ? '（示範）' : '')
  if (j.status === 'failed') return `中途失敗：${ERR[j.error_kind] ?? j.error_kind ?? ''}`
  return STATUS[j.status] ?? j.status
}
const tone = (j: any) => (j.status === 'ok' ? (warns(j).length && VERDICT[j.verdict]?.tone === 'good' ? 'warn' : (VERDICT[j.verdict]?.tone ?? 'warn'))
  : j.status === 'failed' || j.status === 'interrupted' ? 'bad' : '')
// 重開機後的狀態：只看 22 埠先斷再回來（不再登入）；連不回來不算失敗，請人到 vCenter 主控台看
const rebootText = (j: any) => {
  if (!j || j.mode !== 'a' || j.status !== 'ok') return ''
  if (j.summary?.manual_reboot) return '設定全過，但工具排重開機失敗：要人手動重開'
  if (j.summary?.reboot !== 'scheduled') return j.reboot ? '這次沒有重開機' : ''
  if (j.reboot_back === 1) return '已重開機，主機已開機回來'
  return j.summary?.reboot_note || '重開後連不上，請到 vCenter 主控台看'
}

function open(m: 'a' | 'check') {
  mode.value = m
  f.hostname = m === 'a' ? (asset.value.hostname || '') : ''
  f.ticket = m === 'a' && lock.value?.unlock ? lock.value.unlock.ticket : ''      // 解鎖票綁工單：帶入開票時的工單號
  f.note = ''; f.useNote = false; f.edr = true; f.password = ''
  f.reboot = m === 'a' && !!st.value?.default_reboot && !lastA.value     // 再跑第二次預設不重開機
}
function close() { mode.value = ''; f.password = '' }
const startText = computed(() => (mode.value === 'check' ? '開始檢查（不改設定、不重開機）' : f.reboot ? '開始（跑完會重開機）' : '開始（不重開機）'))
async function submit() {
  if (sending.value || !mode.value) return
  const useNote = f.useNote && !prodA.value
  if (useNote ? f.note.trim().length < 2 : !f.ticket.trim()) { showToast(useNote ? '請填備註（至少 2 個字）' : '請填工單號', 'warn'); return }
  if (mode.value === 'a' && !confirm(`對 ${props.name || asset.value.hostname}（${asset.value.ip}）執行「A 自動設定＋檢查」？\n會改主機設定${f.reboot ? '，跑完會重開機' : ''}。`)) return
  sending.value = true
  try {
    const body: any = { mode: mode.value, ticket: useNote ? '' : f.ticket.trim(), note: useNote ? f.note.trim() : f.note.trim(), login_account: f.login_account.trim() || 'root' }
    if (body.login_account !== 'root') body.become = 'sudo'                  // 不是 root 一律 sudo（不支援 su）
    if (mode.value === 'a') Object.assign(body, { hostname: f.hostname.trim(), edr: f.edr, reboot: f.reboot })
    if (!demo.value) body.password = f.password
    const r = await apiFetch<any>(`/api/golive-run/${encodeURIComponent(props.serial)}/submit`, { method: 'POST', body, quietTarget: `${props.name || ''}（${asset.value.ip || ''}）・新機上線` })
    close()
    showToast(`已排入：${r.job.mode_label}`, 'success')
    await router.replace({ query: { ...route.query, job: String(r.job_id) } })
    await load()
  } catch (e: any) {
    if (e?.cancelled) { showToast('已取消，沒有執行', 'info'); return }
    const d = e?.data?.detail
    showToast(typeof d === 'string' ? d : d?.message ?? e?.message ?? '送出失敗', 'error')
  } finally { sending.value = false; f.password = '' }
}
async function cancelJob(id: number) {
  try { await apiFetch(`/api/golive-run/jobs/${id}/cancel`, { method: 'POST' }); showToast('已取消，沒有碰到主機', 'success'); load() } catch (e: any) { showToast(e?.data?.detail ?? e?.message ?? '取消失敗', 'error'); load() }
}
async function markPam() {
  try {
    await apiFetch(`/api/golive-run/${encodeURIComponent(props.serial)}/pam-mark`, { method: 'POST', body: { note: pamNote.value } })
    showToast('已標記交 PAM，A 鎖住', 'success'); showPam.value = false; pamNote.value = ''; load(); loadAudit()
  } catch (e: any) { const d = e?.data?.detail; showToast(typeof d === 'string' ? d : d?.message ?? '標記失敗', 'error') }
}
async function unlock() {
  if (ul.reason.trim().length < 4 || !ul.ticket.trim() || !ul.granted_to) { showToast('原因（至少 4 個字）、工單號、給誰用都要填', 'warn'); return }
  try {
    const r = await apiFetch<any>(`/api/golive-run/${encodeURIComponent(props.serial)}/unlock`, { method: 'POST', body: { ...ul } })
    showToast(`已解鎖一次，給 ${ul.granted_to}，${String(r.expires_at).slice(11, 16)} 前有效`, 'success')
    showUnlock.value = false; ul.ticket = ''; ul.reason = ''; load(); loadAudit()
  } catch (e: any) { const d = e?.data?.detail; showToast(typeof d === 'string' ? d : d?.message ?? '解鎖失敗', 'error') }
}
async function revoke(id: number) {
  try { await apiFetch('/api/golive-run/unlock-revoke', { method: 'POST', body: { unlock_id: id } }); showToast('解鎖票已撤銷', 'success'); load(); loadAudit() } catch (e: any) { showToast(e?.data?.detail ?? e?.message ?? '撤銷失敗', 'error') }
}

// 執行中經過時間（每秒更新）
const nowTick = ref(Date.now())
let tick: ReturnType<typeof setInterval> | null = null
onMounted(() => { tick = setInterval(() => { nowTick.value = Date.now() }, 1000) })
onBeforeUnmount(() => { if (tick) clearInterval(tick) })
const elapsed = (j: any) => { const t = Date.parse(String(j.started_at || j.queued_at).replace(' ', 'T')); return Number.isNaN(t) ? '—' : `${Math.max(0, Math.floor((nowTick.value - t) / 1000))} 秒` }

const counts = computed(() => Object.entries((picked.value?.summary?.counts ?? {}) as Record<string, number>).map(([k, n]) => ({ k, label: COUNT[k] ?? k, n })))
const files = computed(() => Object.entries((picked.value?.reports ?? {}) as Record<string, number>).map(([n, size], i) => ({ n, size, no: `F${i + 1}`,
  label: n === 'report.html' ? '上線報告（網頁版，下載後開啟）' : n === 'result.json' ? '結果（JSON）' : n === 'SHA256SUMS' ? '檢查碼（SHA256SUMS）'
    : n === 'last_result.env' ? '工具結果檔（last_result.env）' : /\.(tar\.gz|tgz)$/.test(n) ? `上線報告整包（${n}，檢查碼已核對）` : n })))
const fileUrl = (n: string) => `${apiBase}/api/golive-run/jobs/${picked.value.id}/report/${encodeURIComponent(n)}`
const kb = (b: number) => (b < 1024 ? `${b} B` : `${(b / 1024).toFixed(1)} KB`)

const jobRows = computed(() => (st.value?.jobs ?? []).filter((j: any) => !month.value || String(j.queued_at).startsWith(month.value))
  .map((j: any) => ({ ...j, __no: j.id, when: String(j.queued_at).slice(0, 16), tk: j.ticket || j.note || '', res: verdictText(j), rb: j.mode === 'a' ? (j.reboot ? '有' : '沒有') : '—' })))
const jobCols = [
  { k: 'when', label: '時間', mono: true, link: (r: any) => `/v2/machine/${encodeURIComponent(props.mkey)}?tab=golive&job=${r.id}` },
  { k: 'mode_label', label: '做什麼' }, { k: 'tk', label: '工單／備註' }, { k: 'by_user', label: '誰' }, { k: 'login_account', label: '登入帳號' },
  { k: 'rb', label: '重開機' }, { k: 'res', label: '結果', tone: (r: any) => ({ good: 'dr', warn: 'test', bad: 'bad' } as Record<string, string>)[tone(r)] ?? '' },
  { k: 'src_ip', label: '操作來源', mono: true }, { k: 'tool_version', label: '工具版本' },
]
const ACT: Record<string, string> = { pam_mark: '標記已交 PAM', unlock_grant: '解鎖 A（一次）', unlock_revoke: '撤銷解鎖', submit: '送出', finish: '結束', cancel: '取消', report_download: '下載報告', config_change: '改設定', config_operators: '改名單' }
const auditRows = computed(() => (audit.value ?? []).map((a: any) => ({ ...a, __no: a.id, when: String(a.at).slice(0, 16), act: ACT[a.action] ?? a.action,
  info: [a.detail?.ticket, a.detail?.reason, a.detail?.to && `給 ${a.detail.to}`, a.detail?.mode && (a.detail.mode === 'a' ? 'A' : '只檢查'), a.detail?.job_id && `工作 #${a.detail.job_id}`, a.detail?.name, a.detail?.note].filter(Boolean).join('・') })))
const auditCols = [{ k: 'when', label: '時間', mono: true }, { k: 'act', label: '做什麼' }, { k: 'info', label: '內容' }, { k: 'actor', label: '誰' }]
</script>

<template>
  <section class="gl" data-testid="golive-run">
    <div class="hd"><b>上線檢查</b><span class="muted">{{ asset.ip || '' }}・{{ asset.os || '作業系統未登記' }}・{{ asset.asset_status || '狀態未填' }}・{{ asset.env_group || '' }}</span>
      <span v-if="demo" class="tag test" data-testid="gl-demo">示範模式・不連線</span>
      <span v-else-if="st?.executor === 'real'" class="tag dr" data-testid="gl-real">正式執行器</span>
      <InfoNote>A＝連進主機跑上線前檢查工具的「自動設定＋檢查」，會改設定、最後重開機（可關）。只有「待上線」而且沒被鎖的主機按得到 A；
        標記「已交 PAM」後只能檢查，要管理員開一次性的解鎖。密碼只用這一次、不保存。執行器由管理員在系統設定選：示範（不連主機，結果標「示範」、不影響鎖定）
        或正式（真的連線；登入帳號不是 root 時用 sudo，不支援 su；只檢查還沒接上）。</InfoNote>
    </div>
    <p v-if="err" class="err">{{ err }}</p>
    <p v-else-if="!st" class="muted">讀取中…</p>
    <template v-else>
      <p class="concl" data-testid="gl-concl">{{ headline }}</p>
      <p v-if="!st.enabled" class="muted" data-testid="gl-off">
        <NuxtLink v-if="st.is_admin" class="btn" to="/v2/settings?st=dev">⚙ 到功能開關開啟</NuxtLink>
        <template v-else>請管理員到「系統設定 › 功能開關」開啟</template>
        <InfoNote>開啟後先接的是示範執行器：不連主機、結果標「示範」。真正連主機的執行器等上線工具的呼叫介面定案後換上。</InfoNote>
      </p>
      <template v-if="st.enabled">
        <div class="row">
          <button type="button" class="btn pri big" data-testid="gl-a" :disabled="!btn.a.ok || !!st.active" :title="btn.a.why || ''" @click="open('a')">A　自動設定＋檢查</button>
          <button type="button" class="btn big" data-testid="gl-check" :disabled="!btn.check.ok || !!st.active" :title="btn.check.why || ''" @click="open('check')">只檢查（不改設定）</button>
          <span v-if="lock && !lock.locked" class="tag dr">待上線・未標記交 PAM</span>
          <button v-if="canPam" type="button" class="lnk" data-testid="gl-pam" @click="showPam = !showPam">標記已交 PAM</button>
        </div>
        <ul v-if="!st.active" class="why">
          <li v-if="!btn.a.ok && btn.a.code !== 'locked'">A：{{ btn.a.why }}</li>
          <li v-if="!btn.check.ok">只檢查：{{ btn.check.why }}</li>
        </ul>
        <div v-if="showPam" class="sub">
          <input v-model="pamNote" class="inp" placeholder="備註（例：PAM 單號）" maxlength="200">
          <button type="button" class="btn danger" data-testid="gl-pam-ok" @click="markPam">確定標記（A 會鎖住）</button>
          <button type="button" class="lnk" @click="showPam = false">取消</button>
        </div>

        <!-- 鎖住的原因與解鎖 -->
        <div v-if="lock?.locked" class="lockbox" data-testid="gl-lock">
          <b>鎖住的原因</b>
          <span v-for="(r, i) in (lock.reasons ?? [])" :key="r.code" class="rs">
            <span class="tag" :class="r.code === 'pam_marked' ? 'none' : 'test'">L{{ i + 1 }} {{ r.text }}</span>
            <span v-if="r.by || r.at" class="muted">{{ r.by || '' }} {{ String(r.at || '').slice(0, 16) }}</span>
            <span v-if="r.code === 'pam_marked' && lock.note" class="muted">・{{ lock.note }}</span></span>
          <InfoNote>鎖住的原因固定四種：已標記交 PAM；root 密碼在工具設定後變過；無法判斷 root 密碼狀態（保守鎖住，不代表已交 PAM）；這台不是「待上線」。</InfoNote>
          <span v-if="lock.unlock" class="tag dr">已解鎖一次給你・{{ String(lock.unlock.expires_at).slice(11, 16) }} 前有效・工單 {{ lock.unlock.ticket }}</span>
          <span class="sp" />
          <button v-if="st.is_admin" type="button" class="btn" data-testid="gl-unlock" @click="showUnlock = !showUnlock">解鎖</button>
          <span v-else class="muted">只有管理員可以解鎖</span>
          <div v-if="showUnlock && st.is_admin" class="form full">
            <label>解鎖原因</label><input v-model="ul.reason" class="inp" placeholder="必填，至少 4 個字" maxlength="200">
            <label>工單號</label><input v-model="ul.ticket" class="inp" placeholder="必填" maxlength="64">
            <label>給誰用</label><select v-model="ul.granted_to" class="inp"><option v-for="o in st.operators" :key="o" :value="o">{{ o }}</option></select>
            <label>有效</label><span class="muted">只能用一次・{{ st.unlock_minutes }} 分鐘內沒開始就失效</span>
            <p class="warnbox">這台的 root 密碼可能已經在 PAM 裡。解鎖後跑 A 會改掉 root 密碼，跑完要重新交 PAM。</p>
            <span /><div class="row"><button type="button" class="btn danger" data-testid="gl-unlock-ok" @click="unlock">確認解鎖</button><button type="button" class="lnk" @click="showUnlock = false">取消</button></div>
          </div>
        </div>

        <!-- 表單 -->
        <div v-if="mode" class="card2" data-testid="gl-form">
          <b>{{ mode === 'a' ? 'A　自動設定＋檢查' : '只檢查（不改設定）' }}</b><span class="muted">{{ name }}・{{ asset.ip }}</span>
          <div class="form">
            <template v-if="mode === 'a'">
              <label>要設定成的主機名</label>
              <div><input v-model="f.hostname" class="inp" maxlength="63" data-testid="gl-hostname"><span class="muted">資產登記：{{ asset.hostname || '未填' }}</span></div>
            </template>
            <label>環境</label><span>{{ asset.env_group || '未填' }}<span class="muted">依資產登記</span></span>
            <label>{{ f.useNote && !prodA ? '備註' : '工單號' }}</label>
            <div>
              <input v-if="f.useNote && !prodA" v-model="f.note" class="inp" maxlength="200" placeholder="例：新範本試跑" data-testid="gl-note">
              <input v-else v-model="f.ticket" class="inp" maxlength="64" placeholder="例：CHG-2026-1204-07" data-testid="gl-ticket">
              <button v-if="!prodA" type="button" class="lnk" @click="f.useNote = !f.useNote">{{ f.useNote ? '改填工單號' : '改填備註' }}</button>
              <span v-else class="muted">正式環境按 A 一定要工單號</span>
            </div>
            <template v-if="mode === 'a'">
              <label>安裝 EDR</label><div class="row"><label><input v-model="f.edr" type="radio" :value="true"> 要裝</label><label><input v-model="f.edr" type="radio" :value="false"> 不裝</label></div>
              <label>跑完重開機</label><div class="row"><label><input v-model="f.reboot" type="checkbox" data-testid="gl-reboot"> 重開機</label>
                <InfoNote>報告在重開機之前先收回來，密碼也在那時清掉；重開機後只確認主機有開機回來，不會再用密碼登入。這台跑過 A 之後，這個選項預設不勾。</InfoNote></div>
            </template>
            <label>登入帳號</label>
            <div><input v-model="f.login_account" class="inp" maxlength="32" data-testid="gl-acct">
              <span v-if="f.login_account.trim() && f.login_account.trim() !== 'root'" class="muted">用 sudo 切換成 root</span></div>
            <template v-if="!demo">
              <label>密碼</label><input v-model="f.password" class="inp" type="password" autocomplete="off" placeholder="只用這一次，不保存" data-testid="gl-pw">
            </template>
            <template v-else><label>密碼</label><span class="muted">示範模式不連線，不用輸入</span></template>
          </div>
          <div class="row">
            <button type="button" class="btn pri" data-testid="gl-go" :disabled="sending" @click="submit">{{ sending ? '送出中…' : startText }}</button>
            <button type="button" class="lnk" @click="close">取消</button>
          </div>
        </div>
      </template>

      <!-- 進行中／選中的這一次 -->
      <div v-if="picked" class="card2" data-testid="gl-job">
        <div class="row"><b>#{{ picked.id }} {{ picked.mode_label }}</b>
          <span class="tag" :class="({ good: 'dr', warn: 'test', bad: 'bad' } as any)[tone(picked)] ?? ''" data-testid="gl-job-status">{{ verdictText(picked) }}</span>
          <span class="muted">{{ picked.by_user }}・{{ String(picked.queued_at).slice(5, 16) }}・{{ picked.ticket || picked.note || '' }}</span></div>
        <template v-if="['queued', 'running'].includes(picked.status)">
          <p class="phase" data-testid="gl-phase">{{ picked.phase || STATUS[picked.status] }}<span class="muted">・已經過 {{ elapsed(picked) }}</span></p>
          <p class="muted">可以關掉這個畫面，工作會在伺服器繼續跑；回到這頁就看得到進度。</p>
          <button v-if="picked.status === 'queued'" type="button" class="btn" data-testid="gl-cancel" @click="cancelJob(picked.id)">取消（還沒碰主機）</button>
        </template>
        <template v-else>
          <p v-if="picked.status === 'failed'" class="err">{{ ERR[picked.error_kind] ?? '失敗' }}：{{ picked.error || '' }}</p>
          <p v-if="rebootText(picked)" class="rb" :class="picked.reboot_back === 1 ? '' : 'warn'" data-testid="gl-reboot-state">{{ rebootText(picked) }}</p>
          <ul v-if="warns(picked).length" class="wl" data-testid="gl-warnings"><li v-for="(w, i) in warns(picked)" :key="i">W{{ i + 1 }} {{ w }}</li></ul>
          <p v-else-if="picked.cleaned === 0 && !picked.simulated" class="rb warn" data-testid="gl-not-cleaned">設定檔可能還在主機上，請手動刪 /root/golive/golive_site.conf</p>
          <div v-if="counts.length" class="cnt"><span v-for="c in counts" :key="c.k" class="ci">{{ c.label }} <b>{{ c.n }}</b></span>
            <InfoNote>件數取自工具交回的結果檔；逐項明細在報告整包裡（下載後開啟）。</InfoNote></div>
          <ul v-if="files.length" class="files" data-testid="gl-files">
            <li v-for="x in files" :key="x.n"><span class="mono">{{ x.no }}</span><a :href="fileUrl(x.n)" class="lnk2">{{ x.label }}</a><span class="muted">{{ kb(x.size) }}</span></li>
          </ul>
          <p v-else-if="picked.status === 'ok'" class="muted">沒有交回報告</p>
          <details class="more"><summary>更多</summary>
            <span class="muted">工具版本 {{ picked.tool_version || '—' }}・選單 SHA256 {{ picked.tool_sha256 || '—' }}・工作編號 {{ picked.summary?.run_id || '—' }}・主機上的設定檔{{ picked.cleaned === 1 ? '已清除' : picked.cleaned === 0 ? '沒有清掉' : '—' }}・重開機{{ picked.reboot ? (picked.reboot_back ? '後已確認開機回來' : '後沒確認') : '：沒有' }}・登入帳號 {{ picked.login_account }}（密碼不保存）・操作來源 {{ picked.src_ip || '—' }}</span>
          </details>
        </template>
      </div>

      <h4 class="h4">這台的執行紀錄<span class="muted">（{{ jobRows.length }} 筆）</span>
        <input v-model="month" type="month" class="inp sm" aria-label="月份"></h4>
      <V2Table :rows="jobRows" :cols="jobCols" prefix="H" :export-name="`上線檢查紀錄_${name || ''}`" empty="還沒有。按 A 或「只檢查」之後，報告會出現在這裡。" />
      <details class="more"><summary>鎖定與設定異動（{{ auditRows.length }} 筆）</summary>
        <V2Table :rows="auditRows" :cols="auditCols" prefix="C" :export-name="`上線檢查異動_${name || ''}`" empty="沒有異動" />
        <p v-if="lock?.unlock && st.is_admin" class="muted">有效中的解鎖票 #{{ lock.unlock.id }}<button type="button" class="lnk" @click="revoke(lock.unlock.id)">撤銷</button></p>
      </details>
    </template>
  </section>
</template>

<style scoped>
.gl { background: var(--card); border: 1px solid var(--border); border-radius: var(--radius); padding: 12px 16px; display: flex; flex-direction: column; gap: 10px; }
.hd, .row { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; }
.sp { flex: 1; }
.muted { color: var(--ink-aux); font-size: 13px; margin-left: 6px; }
.err { color: var(--bad); margin: 0; }
.concl { margin: 0; font-size: 16px; font-weight: 600; }
.why { margin: 0; padding-left: 18px; color: var(--warn-text); font-size: 13px; }
.why:empty { display: none; }
.btn { font: inherit; font-size: 13px; padding: 5px 12px; border-radius: 8px; border: 1px solid var(--border-strong); color: var(--ink); background: var(--card); cursor: pointer; }
.btn.big { padding: 8px 16px; font-size: 14px; }
.btn.pri { background: var(--brand); border-color: var(--brand); color: #fff; }
.btn.danger { border-color: var(--bad); color: var(--bad); }
.btn:disabled { opacity: .5; cursor: not-allowed; }
.lnk { font: inherit; font-size: 13px; color: var(--link, var(--brand-dark)); background: none; border: 0; cursor: pointer; text-decoration: underline; }
.lnk2 { color: var(--link, var(--brand-dark)); margin: 0 8px; }
.tag { font-size: 12px; padding: 2px 8px; border-radius: 999px; background: var(--sub); color: var(--ink-soft); }
.tag.dr { background: var(--good-soft); color: var(--good); }
.tag.test { background: var(--warn-soft); color: var(--warn-text); }
.tag.bad { background: var(--bad-soft); color: var(--bad); }
.tag.none { background: var(--sub); color: var(--ink-soft); }
.rs { display: inline-flex; align-items: center; gap: 4px; }
.lockbox { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; padding: 10px 12px; border: 1px solid var(--warn); border-radius: 10px; background: var(--warn-soft); }
.card2 { border: 1px solid var(--border); border-radius: 10px; padding: 10px 12px; display: flex; flex-direction: column; gap: 8px; }
.form { display: grid; grid-template-columns: 140px 1fr; gap: 8px 12px; align-items: center; }
.form.full { width: 100%; }
.inp { font: inherit; font-size: 13px; padding: 4px 8px; border: 1px solid var(--border-strong); border-radius: 6px; background: var(--card); color: var(--ink); max-width: 320px; }
.inp.sm { font-size: 12px; margin-left: 10px; }
.sub { display: flex; gap: 8px; align-items: center; flex-wrap: wrap; }
.warnbox { grid-column: 1 / -1; margin: 0; padding: 6px 10px; border-radius: 8px; background: var(--card); color: var(--warn-text); font-size: 13px; }
.phase { margin: 0; font-weight: 600; }
.rb { margin: 0; font-size: 13px; color: var(--good); }
.rb.warn { color: var(--warn-text); }
.wl { margin: 0; padding-left: 18px; font-size: 13px; color: var(--warn-text); }
.cnt { display: flex; gap: 12px; flex-wrap: wrap; font-size: 13px; }
.ci b { font-family: var(--disp); }
.files { margin: 0; padding-left: 0; list-style: none; font-size: 13px; }
.files li { padding: 2px 0; }
.mono { font-family: var(--disp); }
.h4 { margin: 4px 0 0; font-size: 14px; display: flex; align-items: center; }
.more summary { cursor: pointer; font-size: 13px; color: var(--ink-soft); }
@media (max-width: 640px) { .form { grid-template-columns: 1fr; } }
</style>
