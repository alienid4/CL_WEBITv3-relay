<script setup lang="ts">
// ⚙ 收集身分 › 掃描排程 › 每週整片網段收集（W-U96b；設定層）。
// 同一支 GET／PUT /api/collect/dispatch/weekly（不新增端點）：
//   · GET ?preview_auto=1：手動來源時也算一次自動範圍給人看
//   · GET ?envs=&advice_managed=：用還沒存的值試算（只限管理員；envs 不帶＝用已存、帶空字串＝全部環境）
//   · PUT：只送有改的欄位；會重設暴增煞車基準的存檔（手動→自動、改環境、改「建議排除段內已納管照收」）
//     要帶試算看到的位址數 expected_count，後端重算不一致回 400（R2）
// 漏斗每個數字點了開 V2WeeklyCollectDrawer（下鑽清單、匯出、找位址）。確認暴增／確認排除段清單在 6.1（V2WeeklyCollectTodo）。
interface Auto { count: number; registered: number; env_filtered_out: number; excluded_force: number; excluded_advice: number
  dead_skipped: number; responded: number; never_probed: number; envs: string[]; error?: string
  excluded_unparsed: { total: number; force: number; advice: number }
  ipv6_segments_skipped: number; advice_managed: number | null; advice_managed_error: string | null
  advice_managed_on: boolean; advice_managed_included: number; advice_managed_sent: number; advice_managed_dead: number }
interface Blocker { kind: string; text: string }
interface Weekly {
  enabled: boolean; weekday: number; time: string; targets: string; target_count: number; range_missing: boolean
  source: 'manual' | 'auto'; auto_envs: string[]; advice_managed: boolean
  surge_pct: number; surge_abs: number; auto_batch_size: number; auto_gap_seconds: number; auto_workers: number; overdue_days: number
  num_defaults: Record<string, number>; num_range: Record<string, [number, number]>
  effective_pace: { batch_size: number; gap_seconds: number; workers: number }
  pace_clamped: { field: string; saved: number; effective: number; manual: number }[]
  next_run: string | null; auto: Auto | null; env_choices: string[] | null; auto_baseline: number | null; auto_baseline_at: string | null
  pre_check: { ok: boolean; blockers: Blocker[] }; time_in_market: boolean; state: string; deferred: boolean
  ipv6_note: string | null; preview_surge: { base: number | null; count: number; grow: number | null } | null
  last_success: { started_at: string; finished_at: string | null; target_count: number } | null
  last_run: { status: string; started_at: string; target_count: number; done: number; alive: number; collected: number; error: string | null } | null
  surge_hold: Record<string, any> | null
}
const NUMS = ['surge_pct', 'surge_abs', 'auto_batch_size', 'auto_gap_seconds', 'auto_workers', 'overdue_days'] as const
const NUM_LABEL: Record<string, string> = { surge_pct: '暴增：多幾 %', surge_abs: '暴增：多幾個', auto_batch_size: '一批幾個',
  auto_gap_seconds: '批間幾秒', auto_workers: '同時幾個', overdue_days: '幾天沒跑完算過期' }
const WEEKDAYS = ['週一', '週二', '週三', '週四', '週五', '週六', '週日']

const { apiFetch } = useApi()
const { showToast } = useToast()
const { isAdmin } = useAuth()
const route = useRoute()
const errMsg = (e: any) => { const x = e?.data?.detail; return typeof x === 'string' ? x : x?.message ?? e?.message ?? '未知錯誤' }

const w = ref<Weekly | null>(null)
const err = ref('')
const busy = ref(false)
// 編輯中的值（cfg）＝設定表單；orig＝上次讀到／存好的值（判斷有沒有改、要不要重設基準）
const cfg = reactive<any>({ enabled: true, weekday: 5, time: '22:00', targets: '', source: 'manual', envs: [] as string[],
  advice_managed: false, surge_pct: 20, surge_abs: 500, auto_batch_size: 256, auto_gap_seconds: 120, auto_workers: 16, overdue_days: 8 })
const orig = ref<any>(null)

function fill(s: Weekly) {
  w.value = s
  const v = { enabled: s.enabled, weekday: s.weekday, time: s.time, targets: s.targets, source: s.source,
    envs: [...(s.auto_envs || [])], advice_managed: !!s.advice_managed,
    ...Object.fromEntries(NUMS.map(k => [k, (s as any)[k]])) }
  Object.assign(cfg, JSON.parse(JSON.stringify(v)))
  orig.value = v
}
async function load() {
  err.value = ''
  try { fill(await apiFetch<Weekly>('/api/collect/dispatch/weekly?preview_auto=1')) }
  catch (e: any) { err.value = `每週收集設定讀取失敗：${errMsg(e)}` }
}

// ---- 有沒有改、要不要重設基準 ----
const sameEnvs = (a: string[], b: string[]) => [...a].sort().join('\n') === [...b].sort().join('\n')
const changed = computed<string[]>(() => {
  const o = orig.value
  if (!o) return []
  const out: string[] = []
  for (const k of ['enabled', 'weekday', 'time', 'targets', 'source', 'advice_managed', ...NUMS]) if (String(cfg[k]) !== String(o[k])) out.push(k)
  if (!sameEnvs(cfg.envs, o.envs)) out.push('auto_envs')
  return out
})
const dirty = computed(() => changed.value.length > 0)
const resetsBaseline = computed(() => {
  const o = orig.value
  if (!o || cfg.source !== 'auto') return false
  return o.source !== 'auto' || !sameEnvs(cfg.envs, o.envs) || cfg.advice_managed !== o.advice_managed
})

// ---- 試算（用畫面上還沒存的值）----
const preview = ref<Auto | null>(null)
const previewKey = ref('')
const previewAt = ref('')
const previewBusy = ref(false)
const previewErr = ref('')
const curKey = computed(() => `${[...cfg.envs].sort().join(',')}|${cfg.advice_managed ? 1 : 0}`)
const previewStale = computed(() => !!preview.value && previewKey.value !== curKey.value)
async function runPreview() {
  if (!isAdmin.value || previewBusy.value) return
  previewBusy.value = true
  previewErr.value = ''
  const key = curKey.value
  try {
    const q = `envs=${encodeURIComponent(cfg.envs.join(','))}&advice_managed=${cfg.advice_managed ? 1 : 0}`
    const s = await apiFetch<Weekly>(`/api/collect/dispatch/weekly?${q}`)
    if (s.auto?.error) throw { message: s.auto.error }
    preview.value = s.auto
    previewKey.value = key
    previewAt.value = new Date().toLocaleString('zh-TW', { hour12: false })
  } catch (e: any) {
    previewErr.value = `試算失敗：${errMsg(e)}`
  } finally {
    previewBusy.value = false
  }
}
// R12：切到自動時自動試算一次
watch(() => cfg.source, (v, old) => { if (v === 'auto' && old === 'manual' && isAdmin.value) runPreview() })
// 畫面上顯示的漏斗：有試算用試算，沒有就用已存設定那一份（status 回的 auto）
const funnel = computed<Auto | null>(() => preview.value ?? w.value?.auto ?? null)
const needPreview = computed(() => resetsBaseline.value && (!preview.value || previewStale.value))
const canSave = computed(() => dirty.value && !busy.value && !needPreview.value && isAdmin.value)

async function save() {
  if (!canSave.value) return
  if (resetsBaseline.value) {
    const n = preview.value!.count
    const base = w.value?.auto_baseline
    const diff = base == null ? '' : `比上次基準（${base} 個）${n > base ? `多 ${n - base} 個` : n < base ? `少 ${base - n} 個` : '一樣'}。`
    if (!confirm(`改成這個範圍：下一次（${w.value?.next_run ?? '下一個排定時間'}）會收 ${n} 個位址，暴增煞車基準記成 ${n}。${diff}確定？`)) return
  }
  busy.value = true
  const body: Record<string, any> = {}
  for (const k of changed.value) {
    if (k === 'auto_envs') body.auto_envs = cfg.envs.join(',')
    else if ((NUMS as readonly string[]).includes(k) || k === 'weekday') body[k] = Number(cfg[k])
    else body[k] = cfg[k]
  }
  if (resetsBaseline.value) body.expected_count = preview.value!.count
  try {
    fill(await apiFetch<Weekly>('/api/collect/dispatch/weekly', { method: 'PUT', body }))
    preview.value = null
    showToast('每週收集已儲存', 'success')
  } catch (e: any) {
    const m = errMsg(e)
    // F8：後端重算跟試算數字對不上 → 這份試算過時了（同試算後改開關），要重新試算才能存
    if (m.includes('不一致')) previewKey.value = ''
    showToast(`儲存失敗：${m}`, 'error')
  } finally {
    busy.value = false
  }
}

// ---- 下鑽抽屜 ----
const drawer = ref<string | null>(null)
const drawerParams = computed(() => preview.value && !previewStale.value
  ? { envs: cfg.envs.join(','), advice_managed: cfg.advice_managed } : null)
// W-AGY-WK：試算過時，畫面上的數字是舊試算的，下鑽會撈已存設定 → 數字≠列數；重新試算前不可點
function openDrawer(kind: string) { if (isAdmin.value && !previewStale.value) drawer.value = kind }
// 試算變過時：已開著的下鑽抽屜撈的是舊條件，數字≠列數 → 自動關掉
watch(previewStale, (s) => { if (s) drawer.value = null })

// ---- 盤中、狀態 ----
const slotInMarket = computed(() => !!w.value?.time_in_market && cfg.weekday === w.value?.weekday && cfg.time === w.value?.time)
const lastLine = computed(() => {
  const r = w.value?.last_run
  if (!r) return '還沒跑過'
  const st: Record<string, string> = { ok: '完成', running: '執行中', stopped: '已停止', interrupted: '已中斷', failed: '失敗' }
  // 系統判定沒動靜而收尾的：直接顯示停在哪一批、最後動靜時間
  const label = r.status === 'interrupted' && r.error?.startsWith('可能已中斷') ? r.error : st[r.status] ?? r.status
  return `${r.started_at}｜${label}｜探測 ${r.done}/${r.target_count}、活著 ${r.alive}、已納管 ${r.collected}`
})
const clampedText = (f: string) => {
  const c = w.value?.pace_clamped.find(x => x.field === f)
  return c ? `實際 ${c.effective}（已依手動收集設定 ${c.manual} 調整）` : ''
}

// ---- 離開前檢查未存變更（R12）----
function beforeUnload(e: BeforeUnloadEvent) { if (dirty.value) { e.preventDefault(); e.returnValue = '' } }
onMounted(() => { load(); window.addEventListener('beforeunload', beforeUnload) })
onBeforeUnmount(() => window.removeEventListener('beforeunload', beforeUnload))
const leaveOk = () => (dirty.value ? confirm('每週收集設定還沒儲存，確定離開？') : true)
onBeforeRouteLeave(() => leaveOk())
// F9：設定頁的頁籤／子頁籤用網址參數切（同一頁、只換 query），onBeforeRouteLeave 攔不到 → 換頁籤也要確認
onBeforeRouteUpdate((to: any, from: any) => {
  const moved = to.path !== from.path || to.query?.st !== from.query?.st || to.query?.sub !== from.query?.sub
  return moved ? leaveOk() : true
})
const backFrom = computed(() => route.query.from === 'onboard')
</script>

<template>
  <div class="card" data-test="weekly-settings">
    <div class="ct">每週整片網段收集
      <InfoNote>白天「開始收集」預設只掃已登記的位址；整片網段交給這裡每週自動跑一次，全部重收、批次間隔照節奏（SOC 保護不拿掉）。到點前的阻擋（暴增、排除段解析不出）在 6.1 納管作業頁首「要你處理」確認。</InfoNote>
      <NuxtLink v-if="backFrom" class="lnk" to="/v2/onboard?tab=collect">← 回 6.1 納管作業</NuxtLink>
    </div>
    <p v-if="err" class="err">{{ err }}</p>
    <p v-if="w && !isAdmin" class="muted" data-test="weekly-admin-only">設定限管理員</p>
    <form v-if="w" @submit.prevent="save">
      <div class="row">
        <span class="lb">狀態</span>
        <label class="sw"><input v-model="cfg.enabled" type="checkbox" aria-label="每週整片網段收集" :disabled="!isAdmin"> {{ cfg.enabled ? '啟用' : '已停用' }}</label>
        <span class="st" :class="{ bad: ['失敗', '過期', '待設定'].includes(w.state), ok: w.state === '正常' }" data-test="weekly-state">{{ w.state }}</span>
        <span v-if="w.deferred" class="tag warn">延後，等靜默時段結束補跑</span>
      </div>
      <div class="row">
        <span class="lb">每週</span>
        <select v-model.number="cfg.weekday" class="in narrow" aria-label="每週收集星期" :disabled="!isAdmin">
          <option v-for="(d, i) in WEEKDAYS" :key="i" :value="i">{{ d }}</option>
        </select>
        <input v-model="cfg.time" type="time" class="in" aria-label="每週收集時間" :disabled="!isAdmin">
        <span v-if="slotInMarket" class="tag bad" data-test="weekly-in-market">落在平日盤中，到點一定延後</span>
        <InfoNote>平日盤中（靜默時段）不可設；存檔會擋下。已存的舊值落在盤中不會被自動改，這裡標出來。</InfoNote>
      </div>
      <div class="row">
        <span class="lb">下一次</span><span>{{ w.next_run || '—（停用或沒有範圍）' }}</span>
      </div>
      <div class="row">
        <span class="lb">上一次</span><span :class="{ muted: !w.last_run }">{{ lastLine }}</span>
        <span v-if="w.last_success" class="muted">最近一次跑完 {{ w.last_success.finished_at || w.last_success.started_at }}</span>
      </div>

      <div class="row">
        <span class="lb">範圍來源</span>
        <label class="sw"><input v-model="cfg.source" type="radio" value="manual" name="wk-src" :disabled="!isAdmin"> 手動輸入網段（可含空位址）</label>
        <label class="sw"><input v-model="cfg.source" type="radio" value="auto" name="wk-src" :disabled="!isAdmin" data-test="weekly-src-auto"> 自動跟著已登記主機（只收已登記位址）</label>
        <span v-if="w.surge_hold" class="tag bad" data-test="weekly-surge-hold">暴增未確認：切回自動前先到 6.1 確認</span>
        <InfoNote>手動：照你填的網段（空白就不跑，系統不猜範圍）；手動在「開始收集」跑一次整片網段（至少一個 /24）也會記到這裡。自動：每次到點當下重算＝現役已登記位址裡曾回應過或從沒探過的；探過但一直不通的不每週重打，存活掃描看到它活了就回到範圍。切回手動時原本的網段文字還在。</InfoNote>
      </div>

      <template v-if="cfg.source === 'manual'">
        <div class="row">
          <span class="lb">範圍（{{ w.target_count }} 個位址）</span>
          <textarea v-model="cfg.targets" class="in" rows="3" style="width:320px" placeholder="10.99.1.0/24" aria-label="範圍" :disabled="!isAdmin" />
        </div>
        <p v-if="w.range_missing && w.source === 'manual'" class="warn" data-test="weekly-range-missing">沒有範圍，到時間不會跑</p>
        <p v-if="w.ipv6_note" class="muted">{{ w.ipv6_note }}</p>
      </template>

      <template v-else>
        <div class="row">
          <span class="lb">環境</span>
          <label v-for="e in (w.env_choices || [])" :key="e" class="sw"><input v-model="cfg.envs" type="checkbox" :value="e" :disabled="!isAdmin"> {{ e }}</label>
          <span v-if="!cfg.envs.length" class="muted">全部</span>
        </div>
        <div class="row">
          <span class="lb">建議排除段內已納管的照收</span>
          <label class="sw"><input v-model="cfg.advice_managed" type="checkbox" aria-label="建議排除段內已納管的照收" :disabled="!isAdmin" data-test="weekly-advice-managed"> {{ cfg.advice_managed ? '開' : '關' }}</label>
          <InfoNote>關（預設）：資安建議排除段整段不收，跟以前一樣。開：段裡「收集時本來就會登入」的已納管主機照收（判斷跟收集同一套：取消納管、位址換機、VMware、同一位址多台歸屬不明都不算），段裡其他位址仍不收；強制排除段永遠不收。改這個開關會重設暴增煞車基準，要先試算。</InfoNote>
        </div>
        <div class="row">
          <button type="button" class="btn ghost" :disabled="!isAdmin || previewBusy" data-test="weekly-preview" @click="runPreview">{{ previewBusy ? '試算中…' : '試算' }}</button>
          <span v-if="previewStale" class="tag warn" data-test="weekly-preview-stale">已過時，請重新試算</span>
          <span v-else-if="preview" class="muted">試算 {{ previewAt }}</span>
          <InfoNote>試算用畫面上還沒存的值算一次；真正到點時會再重算一次（那時的登記資料為準）。</InfoNote>
        </div>
        <p v-if="previewErr" class="err">{{ previewErr }}</p>

        <div v-if="funnel" class="funnel" :class="{ stale: previewStale }" data-test="weekly-funnel">
          <div class="fr"><span>現役已登記</span><b>{{ funnel.registered }}</b></div>
          <div class="fr sub"><span>− 環境不符</span><button type="button" class="num" :disabled="previewStale" @click="openDrawer('env_filtered')">{{ funnel.env_filtered_out }}</button></div>
          <div class="fr sub"><span>− 強制排除段</span><button type="button" class="num" :disabled="previewStale" @click="openDrawer('force')">{{ funnel.excluded_force }}</button></div>
          <div class="fr sub"><span>− 資安建議排除段</span><button type="button" class="num" :disabled="previewStale" @click="openDrawer('advice')">{{ funnel.excluded_advice }}</button>
            <span class="muted">
              <template v-if="funnel.advice_managed_on">已放回已納管 <button type="button" class="num" data-test="weekly-advice-managed-back" :disabled="previewStale" @click="openDrawer('advice_managed_back')">{{ funnel.advice_managed_included }}</button>（送出 {{ funnel.advice_managed_sent }}、一直不通 {{ funnel.advice_managed_dead }}）｜已納管共 </template>
              <template v-else>其中已納管 </template>
              <button v-if="funnel.advice_managed != null" type="button" class="num" data-test="weekly-advice-managed-n" :disabled="previewStale" @click="openDrawer('advice_managed')">{{ funnel.advice_managed }}</button>
              <span v-else data-test="weekly-advice-managed-n">{{ preview ? '—' : '未試算' }}</span>
            </span>
            <span v-if="funnel.advice_managed_error" class="err">已納管數算不出：{{ funnel.advice_managed_error }}</span>
          </div>
          <div class="fr sub"><span>− 一直不通略過</span><button type="button" class="num" :disabled="previewStale" @click="openDrawer('dead')">{{ funnel.dead_skipped }}</button></div>
          <div class="fr tot"><span>＝ 送出</span><button type="button" class="num" data-test="weekly-sent" :disabled="previewStale" @click="openDrawer('sent')">{{ funnel.count }}</button>
            <span class="muted">曾回應 <button type="button" class="num" :disabled="previewStale" @click="openDrawer('responded')">{{ funnel.responded }}</button>、從沒探過 <button type="button" class="num" :disabled="previewStale" @click="openDrawer('never_probed')">{{ funnel.never_probed }}</button></span>
          </div>
          <div class="fr sub"><span>排除規則：解析不出</span><button type="button" class="num" :class="{ badn: funnel.excluded_unparsed.total }" :disabled="previewStale" @click="openDrawer('unparsed')">{{ funnel.excluded_unparsed.total }}</button>
            <span class="muted">（強制 {{ funnel.excluded_unparsed.force }}、建議 {{ funnel.excluded_unparsed.advice }}）｜IPv6 段 <button type="button" class="num" :disabled="previewStale" @click="openDrawer('ipv6_segments')">{{ funnel.ipv6_segments_skipped }}</button></span>
            <InfoNote>強制排除段解析不出：到點一律拒跑，修好網段配置表才會跑。建議排除段解析不出：要在 6.1 確認那份清單才跑（清單一變要重新確認）。IPv6 段不影響（每週只收 IPv4）。</InfoNote>
          </div>
          <p v-if="!isAdmin" class="muted">清單限管理員</p>
        </div>
        <div v-if="w.source === 'auto' && w.pre_check.blockers.length" class="warn" data-test="weekly-blockers">
          <div v-for="b in w.pre_check.blockers" :key="b.kind">{{ b.text }}</div>
          <NuxtLink to="/v2/onboard?tab=collect&from=schedule">到 6.1 處理</NuxtLink>
        </div>
        <div class="row">
          <span class="lb">煞車基準</span><span>{{ w.auto_baseline ?? '—' }}</span>
          <span v-if="w.auto_baseline_at" class="muted">（{{ w.auto_baseline_at }}）</span>
        </div>
      </template>

      <details class="fold">
        <summary>暴增煞車、自動範圍節奏、過期天數</summary>
        <div v-for="k in NUMS" :key="k" class="row">
          <span class="lb">{{ NUM_LABEL[k] }}</span>
          <input v-model.number="cfg[k]" type="number" class="in narrow" :min="w.num_range[k]?.[0]" :max="w.num_range[k]?.[1]" :aria-label="NUM_LABEL[k]" :disabled="!isAdmin">
          <span class="muted">預設 {{ w.num_defaults[k] }}</span>
          <span v-if="clampedText(k)" class="tag warn">{{ clampedText(k) }}</span>
        </div>
        <InfoNote>暴增煞車：自動範圍比上一次真正跑完的數字多出「超過百分比」或「超過個數」（先到的算）就拒跑、等你在 6.1 確認；剛好等於門檻不算，門檻設 0＝任何增加都擋。節奏不可以比手動收集的現行設定更激進，被夾住時旁邊會標實際值。過期天數：最近一次真正跑完超過這幾天，6.1 會列進要你處理。</InfoNote>
      </details>

      <div class="bar">
        <button type="submit" class="btn" :disabled="!canSave" data-test="weekly-save">{{ busy ? '儲存中…' : '儲存' }}</button>
        <span v-if="needPreview && dirty" class="tag warn" data-test="weekly-need-preview">先試算</span>
        <span v-else-if="dirty" class="muted">有未儲存的變更</span>
      </div>
    </form>
    <p v-else-if="!err" class="muted">讀取中…</p>

    <V2WeeklyCollectDrawer v-if="drawer" :kind="drawer" :params="drawerParams" @close="drawer = null" />
  </div>
</template>

<style scoped>
.card { border: 1px solid var(--border); border-radius: var(--radius); background: var(--card); padding: 10px 14px; margin: 0 0 12px; }
.ct { font-size: 13px; font-weight: 700; color: var(--ink-soft); margin-bottom: 6px; display: flex; gap: 8px; align-items: center; }
.row { display: flex; gap: 10px; align-items: center; flex-wrap: wrap; font-size: 13px; padding: 5px 0; }
.lb { min-width: 170px; color: var(--ink-soft); }
.sw { display: inline-flex; gap: 6px; align-items: center; }
.in { font-family: inherit; font-size: 13px; padding: 4px 8px; border: 1px solid var(--border-strong); border-radius: 6px; background: var(--card); color: var(--ink); }
.in.narrow { width: 110px; }
.bar { display: flex; gap: 8px; margin-top: 8px; align-items: center; }
.btn { border: 1px solid var(--brand); background: var(--brand); color: var(--card); border-radius: 8px; padding: 5px 14px; font-size: 13px; font-family: inherit; cursor: pointer; }
.btn.ghost { background: var(--card); color: var(--brand); }
.btn:disabled { opacity: .5; cursor: default; }
.err { color: var(--bad); font-size: 13px; margin: 0 0 8px; }
.warn { color: var(--warn-text); background: var(--warn-soft); border-radius: 8px; padding: 6px 10px; font-size: 13px; margin: 4px 0; }
.muted { color: var(--muted); font-size: 12.5px; }
.st.ok { color: var(--good); }
.st.bad { color: var(--bad); }
.tag { font-size: 12px; border-radius: 6px; padding: 1px 8px; }
.tag.warn { color: var(--warn-text); background: var(--warn-soft); }
.tag.bad { color: var(--bad); background: var(--bad-soft); }
.funnel { border: 1px solid var(--line); border-radius: 8px; padding: 6px 10px; margin: 6px 0; font-size: 13px; }
.funnel.stale { opacity: .5; }
.funnel.stale .num { cursor: default; text-decoration: none; color: inherit; }
.num:disabled { cursor: default; text-decoration: none; color: inherit; }
.fr { display: flex; gap: 10px; align-items: center; flex-wrap: wrap; padding: 2px 0; }
.fr > span:first-child { min-width: 150px; color: var(--ink-soft); }
.fr.sub > span:first-child { padding-left: 12px; }
.fr.tot { border-top: 1px solid var(--line); margin-top: 2px; padding-top: 4px; font-weight: 700; }
.num { font-family: var(--disp); font-size: 13px; border: 0; background: none; color: var(--brand); cursor: pointer; padding: 0; text-decoration: underline; }
.num.badn { color: var(--bad); }
.fold { margin: 6px 0; font-size: 13px; }
.fold > summary { cursor: pointer; color: var(--ink-soft); font-weight: 700; padding: 4px 0; }
.lnk { font-size: 12px; font-weight: 400; color: var(--brand); }
</style>
