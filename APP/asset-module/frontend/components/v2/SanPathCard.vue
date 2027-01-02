<script setup lang="ts">
// G5 主機履歷「硬體與位置 › SAN 路徑」（2.101.0）：每張 HBA 一欄，從上到下＝儲存系統 → 儲存埠 → SAN 交換器 → VIOS → HBA，最下方是這台主機。
// 線三態（Antigravity 檢核 2026-12-11 第 4 點）：資料有＋連線正常＝深藍粗線；資料有＋異常＝紅線＋原因；資料缺＝灰虛線＋「缺」＋去補的按鈕。
// 下方 SAN 磁碟表：每顆 hdisk 對到哪顆 vdisk、路徑幾條活；點一列看每條路徑走哪張 HBA、哪個儲存埠（lspath 的 status 才是 Failed／Enabled）。
// 資料：/api/v2/machine/san-path（後端 san_path.build）。設計與檢核紀錄：AI/G5_SAN路徑卡_設計_2026-12-11.md。
const props = defineProps<{ mkey: string }>()
const { apiFetch } = useApi()
const d = ref<any>(null)
const err = ref('')
const route = useRoute()
const router = useRouter()
const pick = computed(() => String(route.query.disk || ''))   // 目前點開的 hdisk（寫在網址 ?disk=，可分享、重整不掉）
const focus = ref<string>('')        // 高亮的 HBA 欄
async function load() {
  d.value = null; err.value = ''
  try { d.value = await apiFetch<any>('/api/v2/machine/san-path', { query: { key: props.mkey } }) } catch (e: any) { err.value = `SAN 路徑載入失敗：${e?.data?.detail ?? e?.message ?? '未知錯誤'}` }
}
watch(() => props.mkey, load, { immediate: true })

// 缺口項次 → 去哪裡補（G4＝這台的收集摘要；其餘＝6.2 設備收集對應頁籤）
const FIX: Record<string, { to: any; label: string }> = {
  G1: { to: { path: '/v2/collect', query: { tab: 'flash' } }, label: '去 FlashSystem 收集' },
  G2: { to: { path: '/v2/collect', query: { tab: 'hmc' } }, label: '去 HMC 收集' },
  G3: { to: { path: '/v2/collect', query: { tab: 'vios' } }, label: '去 VIOS 收集' },
  G6: { to: { path: '/v2/collect', query: { tab: 'san' } }, label: '去 SAN 收集' },
}
function fixOf(ref_: string) {
  if (ref_ === 'ONBOARD') return { to: { query: { ...route.query, tab: undefined, sec: undefined, disk: undefined } }, label: '去納管這台' }   // 主機頁概要的「納管」按鈕
  return FIX[ref_] ?? { to: { query: { ...route.query, tab: 'source' } }, label: '看這台收集狀態' }
}

const LAYERS = [
  { k: 'storage_host', t: '儲存系統' }, { k: 'storage_port', t: '儲存埠' }, { k: 'san', t: 'SAN 交換器' },
  { k: 'vios', t: 'VIOS' }, { k: 'hba', t: 'HBA' },
]
function segText(k: string, s: any): { v: string; sub: string } {
  if (!s) return { v: '—', sub: '' }
  if (s.status === '缺') return { v: s.why, sub: s.zone ? `zone ${s.zone}` : '' }
  if (s.status === '不適用') return { v: '不適用', sub: s.why ?? '' }
  if (k === 'storage_host') return { v: [...new Set((s.hosts ?? []).map((h: any) => h.system_name || h.system_ip))].join('、'), sub: (s.hosts ?? []).map((h: any) => `主機定義 ${h.host_name}`).join('、') }
  if (k === 'storage_port') return { v: (s.logins ?? []).map((x: any) => `${x.node} p${x.port}`).join('、'), sub: (s.logins ?? []).map((x: any) => x.state).join('、') }
  if (k === 'san') return { v: `${s.switch} port ${s.port ?? '—'}`, sub: [s.basis && s.basis !== '登入埠' ? s.basis : '', s.zone ? `zone ${s.zone}` : ''].filter(Boolean).join('・') }
  if (k === 'vios') return { v: `${s.vios ?? s.vios_ip} ${s.phys_fc ?? ''}`, sub: `${s.vfchost ?? ''} → 實體 ${s.phys_wwpn ?? '（WWPN 沒收到）'}` }
  if (k === 'hba') return { v: s.name, sub: [s.state, s.speed_cur ? `${s.speed_cur}/${s.speed_max ?? '—'} Gb` : ''].filter(Boolean).join('・') }
  return { v: '', sub: '' }
}
const lpmTx = (v: boolean | null) => (v == null ? '沒資料' : v ? '有' : '沒有')
const lpmCls = (v: boolean | null) => (v == null ? 'muted' : v ? '' : 'badtx')
const segClass = (s: any) => (!s ? 'gap' : s.status === '缺' ? 'gap' : s.status === '不適用' ? 'na' : s.health === '異常' ? 'bad' : 'ok')
const linkClass = (a: any, b: any) => {
  const ca = segClass(a), cb = segClass(b)
  if (ca === 'gap' || cb === 'gap') return 'gap'
  if ((a?.stale ?? []).length || (b?.stale ?? []).length) return 'gap'     // G9：資料過舊不畫紅也不畫正常
  if (ca === 'bad' || cb === 'bad') return 'bad'
  return ca === 'na' || cb === 'na' ? 'na' : 'ok'
}
const segAt = (it: any, k: string) => it.segments?.[k]
const when = (s: any) => s?.collected_at || s?.hmc_collected_at || (s?.logins ?? [])[0]?.collected_at || ''

const sum = computed(() => d.value?.summary ?? {})
const headline = computed(() => {
  const s = sum.value
  if (!s.hba_total) return '沒有收到 HBA'
  return `資料完整 ${s.hba_complete}/${s.hba_total} 條・連線正常 ${s.hba_healthy}/${s.hba_total} 條`
})
const todo = computed(() => (d.value?.todo ?? []).map((t: any, i: number) => ({ ...t, no: `A${i + 1}` })))
const hdRows = computed(() => (d.value?.hdisks ?? []).map((h: any, i: number) => ({
  __no: i + 1, hdisk: h.hdisk,
  vdisk: h.vdisk?.status === '有' ? `${h.vdisk.name}（${h.vdisk.system_name || h.vdisk.system_ip}）` : `缺：${h.vdisk?.why ?? ''}`,
  cap: h.vdisk?.capacity_text ?? '—', paths: h.path_total == null ? '—' : `${h.path_alive}/${h.path_total}`,
  verdict: h.verdict ?? '—', spof: (h.spof ?? []).join('、') || '—', fresh: (h.stale ?? []).length ? `過舊：${h.stale.slice(0, 2).join('、')}` : '—', _h: h,
})))
const hdCols = [
  { k: 'hdisk', label: 'hdisk', mono: true }, { k: 'vdisk', label: 'vdisk（儲存系統）' }, { k: 'cap', label: '容量', mono: true },
  { k: 'paths', label: '活路徑', mono: true, tone: (r: any) => (r._h.path_alive ?? 0) < (r._h.path_total ?? 0) ? 'bad' : '' },
  { k: 'verdict', label: '判定' }, { k: 'spof', label: '備援', tone: (r: any) => r.spof !== '—' ? 'bad' : '' },
  { k: 'fresh', label: '資料', tone: (r: any) => (r.fresh !== '—' ? 'none' : '') },
  { k: 'open', label: '路徑', link: (r: any) => ({ query: { ...route.query, disk: r.hdisk } }), text: () => '看路徑' },
]
const opened = computed(() => (d.value?.hdisks ?? []).find((h: any) => h.hdisk === pick.value))
const pathRows = computed(() => (opened.value?.paths ?? []).map((p: any, i: number) => ({
  __no: i + 1, parent: p.parent, hba: p.hba ?? p.kind, lun: p.lun_id ?? '—', target: p.target_wwpn ?? '—',
  port: p.storage_port ? `${p.storage_port.node} p${p.storage_port.port}` : '對不到儲存埠',
  status: p.status ?? '—', path_status: p.path_status ?? '—', _p: p,
})))
const pathCols = [
  { k: 'parent', label: 'parent', mono: true }, { k: 'hba', label: 'HBA', mono: true }, { k: 'lun', label: 'LUN ID', mono: true },
  { k: 'target', label: '儲存埠 WWPN', mono: true }, { k: 'port', label: '儲存節點／埠' },
  { k: 'status', label: '狀態', tone: (r: any) => r._p.alive ? '' : 'bad' }, { k: 'path_status', label: 'path_status' },
]
function openDisk(name: string) {
  router.replace({ query: { ...route.query, disk: name } })
}
// 點開某顆 hdisk：上方高亮它第一條斷掉的路徑走的那張 HBA
watch(opened, (h) => { const hb = (h?.paths ?? []).find((p: any) => !p.alive)?.hba; if (hb) focus.value = hb }, { immediate: true })
function onTodo(t: any) {
  if (t.device?.startsWith('hdisk')) openDisk(t.device)
  else if (t.device) focus.value = t.device
}
</script>

<template>
  <div class="sp">
    <p v-if="err" class="err">{{ err }}</p>
    <p v-else-if="!d" class="muted">載入中…</p>
    <template v-else>
      <div class="card">
        <div class="head">
          <b class="h">{{ headline }}</b>
          <InfoNote>
            從上到下：儲存系統 → 儲存埠 → SAN 交換器 → VIOS → HBA → 這台主機。深藍粗線＝資料有、連線正常；紅線＝資料有、連線異常（原因寫在格子裡）；
            灰虛線＝沒收到資料（按鈕帶你去補）。WWPN 一律 16 位小寫比對；兩台 HMC 管同一台時同一個 WWPN 只算一次，說法不同會標黃。
            虛擬／實體卡：HMC 有這個 WWPN＝虛擬；HMC 沒有時，c05076 開頭當虛擬（PowerVM 慣例），其他當實體。
          </InfoNote>
        </div>
        <div class="kpis">
          <button type="button" class="kpi" @click="focus = ''">HBA<b>{{ sum.hba_total ?? 0 }}</b></button>
          <div class="kpi">SAN 交換器<b>{{ sum.switches ?? 0 }} 台</b></div>
          <div class="kpi" data-test="sp-fabrics">SAN Fabric<b>{{ sum.fabrics ?? 0 }} 個</b><span v-if="sum.fabric_unknown" class="tag">{{ sum.fabric_unknown }} 張判不出</span></div>
          <div class="kpi">VIOS<b>{{ sum.vios ?? 0 }} 台</b></div>
          <div class="kpi">儲存節點<b>{{ sum.storage_nodes ?? 0 }} 個</b></div>
          <a class="kpi" href="#sp-hd">SAN 磁碟<b>{{ sum.hdisk_total ?? 0 }} 顆</b><span v-if="sum.hdisk_path_bad" class="tag bad">{{ sum.hdisk_path_bad }} 顆少路徑</span></a>
        </div>
        <div class="todo">
          <b>要你處理（{{ todo.length }} 件）</b>
          <p v-if="!todo.length" class="muted">沒有要你處理的事</p>
          <div v-for="t in todo" :key="t.no" class="row">
            <span class="no">{{ t.no }}</span>
            <span class="tag" :class="t.kind === '缺資料' || t.kind === '資料過舊' ? 'gray' : 'bad'">{{ t.kind }}</span>
            <span class="tx" @click="onTodo(t)">{{ t.text }}</span>
            <NuxtLink v-if="t.ref" class="btn" :to="fixOf(t.ref).to">{{ fixOf(t.ref).label }}</NuxtLink>
            <button v-else-if="t.device" type="button" class="btn" @click="onTodo(t)">看這個</button>
          </div>
        </div>
      </div>

      <div v-if="d.hbas.length" class="card">
        <div class="grid">
          <div v-for="it in d.hbas" :key="it.hba" class="col" :class="{ focus: focus === it.hba }">
            <template v-for="(L, i) in LAYERS" :key="L.k">
              <div class="node" :class="[segClass(segAt(it, L.k)), { old: (segAt(it, L.k)?.stale ?? []).length }]" :title="when(segAt(it, L.k)) ? `收集時間 ${when(segAt(it, L.k))}` : ''">
                <div class="t">{{ L.t }}
                  <span v-if="segAt(it, L.k)?.status === '缺'" class="tag gray">缺</span>
                  <span v-for="t in segAt(it, L.k)?.stale ?? []" :key="t" class="tag gray" data-testid="sp-stale">{{ t }}</span>
                  <span v-if="segAt(it, L.k)?.conflict" class="tag warn" :title="(segAt(it, L.k)?.views ?? []).map((v: any) => `${v.hmc_ip}：${v.lpar_name}／${v.vios} 槽 ${v.vios_slot}`).join('\n')">兩台 HMC 說法不同</span>
                  <span v-if="L.k === 'storage_port' && segAt(it, L.k)?.single_node" class="tag warn">只登入單一節點</span>
                </div>
                <div class="v">{{ segText(L.k, segAt(it, L.k)).v }}</div>
                <div class="s">{{ segText(L.k, segAt(it, L.k)).sub }}</div>
                <div v-for="b in segAt(it, L.k)?.bad ?? []" :key="b" class="s badtx">{{ b }}</div>
                <NuxtLink v-if="segAt(it, L.k)?.status === '缺' && segAt(it, L.k)?.ref" class="btn sm" :to="fixOf(segAt(it, L.k).ref).to">{{ fixOf(segAt(it, L.k).ref).label }}</NuxtLink>
              </div>
              <div v-if="i < LAYERS.length - 1" class="link" :class="linkClass(segAt(it, L.k), segAt(it, LAYERS[i + 1].k))" />
            </template>
            <div class="foot">{{ it.kind }}｜<span class="mono">{{ it.wwpn ?? 'WWPN 沒收到' }}</span></div>
            <div v-if="segAt(it, 'vios')?.lpm" class="foot" data-testid="sp-lpm">搬移用 <span class="mono">{{ segAt(it, 'vios').lpm.wwpn }}</span>：
              zone <b :class="lpmCls(segAt(it, 'vios').lpm.in_zone)">{{ lpmTx(segAt(it, 'vios').lpm.in_zone) }}</b>・儲存 <b :class="lpmCls(segAt(it, 'vios').lpm.storage_host)">{{ lpmTx(segAt(it, 'vios').lpm.storage_host) }}</b>
              <InfoNote>LPM 搬到另一台機箱時改用這組 WWPN。zone 或儲存主機定義沒有它，搬過去就看不到磁碟。不算現況單點。</InfoNote></div>
          </div>
        </div>
        <div class="host">這台主機</div>
      </div>

      <div id="sp-hd" class="card">
        <b>SAN 磁碟（{{ hdRows.length }}）</b>
        <span v-if="d.aix_state" class="muted">・AIX 磁碟路徑{{ d.aix_state }}</span>
        <span v-else-if="d.aix_collected_at" class="muted">・最後收集 {{ d.aix_collected_at }}</span>
        <V2Table :rows="hdRows" :cols="hdCols" prefix="D" export-name="SAN 磁碟" :empty="d.aix_state ? `AIX 磁碟路徑${d.aix_state}` : '沒有 SAN 磁碟'" />
        <div v-if="opened" class="paths">
          <b>{{ opened.hdisk }} 的路徑</b>
          <V2Table :rows="pathRows" :cols="pathCols" prefix="P" :export-name="`${opened.hdisk} 路徑`" />
        </div>
      </div>
    </template>
  </div>
</template>

<style scoped>
.sp { display: flex; flex-direction: column; gap: 12px; }
.card { background: var(--card); border: 1px solid var(--border); border-radius: var(--radius); padding: 14px 16px; }
.node.old { opacity: .55; filter: grayscale(1); }
.head { display: flex; gap: 8px; align-items: center; }
.h { font-size: 16px; }
.kpis { display: flex; gap: 8px; flex-wrap: wrap; margin-top: 10px; }
.kpi { background: var(--sub); border: 0; border-radius: 10px; padding: 6px 12px; min-width: 110px; text-align: left; color: var(--ink-soft); font: inherit; font-size: 12px; cursor: pointer; text-decoration: none; }
.kpi b { display: block; font-family: var(--disp); font-size: 18px; color: var(--ink); }
.todo { margin-top: 10px; }
.todo .row { display: flex; gap: 8px; align-items: center; padding: 5px 0; border-top: 1px solid var(--line); font-size: 13px; }
.todo .no { color: var(--muted); width: 28px; font-family: var(--disp); }
.todo .tx { cursor: pointer; flex: 1; }
.btn { border: 1px solid var(--brand); color: var(--brand); background: var(--card); border-radius: 8px; padding: 2px 10px; font-size: 12px; cursor: pointer; text-decoration: none; white-space: nowrap; }
.btn.sm { display: inline-block; margin-top: 4px; }
.tag { display: inline-block; font-size: 11px; border-radius: 999px; padding: 0 8px; margin-left: 4px; }
.tag.bad { background: var(--bad-soft); color: var(--bad); }
.tag.warn { background: var(--warn-soft); color: var(--warn-text); }
.tag.gray { background: var(--sub); color: var(--ink-soft); }
.grid { display: grid; grid-auto-flow: column; grid-auto-columns: minmax(190px, 1fr); gap: 12px; overflow-x: auto; padding-bottom: 4px; }
.col { display: flex; flex-direction: column; border-radius: 12px; padding: 4px; }
.col.focus { outline: 2px solid var(--brand); }
.node { border: 1px solid var(--border); border-radius: 10px; padding: 6px 8px; min-height: 56px; background: var(--card); }
.node .t { font-size: 11px; color: var(--muted); }
.node .v { font-weight: 600; font-size: 13px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.node .s { font-size: 12px; color: var(--ink-soft); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.node.gap { border-style: dashed; background: var(--sub); }
.node.gap .v { color: var(--muted); white-space: normal; font-weight: 400; }
.node.na { opacity: .6; }
.node.bad { border-color: var(--bad); }
.badtx { color: var(--bad) !important; }
.link { height: 22px; width: 6px; margin: 0 auto; border-radius: 3px; background: var(--chart-2); }   /* G5 規格：有資料＝粗深藍線 */
.link.bad { background: var(--bad); }
.link.na { background: var(--border-strong); width: 3px; }
.link.gap { width: 0; background: none; border-left: 2px dashed var(--border-strong); }
.foot { font-size: 11px; color: var(--muted); text-align: center; margin-top: 4px; }
.mono { font-family: var(--disp); }
.host { margin-top: 10px; border: 2px solid var(--brand); background: var(--mint); border-radius: 10px; text-align: center; padding: 8px; font-weight: 600; }
.paths { margin-top: 10px; }
.muted { color: var(--muted); font-size: 13px; }
.err { color: var(--bad); }
</style>
