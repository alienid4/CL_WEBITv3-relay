<script setup lang="ts">
// 主機頁「事故檢查報告」（2026-12-05，AIX 先）：同仁在主機上跑獨立工具 aix_check.ksh，把 .json 上傳到這裡看。
// 戰情室不連線、不在主機放任何東西；判讀用釘版的同一份規則（lib/aixJudge.js），不另寫一套。
// 一行結論 → 注意事項 → 燈號卡（可點篩選）→ 判讀表（可排序、項次、匯出）→ 誰在用 CPU → 查不到的項目。只給管理員。
// 2.097.0：加 Linux 版（lib/linuxJudge.js，來源 AI_note/tools/linux_check/judge.js）；依報告的 schema 選規則，輸出結構兩份一樣
import { judge as judgeAix, RULES as RULES_AIX } from '~/lib/aixJudge.js'
import { judge as judgeLinux, RULES as RULES_LINUX } from '~/lib/linuxJudge.js'

const props = defineProps<{ mkey: string; name?: string; os?: 'AIX' | 'LNX' }>()
const isLinux = (r: any) => String(r?.schema ?? r?.schema_name ?? '').startsWith('linux_check/')
const RULES = computed(() => (cur.value ? isLinux(cur.value.report ?? cur.value) : props.os === 'LNX') ? RULES_LINUX : RULES_AIX)
const tool = computed(() => props.os === 'LNX'
  ? { cmd: 'bash linux_check.sh -s 開始 -e 結束', file: 'linux_check' } : { cmd: 'ksh aix_check.ksh -s 開始 -e 結束', file: 'aix_check' })
const { apiFetch } = useApi()
const { showToast } = useToast()
const list = ref<any[] | null>(null)
const keepDays = ref<number | null>(null)
const err = ref('')
const cur = ref<any>(null)
const res = ref<any>(null)
const busy = ref(false)
const lv = ref('')
const fileEl = ref<HTMLInputElement | null>(null)

const LV: Record<string, { t: string; tone: string }> = {
  red: { t: '紅：影響營運', tone: 'bad' }, yellow: { t: '黃：要處理', tone: 'warn' }, blue: { t: '提醒', tone: '' },
  gray: { t: '查不到', tone: 'dim' }, green: { t: '沒看到異常', tone: 'good' },
}
// 表格燈號標籤用共用表格現有的顏色（紅＝bad、黃＝test 的黃底、查不到＝none 灰、正常＝dr 淡綠）
const TAG: Record<string, string> = { red: 'bad', yellow: 'test', gray: 'none', green: 'dr' }
const MAX_MB = 20
let seq = 0
const ORDER = ['red', 'yellow', 'blue', 'gray', 'green']

async function loadList(pick?: number) {
  err.value = ''
  const my = ++seq
  try {
    const r = await apiFetch<any>('/api/v2/incident-report/list', { query: { machine_key: props.mkey } })
    if (my !== seq) return
    list.value = r.items ?? []; keepDays.value = r.keep_days ?? null
    const id = pick ?? list.value?.[0]?.id
    if (id) await open(id); else { cur.value = null; res.value = null }
  } catch (e: any) { err.value = `事故檢查報告讀取失敗：${e?.data?.detail ?? e?.message ?? '未知錯誤'}` }
}
async function open(id: number) {
  const my = ++seq
  err.value = ''
  try {
    const r = await apiFetch<any>(`/api/v2/incident-report/${id}`)
    if (my !== seq) return                 // 換主機或連點別份時，慢回來的舊結果不蓋掉畫面
    cur.value = r; lv.value = ''
    try { res.value = (isLinux(r.report) ? judgeLinux : judgeAix)(r.report) } catch (e: any) { res.value = null; err.value = `這份報告判讀失敗（格式可能比規則新）：${e?.message ?? e}` }
  } catch (e: any) { showToast(`讀不到這份報告：${e?.data?.detail ?? e?.message ?? '未知錯誤'}`, 'error') }
}
async function remove() {
  if (!cur.value || !confirm(`刪除這份報告（${when(cur.value)}，${cur.value.uploaded_by} 上傳）？\n刪了不能復原，會留刪除紀錄。`)) return
  try {
    await apiFetch(`/api/v2/incident-report/${cur.value.id}`, { method: 'DELETE' })
    showToast('已刪除', 'success')
    await loadList()
  } catch (e: any) { showToast(`刪除失敗：${e?.data?.detail ?? e?.message ?? '未知錯誤'}`, 'error') }
}
async function upload(ev: Event) {
  const f = (ev.target as HTMLInputElement).files?.[0]
  if (!f) return
  const reset = () => { if (fileEl.value) fileEl.value.value = '' }
  if (f.size > MAX_MB * 1024 * 1024) { showToast(`檔案太大（上限 ${MAX_MB}MB）`, 'error'); reset(); return }
  // 上傳前先看報告裡的主機名，跟這台對不上就先確認（檢核 3：傳錯台）
  try {
    const head = JSON.parse((await f.text()).replace(/^\uFEFF/, ''))
    if (head?.host && props.name && short(head.host) !== short(props.name)
        && !confirm(`這份報告是 ${head.host} 的，這台是 ${props.name}。\n確定要掛在這台嗎？`)) { reset(); return }
  } catch { /* 讀不出 JSON：交給後端回清楚的原因，這裡不另外擋 */ }
  busy.value = true
  try {
    const fd = new FormData(); fd.append('machine_key', props.mkey); fd.append('file', f)
    const r = await apiFetch<any>('/api/v2/incident-report/upload', { method: 'POST', body: fd })
    showToast(`已上傳：${r.items} 支指令${r.masked ? `，遮掉 ${r.masked} 處密碼／權杖` : ''}`, 'success')
    await loadList(r.id)
  } catch (e: any) { showToast(`上傳失敗：${e?.data?.detail ?? e?.message ?? '未知錯誤'}`, 'error') } finally {
    busy.value = false; reset()
  }
}
onMounted(() => loadList())
watch(() => props.mkey, () => loadList())

const checks = computed(() => (res.value?.checks ?? []) as any[])
const counts = computed(() => Object.fromEntries(ORDER.map(k => [k, checks.value.filter(c => c.level === k).length])))
// 紅燈排最上面；項次照這個順序先編好再篩選，點燈號卡篩選後同一項仍是同一個號碼
const rank = (l: string) => { const i = ORDER.indexOf(l); return i < 0 ? ORDER.length : i }   // 不認得的燈號排最後
const allRows = computed(() => [...checks.value].sort((a, b) => rank(a.level) - rank(b.level))
  .map((c, i) => ({ ...c, __no: i + 1, lv_t: LV[c.level]?.t ?? c.level })))
const rows = computed(() => allRows.value.filter(c => !lv.value || c.level === lv.value))
const cols = [
  { k: 'lv_t', label: '燈號', tone: (r: any) => TAG[r.level] ?? '' },
  { k: 'area', label: '分區' },
  { k: 'name', label: '項目' },
  { k: 'value', label: '看到什麼', brief: (r: any) => String(r.value).slice(0, 60) },
  { k: 'rule', label: '判斷依據', brief: (r: any) => String(r.rule ?? '').slice(0, 30) },
]
const top = computed(() => (res.value?.top ?? []).slice(0, 10).map((x: any) => ({ ...x, used_t: `${x.used} 秒${x.isNew ? '（新程式）' : ''}` })))
const topCols = [{ k: 'pid', label: 'PID', mono: true }, { k: 'user', label: '帳號' }, { k: 'used_t', label: '取樣期間用掉的 CPU', mono: true }, { k: 'cmd', label: '程式', brief: (r: any) => String(r.cmd).slice(0, 50) }]
const blind = computed(() => (res.value?.blind ?? []) as any[])
const blindCols = [{ k: 'id', label: '項目', mono: true }, { k: 'why', label: '為什麼看不到' }, { k: 'cmd', label: '指令', mono: true }]
const short = (s: any) => String(s ?? '').toLowerCase().split('.')[0].trim()
const ruleDiff = computed(() => !!cur.value?.rule_version && cur.value.rule_version !== RULES.value.version)
const grayMany = computed(() => checks.value.length > 0 && (counts.value.gray ?? 0) * 3 >= checks.value.length)
const hostDiff = computed(() => !!cur.value?.host && !!props.name && short(cur.value.host) !== short(props.name))
const when = (r: any) => (r?.incident_date ? `${r.incident_date.slice(0, 4)}/${r.incident_date.slice(4, 6)}/${r.incident_date.slice(6, 8)} ${r.incident_start || ''}${r.incident_end ? '～' + r.incident_end : ''}` : '沒填事故時段')
const headline = computed(() => {
  if (!res.value) return ''
  const c = counts.value
  const bad = [c.red && `紅 ${c.red} 項`, c.yellow && `黃 ${c.yellow} 項`].filter(Boolean).join('・')
  return `${bad || '沒有紅黃燈'}${c.gray ? `・查不到 ${c.gray} 項（不代表沒事）` : ''}`
})
</script>

<template>
  <section class="ir" data-testid="incident-report">
    <div class="hd"><b>事故檢查報告</b>
      <span v-if="cur" class="muted">事故時段 {{ when(cur) }}・{{ cur.uploaded_by }} 上傳於 {{ String(cur.uploaded_at).slice(5, 16) }}</span>
      <span class="sp" />
      <label class="btn" :class="{ dis: busy }">{{ busy ? '上傳中…' : '上傳報告（.json）' }}<input ref="fileEl" type="file" accept=".json,application/json" hidden :disabled="busy" @change="upload"></label>
      <InfoNote>在這台主機上執行 <code>{{ tool.cmd }}</code>（建議用 root，資料比較完整），把產出資料夾裡的 <code>{{ tool.file }}_….json</code> 傳上來。
        戰情室不連線、不在主機放任何東西；判讀用跟工具同一份規則（{{ RULES.version }}），不用 AI。上傳時會遮掉指令裡的密碼與權杖；保存 {{ keepDays ?? '—' }} 天後自動刪除。只有管理員看得到。</InfoNote>
    </div>
    <p v-if="err" class="err">{{ err }}</p>
    <p v-else-if="list && !list.length" class="muted">這台還沒有事故檢查報告。</p>
    <template v-if="cur && res">
      <p class="concl" data-testid="ir-concl">{{ headline }}</p>
      <ul class="warns">
        <li v-if="cur.is_root === 0">這份不是用 root 跑的（{{ cur.run_user || '一般帳號' }}）：錯誤紀錄、磁碟群組等可能看不到，灰燈不代表沒事</li>
        <li v-if="res.late">收集時間比事故結束晚 {{ res.lateMin }} 分鐘：除了讀錄製檔的項目，其他只代表收集當下</li>
        <li v-if="hostDiff">報告裡的主機名是 {{ cur.host }}，這台是 {{ name }}：請確認沒有傳錯台</li>
        <li v-if="grayMany">查不到的項目超過三分之一：資料不完整，不能據此排除異常</li>
        <li v-if="ruleDiff">報告是用規則 {{ cur.rule_version }} 產的，這裡用 {{ RULES.version }} 判讀：燈號可能跟主機上看到的不一樣</li>
        <li v-if="cur.masked_n">上傳時遮掉了 {{ cur.masked_n }} 處密碼／權杖</li>
      </ul>
      <div class="cards">
        <button v-for="k in ORDER" :key="k" type="button" class="kc" :class="[LV[k].tone, { on: lv === k }]" :data-testid="`ir-k-${k}`" @click="lv = lv === k ? '' : k">
          <b>{{ counts[k] }}</b><span>{{ LV[k].t }}</span></button>
      </div>
      <V2Table :rows="rows" :cols="cols" prefix="A" :export-name="`事故檢查_${cur.host || name || ''}`" empty="這個燈號沒有項目" />
      <details v-if="top.length" class="more"><summary>誰在用 CPU（前 {{ top.length }} 名）</summary>
        <V2Table :rows="top" :cols="topCols" prefix="P" :export-name="`事故檢查_CPU_${cur.host || ''}`" /></details>
      <details v-if="blind.length" class="more"><summary>查不到的項目 {{ blind.length }} 項</summary>
        <V2Table :rows="blind" :cols="blindCols" prefix="B" :export-name="`事故檢查_查不到_${cur.host || ''}`" /></details>
      <p class="del"><button type="button" class="lnk" @click="remove">刪除這份報告</button></p>
      <details v-if="list && list.length > 1" class="more"><summary>過去的報告 {{ list.length }} 份</summary>
        <div v-for="(r, i) in list" :key="r.id" class="hist"><span class="mono">{{ i + 1 }}</span>
          <a href="#" :class="{ curr: r.id === cur.id }" @click.prevent="open(r.id)">{{ when(r) }}</a>
          <span class="muted">{{ r.uploaded_by }}・{{ String(r.uploaded_at).slice(5, 16) }}・工具 v{{ r.tool_version }}{{ r.is_root === 0 ? '・非 root' : '' }}</span></div>
      </details>
    </template>
  </section>
</template>

<style scoped>
.ir { background: var(--card); border: 1px solid var(--border); border-radius: var(--radius); padding: 12px 16px; display: flex; flex-direction: column; gap: 8px; }
.hd { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; }
.sp { flex: 1; }
.muted { color: var(--ink-aux); font-size: 13px; }
.err { color: var(--bad); margin: 0; }
.concl { margin: 0; font-size: 16px; font-weight: 600; }
.warns { margin: 0; padding-left: 18px; color: var(--warn-text); font-size: 13px; }
.warns:empty { display: none; }
.btn { font: inherit; font-size: 13px; padding: 5px 12px; border-radius: 8px; border: 1px solid var(--brand); color: var(--brand-dark); background: var(--card); cursor: pointer; }
.btn.dis { opacity: .6; cursor: default; }
.cards { display: flex; gap: 8px; flex-wrap: wrap; }
.kc { font-family: inherit; display: flex; flex-direction: column; gap: 2px; min-width: 110px; padding: 8px 12px; border: 1px solid var(--border); border-radius: 10px; background: var(--card); color: var(--ink); cursor: pointer; text-align: left; }
.kc b { font-family: var(--disp); font-size: 20px; } .kc span { font-size: 12px; color: var(--ink-aux); }
.kc.bad b { color: var(--bad); } .kc.warn b { color: var(--warn-text); } .kc.good b { color: var(--good); } .kc.dim b { color: var(--muted); }
.kc.on { border-color: var(--brand); background: var(--mint); }
.more summary { cursor: pointer; font-size: 13px; color: var(--ink-soft); }
.hist { display: flex; gap: 10px; font-size: 13px; padding: 3px 0; }
.hist .curr { font-weight: 700; }
.mono { font-family: var(--disp); }
.del { margin: 0; text-align: right; }
.lnk { font: inherit; font-size: 12px; color: var(--ink-aux); background: none; border: 0; cursor: pointer; text-decoration: underline; }
</style>
