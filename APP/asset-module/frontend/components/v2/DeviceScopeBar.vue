<script setup lang="ts">
// 6.2 設備收集四個頁籤共用的「一行完整的帳」（U139，2026-12-20）：範圍切換 ＋ 現役共 N ＝ 在用 a ＋ 待確認 b ＋ 疑似沒在用 c ＋ 已收集 x／待處理 n 台，全在同一行。
// 分層與數字全由後端算（GET 清單 header）；a、b、c 與範圍鈕都是網址參數 sc，點了主表就只看那一批——
// 每個數字＝切過去後主表的列數（主表用同一份 header／items 算）。退役、合併重複、新納入、掃描過期、對不到機器的人工確認也點得開（?scope=…，可匯出）。
// 開關關（後端沒回 layers）時 v-if 整個不出現，頁籤跟改前一樣。設定入口＝⚙ 系統設定 › 收集 › 收集身分 › 設備範圍。
import { SC_LABEL, type Sc } from '~/utils/deviceScope'
import { markConflictText, markOriginText, retiredAliveText, scopeText } from '~/utils/deviceScope'
import { deviceErrMsg, type DeviceScope } from '~/composables/useDeviceScope'

const props = defineProps<{ ds: DeviceScope; unlisted?: number }>()
const { apiFetch } = useApi()
const route = useRoute()
const errMsg = deviceErrMsg

// 設備種類 → 清單端點。明細一律帶 ?scope=（這幾種後端不會附「未登記」補列，所以不必像主表那樣另外處理 unlisted）
const KIND_URL: Record<string, string> = { san: '/api/san/switches', hmc: '/api/hmc/consoles', flash: '/api/flash/systems', vios: '/api/vios/hosts' }
const h = computed(() => props.ds.header ?? ({} as any))
const SW: { k: Sc; n: () => number }[] = [
  { k: 'work', n: () => h.value.work }, { k: 'suspect', n: () => h.value.suspect }, { k: 'all', n: () => h.value.n_active + (props.unlisted ?? 0) }]

// 待處理鈕在「只看在用／只看待確認」時也亮著（那兩個是待處理裡的一層）
const isOn = (k: Sc) => props.ds.sc === k || (k === 'work' && (props.ds.sc === 'in_use' || props.ds.sc === 'pending'))

// ---- 明細（點了才抓，不拖慢主表） ----
type Drill = '' | 'retired' | 'merged' | 'new' | 'new_unregistered' | 'scan_stale' | 'orphan_marks' | 'mark_conflicts' | 'retired_alive' | 'work_collected'
const drill = ref<Drill>('')
const drillRows = ref<any[]>([])
const drillErr = ref('')
const drillBusy = ref(false)
/** 同位址現在是哪一台：主機名＋序號（可多個，頓號接）；兩個都沒有就退回機器鍵 */
function nowText(n: any): string {
  if (!n) return ''
  const sn = [].concat(n.serials ?? []).filter(Boolean).join('、')
  return [n.hostname, sn && `（${sn}）`].filter(Boolean).join('') || String(n.scope_key ?? '')
}
async function load(k: Drill) {
  drillRows.value = []; drillErr.value = ''; drillBusy.value = true
  try {
    const r = await apiFetch<any>(`${KIND_URL[props.ds.kind]}?scope=${k}`)
    if (drill.value === k) drillRows.value = (r.items ?? []).map((x: any, i: number) => ({ ...x, __no: i + 1, scope_text: scopeText(x), why: x.basis?.reason_text ?? '',
      serials_text: [].concat(x.serials ?? []).join('、'), addrs_text: [].concat(x.addrs ?? []).join('、'),
      now_text: nowText(x.same_addr_now), key_now_text: nowText(x.same_key_now),
      name_text: [x.hostname, x.ip].filter(Boolean).join('　'), origin_text: markOriginText(x), conflict_text: markConflictText(x), ra_text: retiredAliveText(x) }))
  } catch (e: any) { if (drill.value === k) drillErr.value = `${DRILL_LABEL[k]}載入失敗：${errMsg(e)}` } finally { if (drill.value === k) drillBusy.value = false }
}
async function toggle(k: Drill) {
  if (drill.value === k) { drill.value = ''; return }
  drill.value = k
  await load(k)
}
const DRILL_LABEL: Record<string, string> = { retired: '退役', merged: '合併重複', new: '新納入', new_unregistered: '收過但資產庫沒登記', scan_stale: '掃描過期而待確認', orphan_marks: '對不到機器的人工確認', mark_conflicts: '人工確認跟現況衝突', retired_alive: '退役但最近收得到', work_collected: '待處理中已收集' }
const drillCols = computed(() => (drill.value === 'merged'
  ? [{ k: 'hostname', label: '主機名' }, { k: 'ip', label: 'IP', mono: true }, { k: 'into_hostname', label: '併入哪一台' }, { k: 'into_ip', label: '併入的 IP', mono: true }]
  : drill.value === 'mark_conflicts'
    ? [{ k: 'name_text', label: '設備' }, { k: 'origin_text', label: '原本的確認', w: 220, wrap: true }, { k: 'conflict_text', label: '衝突原因', wrap: true }, ...(props.ds.isAdmin ? [{ k: 'act', label: '操作', w: 110 }] : [])]
  : drill.value === 'orphan_marks'
    ? [{ k: 'scope_key', label: '原機器鍵', mono: true }, { k: 'reason_text', label: '原因', w: 200, wrap: true },
       ...(drillRows.value.some((r: any) => r.same_key_now) ? [{ k: 'key_now_text', label: '同鍵現在是' }] : []),
       ...(drillRows.value.some((r: any) => r.same_addr_now) ? [{ k: 'now_text', label: '同位址現在是' }] : []), { k: 'state_label', label: '確認', w: 90 }, { k: 'note', label: '備註', w: 160, wrap: true }, { k: 'by', label: '誰', w: 90 }, { k: 'at', label: '時間', mono: true, w: 170 },
       { k: 'serials_text', label: '資產序號', mono: true }, { k: 'addrs_text', label: '位址', mono: true }, ...(props.ds.isAdmin ? [{ k: 'act', label: '操作', w: 110 }] : [])]
    : [{ k: 'hostname', label: '主機名' }, { k: 'ip', label: 'IP', mono: true }, { k: 'scope_text', label: '範圍' }, { k: 'why', label: '依據', wrap: true }]))

// 取消確認成功後，開著的明細重抓（孤兒那一筆要消失）；網址 od=… 從「要你處理」直接打開
watch(() => props.ds.tick, () => { if (drill.value) load(drill.value) })
const OD = ['orphan_marks', 'mark_conflicts', 'retired_alive', 'scan_stale', 'new_unregistered']
watch([() => route.query.od, () => !!props.ds.header], ([od, ok]) => { if (ok && typeof od === 'string' && OD.includes(od) && drill.value !== od) { drill.value = od as Drill; load(od as Drill) } }, { immediate: true })
</script>

<template>
  <div v-if="ds.layered && ds.header" class="dsb" data-test="dsb">
    <div class="line" data-test="dsb-eq">
      <NuxtLink v-for="s in SW" :key="s.k" :to="ds.scTo(s.k)" class="chip" :class="{ on: isOn(s.k) }" :data-test="`dsb-sw-${s.k}`">{{ SC_LABEL[s.k] }} {{ s.n() }}</NuxtLink>
      <span class="eq" data-test="dsb-eqtext">現役共 <b class="mono">{{ h.n_active }}</b> ＝
        <NuxtLink :to="ds.scTo('in_use')" data-test="dsb-in_use">在用 <b class="mono">{{ h.in_use }}</b></NuxtLink> ＋
        <NuxtLink :to="ds.scTo('pending')" data-test="dsb-pending">待確認 <b class="mono">{{ h.pending }}</b></NuxtLink> ＋
        <NuxtLink :to="ds.scTo('suspect')" data-test="dsb-suspect">疑似沒在用 <b class="mono">{{ h.suspect }}</b></NuxtLink></span>
      <span data-test="dsb-work">已收集 <button type="button" class="lb num" data-test="dsb-wc" @click="toggle('work_collected')"><b class="mono">{{ h.work_collected }}</b></button>／待處理 <b class="mono">{{ h.work }}</b> 台</span>
      <span class="side" data-test="dsb-side">另排除
        <button type="button" class="lb" data-test="dsb-retired" @click="toggle('retired')">退役 {{ h.retired }}</button>、
        <button type="button" class="lb" data-test="dsb-merged" @click="toggle('merged')">合併重複 {{ h.merged }}</button>
        <template v-if="h.new > 0">・新納入 <button type="button" class="lb" data-test="dsb-new" @click="toggle('new')">{{ h.new }}</button><template v-if="h.new_unregistered">（<button type="button" class="lb" data-test="dsb-newu" @click="toggle('new_unregistered')">收過但資產庫沒登記 {{ h.new_unregistered }}</button>）</template></template>
      </span>
      <span v-if="h.scan_stale > 0" class="side" data-test="dsb-stale"><button type="button" class="lb" data-test="dsb-scan_stale" @click="toggle('scan_stale')">掃描過期而待確認 {{ h.scan_stale }}</button></span>
      <span v-if="h.orphan_marks > 0" class="side warn" data-test="dsb-orphan"><button type="button" class="lb" data-test="dsb-orphan_marks" @click="toggle('orphan_marks')">對不到機器的人工確認 {{ h.orphan_marks }}</button></span>
      <span v-if="h.mark_conflicts > 0" class="side warn" data-test="dsb-conflict"><button type="button" class="lb" data-test="dsb-mark_conflicts" @click="toggle('mark_conflicts')">人工確認跟現況衝突 {{ h.mark_conflicts }}</button></span>
      <span v-if="h.retired_alive > 0" class="side warn" data-test="dsb-ra"><button type="button" class="lb" data-test="dsb-retired_alive" @click="toggle('retired_alive')">退役但最近收得到 {{ h.retired_alive }}</button></span>
      <span v-if="ds.sc === 'in_use' || ds.sc === 'pending'" class="muted" data-test="dsb-sub">目前只看「{{ SC_LABEL[ds.sc] }}」</span>
      <span v-if="!ds.isAdmin" class="muted" data-test="mk-admin-only">人工確認限管理員</span>
      <InfoNote>在用＝有存在證據（6.2 收集成功、測連線或收集嘗試有主機回應、掃描、納管…）、收過但資產庫沒登記、或人工確認在用。
        待確認＝只有 CIA 登記、系統沒辦法判斷在不在（所在網段近期沒掃過、掃描已過期，或掃過但整段沒有別台活著），先留在待處理。
        疑似沒在用＝只有 CIA 登記，所在網段近期掃過、同網段別台看得到，唯獨它沒有；或以前有來源建檔、最新一次已沒看到；或人工確認沒在用。疑似沒在用不算未收集、不進要你處理，點開看依據。
        退役（資產狀態停用／報廢／閒置）與合併重複（同一台登記多列）不計入。對不到機器的人工確認＝確認過的設備後來在資產庫裡找不到（改名、改位址、被刪），要你看一眼、取消或重新確認。人工確認跟現況衝突＝「確認沒在用」之後又有來源看到它，或同一台有互相矛盾的確認；這種確認不生效，照系統判定，要重新確認或取消。「確認沒在用」只能標在有資產序號、而且目前沒有來源看得到的設備。退役但最近收得到＝登記是退役，但 6.2 收集成功或測連線最近還有回應，要你看一眼登記是不是該改。</InfoNote>
    </div>
    <div v-if="drill" class="drill" data-test="dsb-drill">
      <p v-if="drillErr" class="err">{{ drillErr }}</p>
      <p v-else-if="drillBusy" class="muted">載入中…</p>
      <V2Table v-else :rows="drillRows" prefix="X" row-key="__no" unit="台" :export-name="`${ds.kindLabel}_${DRILL_LABEL[drill]}`" :empty="`沒有${DRILL_LABEL[drill]}的設備`" :cols="drillCols">
        <template #cell-scope_text="{ row: r }">{{ r.scope_text }}<span v-if="r.ra_text" class="rtag" data-test="ra-tag">{{ r.ra_text }}</span></template>
        <template #cell-act="{ row: r }">
          <button v-if="drill === 'mark_conflicts'" type="button" class="lb nw" :data-test="`conflict-open-${r.ip}`" @click="ds.openBasis(r)">看依據・處理</button>
          <button v-else type="button" class="lb nw" :data-test="`orphan-clear-${r.scope_key}`" @click="ds.askMark('clear', [r], { orphan: true })">取消確認</button>
        </template>
      </V2Table>
    </div>
  </div>
</template>

<style scoped>
.dsb { margin: 0 0 8px; font-size: 13px; }
.line { display: flex; gap: 10px; align-items: center; flex-wrap: wrap; margin: 4px 0; }
.mono { font-family: var(--disp); font-variant-numeric: tabular-nums; }
.side { color: var(--ink-aux); font-size: 12px; }
.muted { color: var(--muted); font-size: 12px; }
.err { color: var(--bad); }
.warn { color: var(--warn-text); }
.lb.num { font-size: 13px; }
.lb.nw { white-space: nowrap; }
.rtag { margin-left: 8px; font-size: 12px; padding: 1px 8px; border-radius: 999px; background: var(--warn-soft); color: var(--warn-text); border: 1px solid var(--warn); white-space: nowrap; }
.lb { background: none; border: 0; color: var(--link); cursor: pointer; font-family: inherit; font-size: 12px; padding: 0; text-decoration: none; }
.dsb a { color: var(--link); text-decoration: none; }
.chip { border: 1px solid var(--border); border-radius: 999px; padding: 3px 12px; color: var(--ink-soft); font-size: 12px; }
.dsb a.chip { color: var(--ink-soft); }
.chip.on, .dsb a.chip.on { border-color: var(--brand); background: var(--mint); color: var(--brand-dark); font-weight: 600; }
.drill { margin: 6px 0 10px; padding: 8px 10px; border: 1px solid var(--line); border-radius: var(--radius); background: var(--card); }
</style>
