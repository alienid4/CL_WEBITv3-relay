<script setup lang="ts">
// 主機履歷「CPU 分析／磁碟空間」結果卡（2.071.0 第一期；2.072.0 起頁首獨立按鈕）。這裡畫結果、目錄清理候選與過去分析。
// 一行判讀 → 數字卡（可點篩選）→ 表格（可排序、項次、匯出）→ 複製給群組。判讀門檻放在「依據」的註裡。
// 換主機時清空並作廢還在飛的請求（Antigravity C9）；盤中確認按取消不報錯（C22）。
const props = defineProps<{ ips: string[]; name?: string }>()
const { apiFetch } = useApi()
const { guardedFetch } = useGuardedFetch()
const { showToast } = useToast()
const ip = ref<string>(props.ips[0] ?? '')
const res = ref<any>(null)
const busy = ref('')
const hist = ref<any[] | null>(null)
const showHist = ref(false)
const filter = ref('')
let seq = 0
const showZ = ref(false)
const du = ref<any>(null)
const duBusy = ref('')
const KIND: Record<string, string> = { cpu: 'CPU 分析', fs: '磁碟空間', du: '查占用' }
watch(() => props.ips.join(','), () => { ip.value = props.ips[0] ?? ''; reset() })
watch(ip, () => reset())
function reset() { seq++; stopHk(); du.value = null; duBusy.value = ''; showZ.value = false; res.value = null; hist.value = null; showHist.value = false; filter.value = ''; busy.value = '' }
const tgt = () => `${props.name ? `${props.name}（${ip.value}）` : ip.value}`

async function run(kind: 'cpu' | 'fs') {
  if (!ip.value) { showToast('此主機沒有 IP，無法分析', 'warn'); return }
  if (busy.value) return
  const my = ++seq
  const target = ip.value
  busy.value = kind
  try {
    const r = await apiFetch<any>('/api/v2/host-diag/run', { method: 'POST', body: { ip: target, kind }, quietTarget: `${tgt()}・${KIND[kind]}` })
    if (my !== seq || target !== ip.value) return
    res.value = r; filter.value = ''; showZ.value = false
    if (showHist.value) loadHist()
  } catch (e: any) {
    if (my !== seq) return
    // 2.075.0（168.13 驗收 R6WTZ：按取消後看到新快照）：取消要明講「沒有執行」，人才分得出畫面上那筆是不是這次的
    if (e?.cancelled) { showToast(`${KIND[kind]}已取消，沒有執行${res.value ? '（畫面上是先前的結果）' : ''}`, 'info'); return }
    const d = e?.data?.detail
    if (d && typeof d === 'object' && d.latest_id) { showToast(d.message, 'warn'); openHist(d.latest_id); return }
    showToast(`${KIND[kind]}：${typeof d === 'string' ? d : d?.message ?? e?.message ?? '未知錯誤'}`, 'error')
  } finally { if (my === seq) busy.value = '' }
}
async function loadHist() {
  if (!ip.value) return
  const my = seq
  try { const r = (await apiFetch<any>('/api/v2/host-diag/history', { query: { ip: ip.value } })).items; if (my === seq) hist.value = r } catch (e: any) { if (my === seq) { hist.value = []; showToast(`讀不到過去分析：${e?.data?.detail ?? e?.message ?? ''}`, 'error') } }
}
async function openHist(id: number) {
  const my = seq
  try { const r = await apiFetch<any>(`/api/v2/host-diag/${id}`, { query: { ip: ip.value } }); if (my === seq) { if (r.kind === 'du') { du.value = r } else { res.value = r; filter.value = ''; showZ.value = false; du.value = null } } } catch (e: any) { showToast(`讀不到這筆：${e?.data?.detail ?? e?.message ?? ''}`, 'error') }
}
function openHistory() { showHist.value = true; loadHist() }
async function copyDu() {
  const t = du.value?.copy_text
  if (!t) return
  try { await navigator.clipboard.writeText(t); showToast('已複製，可以貼到群組', 'success') } catch { showToast('瀏覽器不允許複製', 'warn') }
}
async function copy() {
  const t = res.value?.copy_text
  if (!t) return
  try { await navigator.clipboard.writeText(t); showToast(res.value.historical ? '已複製（這是歷史快照，貼之前請確認）' : '已複製，可以貼到群組', 'success') } catch { showToast('瀏覽器不允許複製，請在下方文字框手動選取', 'warn') }
}
defineExpose({ run, busy, openHistory })

// 查占用（2.073.0）：磁碟結果每個掛載點一顆「查占用」，看那一顆第一、二層目錄大小。
// 盤中（使用者 12-01：「盤中可以執行但需要寫理由」）先寫理由，送出＝確認（帶 confirm_in_window，不再另外問 Y）；理由跟分析紀錄存在一起。
function closeDu() { du.value = null }
async function runDu(mount: string) {
  if (!ip.value || duBusy.value) return
  duBusy.value = mount                          // 一進來就鎖（連點、等狀態時不會重複跳框）
  const my = seq
  const target = ip.value
  try {
    let reason: string | null = null
    let qs: any = null
    try { qs = await apiFetch<any>('/api/quiet-window') } catch { qs = null }
    if (my !== seq || target !== ip.value) return
    const inWin = qs ? !!qs.in_quiet_window : true          // 讀不到狀態就當盤中（寧可多問）
    if (inWin) {
      reason = window.prompt(`現在是盤中。\n要對 ${tgt()} 的 ${mount} 查占用（唯讀，最低優先權，最多 30 秒，主機忙會自動不跑）。\n\n請寫理由（至少 4 個字，會留稽核紀錄；送出即確認）：`, '')
      if (my !== seq || target !== ip.value || reason === null) return
      if (reason.trim().length < 4) { showToast('理由至少 4 個字，這次沒有執行', 'warn'); return }
    }
    const r = await apiFetch<any>('/api/v2/host-diag/run', {
      method: 'POST', body: { ip: target, kind: 'du', mount, reason: reason?.trim() || null },
      query: inWin ? { confirm_in_window: true } : undefined, quietTarget: `${tgt()}・查占用 ${mount}`,
    })
    if (my !== seq || target !== ip.value) return
    du.value = r
    if (showHist.value) loadHist()
  } catch (e: any) {
    if (e?.cancelled || my !== seq) return
    const d = e?.data?.detail
    if (d && typeof d === 'object' && d.latest_id) { showToast(d.message, 'warn'); openHist(d.latest_id); return }
    showToast(`查占用：${typeof d === 'string' ? d : d?.message ?? e?.message ?? '未知錯誤'}`, 'error')
  } finally { if (my === seq) duBusy.value = '' }
}
const duRows = computed(() => (du.value?.rows ?? []).map((r: any) => ({
  ...r, __no: r.rank, look: r.first_look ? '優先看' : '', note: r.keep || '',
})))
const canDu = computed(() => res.value?.kind === 'fs' && res.value?.ok && !res.value?.historical && ['linux', 'windows', 'aix'].includes(res.value?.platform))

// 目錄清理候選（2.072.0）：磁碟空間結果出來就讀這台最近一次掃描；按「掃描這台」排進 1.3 的佇列，排隊／掃描中每 10 秒重讀。
// 計時器：換主機、關掉結果、離開頁面一律停（Antigravity 程式 10）；回來的請求若已換主機就丟掉（程式 23）。
const hk = ref<any>(null)
const hkErr = ref('')
const hkBusy = ref(false)
const hkLoading = ref(false)
let hkTimer: ReturnType<typeof setTimeout> | null = null
let alive = true
function stopHk() { if (hkTimer) { clearTimeout(hkTimer); hkTimer = null } }
const hkActive = computed(() => ['queued', 'running'].includes(hk.value?.scan?.status))
async function loadHk(pollAnyway = false) {
  if (!ip.value || !alive) return
  const my = seq
  stopHk()
  hkLoading.value = !hk.value
  try {
    const r = await apiFetch<any>('/api/housekeeping/host', { query: { ip: ip.value } })
    if (my !== seq || !alive) return
    hk.value = r; hkErr.value = ''
  } catch (e: any) { if (my === seq) hkErr.value = `目錄清理讀取失敗：${e?.data?.detail ?? e?.message ?? '未知錯誤'}` } finally { if (my === seq) hkLoading.value = false }
  if (my === seq && alive && (hkActive.value || pollAnyway)) hkTimer = setTimeout(() => loadHk(), 10000)
}
async function hkScan() {
  if (!hk.value?.serial || hkBusy.value) return
  const my = seq
  const target = ip.value
  hkBusy.value = true
  try {
    await guardedFetch('/api/housekeeping/scan', { method: 'POST', body: { serials: [hk.value.serial] }, quietTarget: `${tgt()}・目錄清理掃描` })
    if (my !== seq || target !== ip.value) return
    showToast('已排進目錄清理掃描，一台約幾分鐘，完成會自動顯示', 'success')
    await loadHk(true)                 // 剛排進去、讀取剛好失敗時也要繼續重讀
  } catch (e: any) {
    if (!e?.cancelled && my === seq) showToast(`目錄清理：${e?.data?.detail ?? e?.message ?? '未知錯誤'}`, 'error')
  } finally { hkBusy.value = false }
}
watch(() => (res.value?.kind === 'fs' && res.value?.ok ? `${res.value.id}` : ''), (v) => { stopHk(); hk.value = null; hkErr.value = ''; if (v) loadHk() })
onBeforeUnmount(() => { alive = false; seq++; stopHk() })
const hkAgeDays = computed(() => {
  const t = hk.value?.good?.finished_at || hk.value?.scan?.finished_at
  if (!t) return null
  const d = (Date.now() - new Date(String(t).replace(' ', 'T')).getTime()) / 86400000
  return Number.isFinite(d) ? Math.floor(d) : null
})
const hkShown = computed(() => hk.value?.good ?? hk.value?.scan)
// 這次磁碟分析中「需處理以上」的掛載點，上次掃描沒涵蓋的要講（設計 18：舊掃描當時沒達門檻、今天爆了）
const uncovered = computed(() => {
  if (!hk.value?.scan || !res.value?.mounts) return []
  const scanned = new Set((hk.value.fs ?? []).map((f: any) => f.mount))
  return res.value.mounts.filter((m: any) => ['第一級', '需處理', '唯讀重掛'].includes(m.level) && !scanned.has(m.mount)).map((m: any) => m.mount)
})
const emptyFs = computed(() => (hk.value?.fs ?? []).filter((f: any) => !f.n))
const hkRows = computed(() => (hk.value?.rows ?? []).map((r: any, i: number) => ({
  ...r, __no: i + 1, why: (r.reasons ?? []).join('、'), look: r.first_look ? '優先看' : '',
  note: [r.keep, ...(r.flags ?? [])].filter(Boolean).join('；'),
  big: r.biggest ? `${r.biggest.kind === 'file' ? '檔案' : '目錄'} ${r.biggest.path}（${r.biggest.size}）` : '—',
})))

const num = (v: any) => (v == null ? '不適用' : `${v}%`)
const dash = (v: any, f: (x: any) => string = String) => (v == null || v === '' ? '—' : f(v))
const zRows = computed(() => (res.value?.zombies ?? []).map((z: any) => ({ ...z, __no: z.rank })))
const groupRows = computed(() => (res.value?.groups ?? []).map((g: any) => ({ ...g, __no: g.rank })))
const procRows = computed(() => (res.value?.procs ?? []).map((p: any) => ({ ...p, __no: p.rank })))
const LEVELS = [{ k: '唯讀重掛', c: 'lv-ro' }, { k: '第一級', c: 'lv-first' }, { k: '需處理', c: 'lv-handle' }, { k: '已知例外', c: 'lv-ex' }, { k: '正常', c: 'lv-ok' }]
const fsCount = computed(() => Object.fromEntries(LEVELS.map(l => [l.k, (res.value?.mounts ?? []).filter((m: any) => m.level === l.k).length])))
const fsRows = computed(() => (res.value?.mounts ?? []).filter((m: any) => !filter.value || m.level === filter.value).map((m: any) => ({ ...m, __no: m.rank })))
const tone = (r: any) => (r.level === '第一級' || r.level === '唯讀重掛' ? 'bad' : r.level === '需處理' ? 'dr' : '')
const histRows = computed(() => (hist.value ?? []).map((h: any, i: number) => ({ ...h, __no: i + 1, st: ({ ok: '完成', partial: '部分', failed: '連不上', not_probed: '沒去連（我們的設定）', error: '程式出錯', running: '執行中', interrupted: '中斷' } as Record<string, string>)[h.status] ?? h.status })))
const ourSide = computed(() => res.value && (res.value.status === 'not_probed' || res.value.status === 'error'))
</script>

<template>
  <div class="dg-wrap">
    <div v-if="ips.length > 1" class="ipsel">
      <span class="sub">分析目標</span>
      <select v-model="ip"><option v-for="x in ips" :key="x" :value="x">{{ x }}</option></select>
      <InfoNote>這台登記了多個 IP，分析會連到選的這一個；1.5 每日的值會比對同一台的全部 IP。</InfoNote>
    </div>
    <div v-if="res || busy || showHist || du || duBusy" class="dg">
      <p v-if="busy" class="muted">{{ KIND[busy] }}中…（約 3～5 秒）</p>
      <div v-if="du || duBusy" class="hk du" data-test="du-section">
        <p v-if="duBusy" class="muted">查 {{ duBusy }} 中…（最多約 30 秒）</p>
        <template v-if="du">
          <div class="hd">
            <b>{{ du.mount }} 占用明細（第一、二層目錄）</b>
            <span class="sub">{{ String(du.started_at).slice(0, 16) }}<template v-if="du.historical">・歷史結果</template><template v-if="du.by">・{{ du.by }}</template><template v-if="du.account">・帳號 {{ du.account }}</template><template v-if="du.market_confirmed">・盤中執行</template><template v-if="du.reason">・理由：{{ du.reason }}</template></span>
            <span class="sp" />
            <button v-if="du.copy_text" type="button" class="btn" @click="copyDu">複製給群組</button>
            <button type="button" class="lb" @click="closeDu">關閉</button>
            <InfoNote>只看這一顆磁碟的第一、二層目錄（第二層的大小已算在第一層裡）；用收集帳號，沒權限的目錄看不到（數字是下限）；不涵蓋已刪除但程式還開著的檔案。
              core dump、log、tmp 標「優先看」；路徑含 audit、backup、archive、history 的另標「可能涉及稽核或法遵留存」。處理方式請資料擁有者判斷。</InfoNote>
          </div>
          <p class="vd">{{ du.verdict_text }}</p>
          <p v-if="du.status === 'not_probed' || du.status === 'error'" class="warn">這是系統這邊的問題，不是那台主機的狀態，不要通報 AP</p>
          <p class="adv">{{ du.advice }}</p>
          <p v-for="f in (du.flags || [])" :key="f" class="warn">{{ f }}</p>
          <V2Table v-if="duRows.length" :rows="duRows" prefix="U" empty="沒有子目錄"
                   :export-name="`查占用_${du.ip}`" :cols="[{ k: 'path', label: '目錄' }, { k: 'depth', label: '層', mono: true }, { k: 'gb', label: 'GB', mono: true }, { k: 'pct', label: '占已用 %', mono: true, text: (r: any) => dash(r.pct) }, { k: 'type', label: '類型' }, { k: 'look', label: '優先看', text: (r: any) => dash(r.look) }, { k: 'note', label: '注意', text: (r: any) => dash(r.note) }]" />
          <details v-if="du.copy_text" class="raw"><summary>要複製的文字</summary><textarea readonly :value="du.copy_text" rows="8" /></details>
        </template>
      </div>
      <!-- 2.072.0 使用者 12-01：「DISK 要分析到哪個目錄或是檔案是可以建議先處理的」→ 接 1.3 目錄清理（唯讀、忙就退出、盤中不掃），候選依優先看排序 -->
      <template v-if="res">
        <div class="hd">
          <b>{{ res.kind_label }}</b>
          <span class="sub">{{ String(res.started_at).slice(0, 16) }}・{{ res.historical ? '歷史快照' : '此刻快照' }}・{{ res.ip }}<template v-if="res.by">・{{ res.by }}</template></span>
          <span v-if="res.historical" class="hist">歷史結果</span>
          <span class="sp" />
          <button v-if="res.copy_text" type="button" class="btn" :class="{ pri: !res.historical }" @click="copy">複製給群組</button>
          <button type="button" class="lb" @click="openHistory">過去分析</button>
          <button type="button" class="lb" @click="stopHk(); res = null; showHist = false; showZ = false">關閉</button>
        </div>
        <p class="vd" :class="`v-${res.verdict}`">{{ res.verdict_text }}</p>
        <p class="adv">{{ res.advice }}
          <span v-if="ourSide" class="warn">・這是系統這邊的問題，不是那台主機的狀態，不要通報 AP</span>
          <InfoNote v-if="res.kind === 'cpu' && res.rules">依據（依序判斷）：被搶（steal）≥ {{ res.rules.steal_pct }}% → 虛擬化主機搶 CPU；
            等磁碟 ≥ {{ res.rules.iowait_pct }}% → 等磁碟（程式＋系統也 ≥ {{ res.rules.busy_pct }}% 時為「運算＋等磁碟」；整機不忙時等磁碟 ≥ {{ res.rules.iowait_idle_pct }}% 也算）；
            找不到常駐程式的用量 ≥ 已用的 {{ Math.round(res.rules.unattrib_share * 100) }}% → 未能歸屬；
            程式＋系統 &lt; {{ res.rules.busy_pct }}% → 不忙（但單一程式用了 {{ res.rules.core_full }}～{{ res.rules.core_single_max }} 顆核心時為單核滿載、1 分鐘負載 ÷ 核數 ≥ {{ res.rules.load_per_cpu }} 時為排隊）；
            系統時間 ≥ {{ res.rules.sys_pct }}% → 核心（某支程式的系統時間占一半以上時指名它）；同名同帳號的程式合計 ≥ 已用的 {{ Math.round(res.rules.single_share * 100) }}% → 指名；其餘 → 多程式。
            前後兩段差 ≥ {{ res.rules.swing_pp }} 個百分點時加註波動。百分比以整機為分母（{{ res.ncpu }} 核），取樣約 {{ res.window_sec }} 秒，{{ res.precision }}。<template v-if="res.note">{{ res.note }}。</template></InfoNote>
          <InfoNote v-else-if="res.kind === 'fs' && res.rules">依據：跟 1.5 每日檢查硬碟同一套——需處理 ≥ {{ res.rules.list }}%、第一級 ≥ {{ res.rules.th }}%{{ res.rules.single ? '（這台有單台例外門檻）' : '' }}；
            inode（檔案數）用同樣門檻；已知例外照套，但使用率 ≥ {{ res.rules.floor }}% 例外不算；被系統改成唯讀的列最上面。
            「1.5 最近」是 WhatsUp 最近一批的值。Linux 的 df 扣掉系統保留空間，可能比監控高幾個百分點。</InfoNote>
        </p>

        <template v-if="res.kind === 'cpu' && res.ok">
          <div class="cards">
            <div class="cd"><i>程式＋系統</i><b>{{ num(res.busy_pct) }}</b></div>
            <div class="cd"><i>程式</i><b>{{ num(res.user_pct) }}</b></div>
            <div class="cd"><i>系統</i><b>{{ num(res.sys_pct) }}</b></div>
            <div class="cd"><i>等磁碟</i><b>{{ num(res.iowait_pct) }}</b></div>
            <div class="cd"><i>被搶（steal）</i><b>{{ num(res.steal_pct) }}</b></div>
            <div v-if="res.unattributed_pct != null" class="cd"><i>未能歸屬</i><b>{{ num(res.unattributed_pct) }}</b></div>
            <div class="cd"><i>負載（1／5／15 分）</i><b>{{ res.load ? res.load.map((x: number) => Number(x).toFixed(2)).join('／') : (res.platform === 'linux' ? '讀不到' : '不適用') }}</b></div>
            <div class="cd"><i>核數</i><b>{{ res.ncpu }}<small v-if="res.pc != null">・用掉 {{ res.pc }} 實體核</small></b></div>
            <button v-if="res.zombie_count != null" type="button" class="cd" :class="{ on: showZ, 'lv-handle': res.zombie_count > 0 }" data-test="zombie-card" @click="showZ = !showZ"><i>殭屍行程</i><b>{{ res.zombie_count }}</b></button>
          </div>
          <p v-if="res.self_excluded" class="muted">已排除本次分析自己的連線<template v-if="res.self_pct">（自用 {{ res.self_pct }}%，已從整機扣掉）</template></p>
          <p v-if="res.hidepid" class="muted">這台限制看別人的行程（hidepid），殭屍行程數看不完整，不顯示</p>
          <div v-if="showZ" class="hl">
            <b>殭屍行程</b><span class="sub">程式已結束、母程式沒收；不吃 CPU，但數量一直增加代表母程式有問題（{{ (res.zombie_count ?? 0) > (res.zombies?.length ?? 0) ? `共 ${res.zombie_count} 個，列前 ${res.zombies.length} 個` : '' }}）</span>
            <V2Table :rows="zRows" prefix="Z" empty="沒有殭屍行程"
                     :cols="[{ k: 'pid', label: 'PID', mono: true }, { k: 'name', label: '程式' }, { k: 'user', label: '帳號', text: (r: any) => dash(r.user) }, { k: 'ppid', label: '母程式 PID', mono: true }, { k: 'parent', label: '母程式', text: (r: any) => dash(r.parent) }]" />
          </div>
          <h4 class="h4">依程式合計</h4>
          <V2Table :rows="groupRows" prefix="G" empty="取樣期間沒有程式用到 CPU"
                   :cols="[{ k: 'name', label: '程式' }, { k: 'count', label: '行程數', mono: true }, { k: 'user', label: '帳號', text: (r: any) => dash(r.user) }, { k: 'unit', label: '服務', text: (r: any) => dash(r.unit) }, { k: 'pct', label: '此刻 %（整機）', mono: true }, { k: 'share_pct', label: '占已用 %', mono: true, text: (r: any) => dash(r.share_pct) }]" />
          <details class="raw"><summary>逐一行程（前 10）</summary>
            <V2Table :rows="procRows" prefix="P" empty="沒有"
                     :cols="[{ k: 'name', label: '程式' }, { k: 'pid', label: 'PID', mono: true }, { k: 'user', label: '帳號', text: (r: any) => dash(r.user) }, { k: 'unit', label: '服務', text: (r: any) => dash(r.unit) }, { k: 'pct', label: '此刻 %（整機）', mono: true }, { k: 'share_pct', label: '占已用 %', mono: true, text: (r: any) => dash(r.share_pct) }, { k: 'age_days', label: '已執行（天）', mono: true, text: (r: any) => dash(r.age_days) }]" />
          </details>
        </template>
        <template v-else-if="res.kind === 'fs' && res.ok">
          <div class="cards">
            <button v-for="l in LEVELS" :key="l.k" type="button" class="cd" :class="[l.c, { on: filter === l.k }]" @click="filter = filter === l.k ? '' : l.k"><i>{{ l.k }}</i><b>{{ fsCount[l.k] }}</b></button>
          </div>
          <V2Table :rows="fsRows" prefix="D" empty="沒有符合的掛載點"
                   :cols="[{ k: 'mount', label: '掛載點' }, { k: 'level', label: '判定', tone }, { k: 'use_pct', label: '此刻 %', mono: true }, { k: 'avail_gb', label: '剩餘 GB', mono: true }, { k: 'size_gb', label: '總量 GB', mono: true }, { k: 'inode_pct', label: 'inode %', mono: true, text: (r: any) => dash(r.inode_pct) }, { k: 'daily', label: '1.5 最近', text: (r: any) => (r.daily ? `${r.daily.pct}%（${String(r.daily.at || '').slice(0, 16)}）` : '資料不足') }, { k: 'exempt', label: '已知例外', text: (r: any) => (r.exempt ? r.exempt.text : '—') }, ...(canDu ? [{ k: 'du', label: '占用明細', text: () => '' }] : [])]">
            <template #cell-du="{ row }"><button type="button" class="lb" data-test="du-btn" :disabled="!!duBusy" :title="duBusy ? `正在查 ${duBusy}…` : '看這一顆第一、二層目錄的大小（唯讀，最多 30 秒）'" @click="runDu(row.mount)">{{ duBusy === row.mount ? '查詢中…' : '查占用' }}</button></template>
          </V2Table>
          <div class="hk" data-test="hk-section">
            <div class="hd">
              <b>占用在哪裡（目錄清理候選）</b>
              <span v-if="hk?.scan" class="sub">最近一次：{{ hk.scan.status_label }}・{{ String(hk.scan.finished_at || hk.scan.started_at || hk.scan.queued_at || '').slice(0, 16) }}<template v-if="hk.scan.requested_by">・{{ hk.scan.requested_by }}</template></span>
              <span class="sp" />
              <button v-if="hk?.serial && hk.can_edit" type="button" class="btn" data-test="hk-scan" :disabled="hkBusy || hk.window?.blocked || hkActive || (hk.running && !hkActive)" :title="hk.window?.blocked ? '08:30～15:00 不能掃，15:00 後才能按' : (hk.running && !hkActive) ? '其他主機正在掃描' : ''" @click="hkScan">{{ hkActive ? '掃描中…' : '掃描這台' }}</button>
              <NuxtLink to="/v2/risk?tab=hk" class="lb">1.3 目錄清理 ›</NuxtLink>
              <InfoNote>唯讀掃描（不刪、不改、不寫檔），用收集帳號，沒權限的目錄看不到（數字是下限）；只掃使用率達 {{ hk?.alert_pct ?? 80 }}% 的檔案系統；
                不涵蓋 inode（大量小檔）、已刪除但程式還開著的檔案、掛載點根目錄下的單一檔案。主機忙（負載 &gt; 7 成）會自己退出；08:30～15:00 不掃。
                依大小排序；core dump、log、tmp 標「優先看」；路徑含 audit、backup、archive、history 的另標「可能涉及稽核或法遵留存」。超過 {{ hk?.old_years ?? 2 }} 年沒動的會寫在類型。
                候選只是「占用大」，處理方式請資料擁有者判斷。</InfoNote>
            </div>
            <p v-if="res.historical" class="warn">上面是歷史快照；這裡是目錄清理「最近一次」的結果，兩者時間不同</p>
            <p v-if="hkLoading" class="muted">讀取中…</p>
            <p v-if="hkErr" class="warn">{{ hkErr }}</p>
            <p v-else-if="hk?.why" class="muted">{{ hk.why }}</p>
            <p v-else-if="hk?.hidden" class="muted">{{ hk.hidden }}</p>
            <template v-else-if="hk">
              <p v-if="!hk.scan" class="muted">這台還沒掃描過<template v-if="hk.window?.blocked">；{{ hk.window.message }}</template></p>
              <p v-else-if="hkActive" class="muted">{{ hk.scan.status_label }}，完成會自動顯示</p>
              <p v-else-if="!['ok', 'partial'].includes(hk.scan.status)" class="warn">最近一次沒完成：{{ hk.scan.note || hk.scan.status_label }}<template v-if="hk.good">；下表是 {{ String(hk.good.finished_at || '').slice(0, 16) }} 那次成功的結果</template></p>
              <p v-if="hk.running && !hkActive" class="muted">目前有其他主機在掃描（一次只掃一台），等它跑完再按</p>
              <p v-if="hk.scan && hk.window?.blocked" class="muted">{{ hk.window.message }}</p>
              <p v-if="hk.window?.blocked && canDu" class="muted" data-test="hk-du-hint">盤中要看占用：用上方磁碟表該列的「查占用」</p>
              <p v-if="hkAgeDays != null && hkAgeDays >= (hk.stale_days ?? 7)" class="warn">資料已舊：{{ hkAgeDays }} 天前的掃描，目錄大小可能已經變了</p>
              <p v-if="uncovered.length" class="warn">上次掃描沒涵蓋：{{ uncovered.join('、') }}（當時沒達 {{ hk.alert_pct }}%）</p>
              <p v-if="hkShown?.windows_text" class="muted">Windows 的結果是工具報告全文，請到 1.3 目錄清理看</p>
              <p v-for="f in emptyFs" :key="f.mount" class="warn">{{ f.mount }}（{{ f.pct }}%）：有掃描但沒列出目錄{{ f.flags.length ? `——${f.flags.join('；')}` : '（可能都是小檔或沒權限）' }}</p>
              <p v-if="hkShown && ['ok', 'partial'].includes(hkShown.status) && !hkRows.length && !emptyFs.length && !hkShown.windows_text" class="muted">{{ hkShown.note || `那次沒有檔案系統達 ${hk.alert_pct}%，沒有候選` }}</p>
              <V2Table v-if="hkRows.length" :rows="hkRows" prefix="C" empty="沒有候選"
                       :cols="[{ k: 'mount', label: '掛載點' }, { k: 'fs_pct', label: '掃描時 %', mono: true }, { k: 'path', label: '目錄' }, { k: 'kb', label: '大小', mono: true, text: (r: any) => r.size }, { k: 'big', label: '其中最大的一項' }, { k: 'why', label: '類型' }, { k: 'look', label: '優先看', text: (r: any) => dash(r.look) }, { k: 'newest', label: '最近異動', mono: true, text: (r: any) => dash(r.newest) }, { k: 'note', label: '注意', text: (r: any) => dash(r.note) }]" />
            </template>
          </div>
        </template>
        <details v-if="res.copy_text" class="raw"><summary>要複製的文字</summary><textarea readonly :value="res.copy_text" rows="8" /></details>
      </template>
      <div v-if="showHist" class="hl">
        <b>過去分析</b><span class="sub">保留 180 天</span><button type="button" class="lb" @click="showHist = false">收起</button>
        <V2Table :rows="histRows" prefix="H" empty="這台還沒有分析紀錄"
                 :cols="[{ k: 'started_at', label: '時間', mono: true }, { k: 'kind_label', label: '種類' }, { k: 'st', label: '狀態' }, { k: 'verdict_text', label: '判讀' }, { k: 'by', label: '誰按的' }, { k: 'open', label: '看結果', text: (r: any) => (r.openable ? '開啟' : '—') }]">
          <template #cell-open="{ row }"><button v-if="row.openable" type="button" class="lb" @click="openHist(row.id)">開啟</button><span v-else>—</span></template>
        </V2Table>
      </div>
    </div>
  </div>
</template>

<style scoped>
.ipsel { display: flex; align-items: center; gap: 8px; margin-bottom: 8px; font-size: 13.5px; }
.ipsel select { border: 1px solid var(--border); border-radius: 8px; padding: 4px 8px; font: inherit; background: var(--card); color: var(--ink); }
.dg { border: 1px solid var(--border); border-radius: 10px; padding: 12px; margin-bottom: 14px; background: var(--paper); }
.hd { display: flex; gap: 10px; align-items: center; flex-wrap: wrap; margin-bottom: 6px; }
.sp { flex: 1; }
.sub { font-size: 13px; color: var(--ink-aux); margin-left: 6px; }
.hist { padding: 2px 10px; border-radius: 999px; font-size: 12px; background: var(--st-stale-bg); color: var(--st-stale); }
.vd { margin: 4px 0; font-size: 16px; font-weight: 700; color: var(--ink); }
.vd.v-single, .vd.v-service, .vd.v-multi, .vd.v-kernel, .vd.v-kernel_by, .vd.v-io_wait, .vd.v-io_and_cpu, .vd.v-steal, .vd.v-single_core,
.vd.v-queue, .vd.v-unattributed, .vd.v-first, .vd.v-readonly { color: var(--st-missing); }
.vd.v-handle, .vd.v-exempt, .vd.v-unknown { color: var(--st-stale); }
.vd.v-idle, .vd.v-ok { color: var(--st-online); }
.adv { margin: 0 0 10px; font-size: 14px; color: var(--ink-soft); }
.warn { color: var(--st-stale); }
.cards { display: flex; flex-wrap: wrap; gap: 8px; margin-bottom: 10px; }
.cd { min-width: 96px; padding: 8px 12px; border: 1px solid var(--border); border-radius: 10px; background: var(--card); text-align: left; font-family: inherit; }
button.cd { cursor: pointer; }
.cd.on { border-color: var(--brand); box-shadow: 0 0 0 1px var(--brand) inset; }
.cd i { display: block; font-style: normal; font-size: 12px; color: var(--ink-aux); }
.cd b { font-family: var(--disp); font-size: 20px; color: var(--ink); }
.cd small { font-size: 12px; color: var(--ink-aux); font-weight: 400; }
.cd.lv-ro b, .cd.lv-first b { color: var(--st-missing); } .cd.lv-handle b { color: var(--st-stale); }
.h4 { margin: 6px 0; font-size: 14px; }
.btn { border: 1px solid var(--border-strong); background: var(--card); color: var(--ink); border-radius: 8px; padding: 6px 12px; font-size: 13.5px; font-family: inherit; cursor: pointer; }
.btn:disabled, .lb:disabled { opacity: .45; cursor: not-allowed; }
.btn.pri { background: var(--brand); border-color: var(--brand); color: var(--type-on, #fff); }
.lb { background: none; border: 0; padding: 0; font: inherit; font-size: 13.5px; color: var(--link); cursor: pointer; text-decoration: underline; margin-left: 6px; }
.muted { color: var(--muted); font-size: 13px; }
.raw { margin-top: 8px; font-size: 13px; color: var(--ink-aux); }
.raw textarea { width: 100%; margin-top: 6px; font: 13px/1.5 var(--disp); border: 1px solid var(--border); border-radius: 8px; padding: 8px; background: var(--card); color: var(--ink); }
.hk { margin-top: 12px; border-top: 1px solid var(--line); padding-top: 10px; }
.hl { margin-top: 12px; border-top: 1px solid var(--line); padding-top: 10px; }
</style>
