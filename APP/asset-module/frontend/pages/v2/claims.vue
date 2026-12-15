<script setup lang="ts">
// 9.5 差異認領（2.079.0）：未登錄 CIA／實測與 CIA 不符／CIA 有但近期沒看到——每列可標「是我的／不是我的／待釐清」＋負責單位＋備註。
// API：GET /api/asset-claims、PUT /api/asset-claims（批次）、GET /api/asset-claims/history?key=。認領只存在本系統，不動 CIA。
// 卡片數字＝下鑽列數（同一份 rows 篩）。
definePageMeta({ layout: 'v2' })
const route = useRoute()
const router = useRouter()
const { apiFetch } = useApi()
const { guardedFetch } = useGuardedFetch()
const { isViewer } = useAuth()
const { showToast } = useToast()
const errMsg = (e: any) => { const d = e?.data?.detail; return typeof d === 'string' ? d : e?.message ?? '未知錯誤' }
const q = (k: string) => (typeof route.query[k] === 'string' ? String(route.query[k]) : '')
function go(patch: Record<string, string | undefined>) { router.replace({ query: { ...route.query, ...patch } }) }

const data = ref<any>(null)
const err = ref('')
async function load() {
  try { data.value = await apiFetch('/api/asset-claims'); err.value = '' } catch (e: any) { err.value = `載入失敗：${errMsg(e)}` }
}
onMounted(load)

// U26：「不算差異」兩種（掃描沒涵蓋、叢集 VIP）只在點那張卡時列出，預設清單與認領篩選只看差異
const notDiff = computed(() => new Set<string>(data.value?.not_diff ?? []))
const rows = computed(() => (data.value?.rows ?? []).filter((r: any) => (q('k') ? r.kind === q('k') : !notDiff.value.has(r.kind)) && (!q('s') || (q('s') === 'none' ? !r.status : r.status === q('s')))))
const concl = computed(() => data.value ? `差異 ${data.value.summary.total} 筆（${data.value.summary.machines} 台）・要處理 ${data.value.summary.needs_action} 筆` : '')
const todo = computed(() => {
  const s = data.value?.summary
  if (!s) return []
  const out: { k: string; text: string; to: any }[] = []
  if (s.by_status['']) out.push({ k: 'none', text: `${s.by_status['']} 筆還沒人認領${s.reopened ? `（其中 ${s.reopened} 筆差異內容變了，要重新認領）` : ''}`, to: { query: { s: 'none' } } })
  if (s.by_status.not_mine) out.push({ k: 'not_mine', text: `${s.by_status.not_mine} 筆有人說不是他的，要找出真正負責單位`, to: { query: { s: 'not_mine' } } })
  if (s.by_status.unclear) out.push({ k: 'unclear', text: `${s.by_status.unclear} 筆待釐清，要仲裁`, to: { query: { s: 'unclear' } } })
  return out
})
const TONE: Record<string, string> = { mine: 'prod', not_mine: 'test', unclear: 'dr', '': 'none' }
const cols = [
  { k: 'kind_label', label: '差異', min: 140 },   // 給足寬度不換行：15 筆就超過兩屏的主因是這兩欄折成三行（2026-12-05 評審）
  { k: 'hostname', label: '主機', text: (r: any) => r.hostname || '—', link: (r: any) => (r.serial ? `/v2/machine/${encodeURIComponent(r.serial)}` : r.ip ? `/v2/machine/${encodeURIComponent(r.ip)}` : null) },
  { k: 'ip', label: 'IP', mono: true },
  { k: 'suggest', label: '建議單位' },
  { k: 'status_label', label: '認領', tone: (r: any) => TONE[r.status], text: (r: any) => (r.reopened ? '未認領（差異已變）' : r.status_label) },
  { k: 'unit', label: '負責單位' },
  // 2026-12-05 使用者核定 B5：主表 11 欄→7 欄。「內容、備註、標記人、歷程」每列點「明細」在表格上方看；匯出照樣帶這幾欄
  { k: 'has_history', label: '明細', text: (r: any) => (r.has_history ? '看・有歷程' : '看'), link: (r: any) => `/v2/claims?${new URLSearchParams({ ...(route.query as any), h: r.key }).toString()}` },
]
const exportCols = [
  { k: 'diff', label: '內容' },
  { k: 'note', label: '備註' },
  { k: 'claimed_by', label: '標記人', text: (r: any) => (r.claimed_by ? `${r.claimed_by}（${String(r.claimed_at).slice(5, 16)}）` : '') },
]

// 為 0 的類別卡收合（2026-12-05 評審：15 筆就超過兩屏；比照 9.3／9.4），正在篩選的那張即使是 0 也要顯示
const showZero = ref(false)
const isZeroK = (k: any) => !data.value?.summary?.by_kind?.[k.k] && q('k') !== k.k
const isZeroS = (st: any) => !data.value?.summary?.by_status?.[st.k] && q('s') !== (st.k || 'none')
const shownKinds = computed(() => (data.value?.kinds ?? []).filter((k: any) => !notDiff.value.has(k.k) && (showZero.value || !isZeroK(k))))
const ndKinds = computed(() => (data.value?.kinds ?? []).filter((k: any) => notDiff.value.has(k.k) && data.value?.summary?.by_kind?.[k.k]))
const shownStatuses = computed(() => (data.value?.statuses ?? []).filter((st: any) => showZero.value || !isZeroS(st)))
const zeroN = computed(() => (data.value?.kinds ?? []).filter(isZeroK).length + (data.value?.statuses ?? []).filter(isZeroS).length)

// 批次認領
const picked = ref<Record<string, boolean>>({})
const pickedRows = computed(() => rows.value.filter((r: any) => picked.value[r.key]))
const fStatus = ref('mine'); const fUnit = ref(''); const fNote = ref(''); const busy = ref(false)
async function save() {
  if (!pickedRows.value.length) return
  busy.value = true
  try {
    const r: any = await guardedFetch('/api/asset-claims', { method: 'PUT', body: { keys: pickedRows.value.map((x: any) => x.key), status: fStatus.value, unit: fUnit.value, note: fNote.value } })
    showToast(`已標 ${r.updated} 筆${r.skipped ? `（${r.skipped} 筆沒變、略過）` : ''}`, 'success')
    picked.value = {}; fNote.value = ''; fUnit.value = ''
    await load()
  } catch (e: any) { showToast(`儲存失敗：${errMsg(e)}`, 'error', 12000) } finally { busy.value = false }
}
// 明細：點表格「明細」欄（網址 ?h=<key>，可分享），顯示在表格上方，不用捲到最下面
watch(fStatus, (v) => { if (v === '' || v === 'not_mine') fUnit.value = '' })
const hist = ref<any>(null)
const histRow = computed(() => (data.value?.rows ?? []).find((x: any) => x.key === q('h')))
const histEl = ref<HTMLElement | null>(null)
watch(() => q('h'), async (k) => {
  hist.value = null
  if (!k) return
  nextTick(() => histEl.value?.scrollIntoView?.({ behavior: 'smooth', block: 'start' }))   // 明細在表格上方：點了要捲上去，不然像沒反應
  try { hist.value = await apiFetch('/api/asset-claims/history', { query: { key: k } }) } catch (e: any) { showToast(`讀不到歷程：${errMsg(e)}`, 'error') }
}, { immediate: true })
const histCols = [{ k: 'at', label: '時間', mono: true }, { k: 'by', label: '誰' }, { k: 'before_label', label: '改前' }, { k: 'after_label', label: '改後' },
  { k: 'before_unit', label: '原單位' }, { k: 'unit', label: '新單位' }, { k: 'note', label: '備註' }, { k: 'diff', label: '當時差異', brief: (r: any) => String(r.diff || '').slice(0, 20) }]
</script>

<template>
  <V2Page width="wide">
    <template #title><h1 class="h1">9.5 差異認領</h1></template>
    <template #conclusion>
      <span data-testid="claim-concl">{{ concl }}</span>
      <InfoNote><b data-testid="claim-warn">僅供盤點與仲裁，不可作為下線依據。</b>一列＝一筆差異，同一台可能有兩筆。三種差異，判定沿用既有功能：未登錄 CIA＝實際存在、計入台數但 CIA 沒有（9.2 數量對帳「CIA 待補登」同一份，扣掉叢集虛擬 IP）；實測與 CIA 不符＝系統校正過、要 CIA 改的欄位；CIA 有、近期沒看到＝各來源近期都沒看到（不代表已下線）。認領只存在本系統、不改 CIA，補登與更正仍回 CIA。「是我的」要填負責單位，「不是我的」「待釐清」要寫原因；別人標過的列只有原標記人或管理員能改；差異內容變了會回到未認領。每次變更都留紀錄（表格「歷程」欄）。另有兩種「不算差異」另列一張卡、點了才列出：掃描沒涵蓋（CIA 有登記，但那個 IP 所在網段從來沒掃過，看不到不代表下線）、叢集虛擬 IP（IP 是 CIA 已登記主機的 BIG-IP／叢集 VIP，不是另一台機器）；不算在差異與「要你處理」。</InfoNote>
    </template>
    <template #default>
      <div class="todo" data-testid="claim-todo"><b>要你處理<template v-if="todo.length">（{{ todo.length }} 件）</template></b>
        <div v-for="t in todo" :key="t.k" class="it"><span class="sp">{{ t.text }}</span><NuxtLink class="pbtn" :to="t.to">查看</NuxtLink></div>
        <div v-if="data && !todo.length" class="it muted">沒有要你處理的事</div></div>
      <p v-if="err" class="err">{{ err }}</p>
      <template v-if="data">
        <div class="cards">
          <button type="button" class="kc" :class="{ on: !q('k') }" @click="go({ k: undefined })"><b>{{ data.summary.total }}</b><span>全部差異（筆）</span></button>
          <button v-for="k in shownKinds" :key="k.k" type="button" class="kc" :class="{ on: q('k') === k.k }" :data-testid="'claim-k-' + k.k" @click="go({ k: q('k') === k.k ? undefined : k.k })"><b>{{ data.summary.by_kind[k.k] }}</b><span>{{ k.label }}</span></button>
        </div>
        <div v-if="ndKinds.length" class="cards" data-testid="claim-notdiff">
          <span class="muted nd">不算差異（{{ data.summary.not_diff }} 筆，不進要你處理、不能認領）</span>
          <button v-for="k in ndKinds" :key="k.k" type="button" class="kc sm" :class="{ on: q('k') === k.k }" :data-testid="'claim-k-' + k.k" @click="go({ k: q('k') === k.k ? undefined : k.k })"><b>{{ data.summary.by_kind[k.k] }}</b><span>{{ k.label.replace('不算差異：', '') }}</span></button>
        </div>
        <div class="cards">
          <button v-for="s in shownStatuses" :key="s.k || 'none'" type="button" class="kc sm" :class="{ on: q('s') === (s.k || 'none') }" :data-testid="'claim-s-' + (s.k || 'none')" @click="go({ s: q('s') === (s.k || 'none') ? undefined : (s.k || 'none') })"><b>{{ data.summary.by_status[s.k] }}</b><span>{{ s.label }}</span></button>
        </div>
        <button v-if="zeroN" type="button" class="zlink" data-testid="claim-zero" @click="showZero = !showZero">{{ showZero ? '▴ 收起為 0 的卡' : `▸ 另有 ${zeroN} 張為 0 的卡（差異類型與認領狀態），展開` }}</button>
        <p class="muted" data-testid="claim-count">目前篩選 {{ rows.length }} 筆</p>
        <p v-if="!isViewer && !pickedRows.length" class="bar idle" data-testid="claim-bar-idle">批次認領：已選 0 筆<InfoNote>先勾選下表的列，再在這裡一次標為「是我的／不是我的／待釐清」。</InfoNote></p>
        <form v-if="!isViewer && pickedRows.length" class="bar" data-testid="claim-form" @submit.prevent="save">
          <span>勾選 <b>{{ pickedRows.length }}</b> 筆，標為</span>
          <select v-model="fStatus"><option value="mine">是我的</option><option value="not_mine">不是我的</option><option value="unclear">待釐清</option><option value="">清除認領</option></select>
          <input v-if="fStatus === 'mine' || fStatus === 'unclear'" v-model="fUnit" :placeholder="fStatus === 'mine' ? '負責單位（必填）' : '負責單位'" maxlength="200" :required="fStatus === 'mine'">
          <input v-if="fStatus !== ''" v-model="fNote" :placeholder="fStatus === 'mine' ? '備註' : '原因（必填）'" maxlength="200" :required="fStatus === 'not_mine' || fStatus === 'unclear'">
          <button type="submit" class="btn" :disabled="busy">{{ busy ? '存檔中…' : '儲存' }}</button>
        </form>
        <div v-if="q('h')" ref="histEl" class="hist" data-testid="claim-hist">
          <b>明細：{{ histRow ? `C${histRow.__no} ${histRow.hostname || histRow.ip}` : q('h') }}</b>
          <NuxtLink class="lk" :to="{ query: { ...route.query, h: undefined } }">關閉</NuxtLink>
          <dl v-if="histRow" class="kv">
            <dt>內容</dt><dd>{{ histRow.diff }}</dd>
            <dt>備註</dt><dd>{{ histRow.note || '—' }}</dd>
            <dt>標記人</dt><dd>{{ histRow.claimed_by ? `${histRow.claimed_by}（${String(histRow.claimed_at).slice(5, 16)}）` : '—' }}</dd>
          </dl>
          <b class="sm">認領歷程</b>
          <p v-if="!hist" class="muted">讀取中…</p>
          <p v-if="hist?.truncated" class="muted">只列最近 {{ hist.items.length }} 筆（共 {{ hist.total }} 筆）</p>
          <V2Table v-if="hist" :rows="hist.items" :cols="histCols" prefix="H" empty="沒有紀錄" export-name="差異認領歷程" />
        </div>
        <V2Table v-model:selected="picked" :rows="rows" :cols="cols" :export-cols="exportCols" row-key="key" :selectable="!isViewer" :can-select="(r: any) => !notDiff.has(r.kind)" prefix="C" :max="500" empty="沒有差異" export-name="差異認領_僅供盤點不可作下線依據" />
      </template>
      <p v-else-if="!err" class="muted">載入中…</p>
    </template>
  </V2Page>
</template>

<style scoped>
.h1 { margin: 0; font-size: 22px; font-weight: 700; }
.muted { color: var(--muted); font-size: 13px; }
.err { color: var(--bad); font-size: 13px; }
.todo { background: var(--card); border: 1px solid var(--border); border-left: 4px solid var(--warn); border-radius: 12px; padding: 8px 12px; margin: 0 0 10px; font-size: 14px; }
.todo .it { display: flex; gap: 10px; align-items: center; padding: 5px 0; border-top: 1px solid var(--line); }
.todo .sp { flex: 1; }
.pbtn { font-size: 13px; padding: 3px 12px; border-radius: 8px; border: 1px solid var(--border-strong); background: var(--card); color: var(--ink); text-decoration: none; }
.cards { display: flex; gap: 10px; flex-wrap: wrap; margin: 8px 0; }
.kc { font-family: inherit; display: flex; flex-direction: column; gap: 2px; min-width: 120px; padding: 8px 12px; border: 1px solid var(--border); border-radius: 10px; background: var(--card); color: var(--ink); cursor: pointer; text-align: left; }
.kc b { font-family: var(--disp); font-size: 20px; }
.kc.sm b { font-size: 16px; }
.kc span { font-size: 12px; color: var(--ink-aux); }
.kc.on { border-color: var(--brand); background: var(--mint); }
.zlink { font: inherit; font-size: 13px; color: var(--ink-aux); background: none; border: 0; padding: 0; cursor: pointer; margin: 0 0 4px; }
.bar.idle { color: var(--ink-aux); font-size: 13px; }
.bar { position: sticky; top: 76px; z-index: 2;   /* 76px＝頂端搜尋列高度，固定在它下面 */
   display: flex; gap: 8px; align-items: center; flex-wrap: wrap; margin: 8px 0; padding: 8px 10px; border: 1px solid var(--border); border-radius: 8px; background: var(--sub); font-size: 13px; }
.bar input, .bar select { font: inherit; padding: 4px 8px; border: 1px solid var(--border-strong); border-radius: 6px; }
.btn { font-family: inherit; font-size: 12.5px; font-weight: 600; padding: 5px 14px; border: 1px solid var(--brand); border-radius: 8px; background: var(--brand); color: var(--card); cursor: pointer; }
.hist { margin: 14px 0; overflow-wrap: anywhere; padding: 10px 12px; border: 1px solid var(--border); border-radius: 10px; background: var(--card); font-size: 13px; }
.hist .kv { display: grid; grid-template-columns: 70px minmax(0, 1fr); gap: 4px 12px; margin: 8px 0; }
.hist .kv dt { color: var(--ink-aux); }
.hist .kv dd { margin: 0; }
.lk { margin-left: 10px; color: var(--brand-dark); }
.warn { margin-left: 8px; padding: 2px 10px; border-radius: 12px; background: var(--warn-soft); color: var(--warn-text); font-size: 12.5px; }
</style>
