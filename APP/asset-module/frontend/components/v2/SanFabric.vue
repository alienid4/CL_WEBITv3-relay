<script setup lang="ts">
// 6.2 設備收集「SAN Fabric」頁籤（G6 線 E，2026-12-10）：只讀資料庫，不連任何設備。
// GET /api/san/fabrics（每個 Fabric＋每台交換器收到哪幾段）、GET /api/san/fabrics/detail（成員、ISL、生效 zone）。
// 資料來自 SAN 交換器收集／離線匯入時存下的 fabricshow／islshow／cfgactvshow 原文，收集後自動整理。
// 網址：?tab=fabric&fv=<fabric|member|isl|zone>&fab=<fabric key>（可分享）。
const { apiFetch } = useApi()
const route = useRoute()
const errMsg = (e: any) => { const d = e?.data?.detail; return typeof d === 'string' ? d : d?.message ?? e?.message ?? '未知錯誤' }

const ov = ref<any>(null)
const det = ref<any>(null)
const err = ref('')
const loading = ref(true)
async function load() {
  loading.value = true
  try {
    const [a, b] = await Promise.all([apiFetch<any>('/api/san/fabrics'), apiFetch<any>('/api/san/fabrics/detail')])
    ov.value = a; det.value = b; err.value = ''
  } catch (e: any) { err.value = `SAN Fabric 載入失敗：${errMsg(e)}` } finally { loading.value = false }
}
onMounted(load)

const VIEWS = [{ k: 'fabric', label: 'Fabric' }, { k: 'member', label: '成員交換器' }, { k: 'isl', label: 'ISL 串接' }, { k: 'zone', label: '生效 Zone' }]
const fv = computed(() => (['member', 'isl', 'zone'].includes(String(route.query.fv)) ? String(route.query.fv) : 'fabric'))
const fab = computed(() => (typeof route.query.fab === 'string' ? route.query.fab : ''))
const u = (extra: Record<string, string | undefined> = {}) => ({ path: '/v2/collect', query: Object.fromEntries(Object.entries({ tab: 'fabric', fv: fv.value, fab: fab.value || undefined, ...extra }).filter(([, v]) => v)) })

const fabrics = computed(() => (ov.value?.fabrics ?? []) as any[])
const label = (f: any) => f?.fabric_name || (f?.principal_name ? `主交換器 ${f.principal_name}` : (f?.fabric_key ?? '—'))
const fabLabel = computed(() => Object.fromEntries(fabrics.value.map((f: any) => [f.fabric_key, label(f)])))
const inFab = (r: any) => !fab.value || r.fabric_key === fab.value
const withFab = (rows: any[]) => rows.filter(inFab).map((r: any, i: number) => ({ ...r, __no: i + 1, fab_text: fabLabel.value[r.fabric_key] ?? r.fabric_key }))

const missText = (m: any) => {
  if (!m) return ''
  const parts = ((m.switches ?? []) as any[]).map((s: any) => `${s.switch || s.ip}：缺 ${(s.parts ?? []).join('、')}`)
  if ((m.not_collected ?? []).length) parts.push(`未收集：${m.not_collected.join('、')}`)
  for (const x of (m.fabric ?? []) as string[]) parts.push(x)
  return parts.join('；')
}
// 計數是 null＝那段指令沒收到（查不到），不是 0；不給下鑽連結
const cnt = (v: any) => (v === null || v === undefined ? '未收到' : v)
const BASIS: Record<string, string> = { fabric_name: 'Fabric 名稱', principal_wwn: '主交換器 WWN', member_wwn: '成員最小 WWN（沒有主交換器標記）', switch_only: '只有這台（沒收到 fabricshow）' }
const fabRows = computed(() => fabrics.value.map((f: any, i: number) => ({
  ...f, __no: i + 1, name_text: label(f), cfg_text: f.effective_cfg || f.effective_state,
  miss_text: missText(f.missing), basis_text: BASIS[f.key_basis] ?? f.key_basis,
  isl_text: cnt(f.isl_count), zone_text: cnt(f.zone_count), zone_member_text: cnt(f.zone_member_count),
})))
const memRows = computed(() => withFab((det.value?.members ?? []).map((m: any) => ({ ...m, miss_text: (m.missing ?? []).join('、') }))))
const islRows = computed(() => withFab((det.value?.isls ?? []).map((l: any) => ({ ...l, key: `${l.id}` }))))
const zoneRows = computed(() => withFab((det.value?.zones ?? []).map((z: any) => ({ ...z, key: `${z.id}` }))))
const counts = computed<Record<string, number>>(() => ({ fabric: fabRows.value.length, member: memRows.value.length, isl: islRows.value.length, zone: zoneRows.value.length }))
const partial = computed(() => Number(ov.value?.partial ?? 0))
const notCollected = computed(() => memRows.value.filter((m: any) => m.collect_status === '沒收到').length)
const shortMiss = (r: any) => (String(r.miss_text ?? '').length > 40 ? `${String(r.miss_text).slice(0, 40)}` : '')
const tone = (s: string) => (s === '正常' ? 'ok' : s === '只收到一半' ? 'warn' : 'none')
</script>

<template>
  <div>
    <p v-if="err" class="err" data-test="fabric-err">{{ err }}</p>
    <p v-else-if="loading && !ov" class="muted">載入中…</p>
    <template v-else-if="ov">
      <div class="bar" data-test="fabric-concl">
        <span>Fabric <b class="mono">{{ fabrics.length }}</b> 個・交換器 <b class="mono">{{ (ov.switches ?? []).length }}</b> 台已收
          <template v-if="partial">・<NuxtLink class="warnt" :to="u({ fv: 'member', fab: undefined })" data-test="fabric-partial">只收到一半 {{ partial }} 台</NuxtLink></template>
          <template v-if="notCollected">・<NuxtLink class="warnt" :to="{ path: '/v2/collect', query: { tab: 'san' } }" data-test="fabric-uncollected">成員未收集 {{ notCollected }} 台</NuxtLink></template></span>
        <InfoNote>資料取自「SAN 交換器」頁籤收集或離線匯入時存下的 fabricshow（成員）、islshow（串接）、cfgactvshow（生效 zone）原文，
          收完自動整理，不另外連設備。Fabric 以 Fabric 名稱辨識，沒有名稱就用主交換器（fabricshow 標 &gt; 的那台）的 WWN。
          WWPN 一律小寫、去冒號。某段指令被拒絕或不支援時標「未收到」並記原因，其他段照收。角色判不出來寫「查不到」，不等於沒有。</InfoNote>
        <span v-if="ov.rebuilt_at" class="muted">整理時間 {{ ov.rebuilt_at }}</span>
      </div>
      <div class="bar">
        <NuxtLink v-for="v in VIEWS" :key="v.k" :to="u({ fv: v.k })" class="chip" :class="{ on: fv === v.k }" :data-test="`fv-${v.k}`">{{ v.label }} <b class="mono">{{ counts[v.k] }}</b></NuxtLink>
        <span v-if="fab" class="muted">只看：{{ fabLabel[fab] ?? fab }} <NuxtLink :to="u({ fab: undefined })" class="lb">全部 Fabric</NuxtLink></span>
      </div>

      <V2Table v-if="fv === 'fabric'" :rows="fabRows" prefix="F" row-key="fabric_key" unit="個" export-name="SAN_Fabric" empty="還沒有收過 SAN 交換器"
               :cols="[{ k: 'name_text', label: 'Fabric' }, { k: 'principal_name', label: '主交換器' },
                       { k: 'switch_count', label: '成員', mono: true, link: (r: any) => u({ fv: 'member', fab: r.fabric_key }) },
                       { k: 'collected_count', label: '已收', mono: true },
                       { k: 'isl_text', label: 'ISL', mono: true, link: (r: any) => (r.isl_count == null ? null : u({ fv: 'isl', fab: r.fabric_key })) },
                       { k: 'cfg_text', label: '生效設定' },
                       { k: 'zone_text', label: 'Zone', mono: true }, { k: 'zone_member_text', label: 'Zone 成員', mono: true, link: (r: any) => (r.zone_member_count == null ? null : u({ fv: 'zone', fab: r.fabric_key })) },
                       { k: 'status', label: '狀態' }, { k: 'miss_text', label: '缺哪部分', brief: shortMiss }, { k: 'collected_at', label: '收集時間', mono: true }]">
        <template #cell-status="{ row }"><span class="pill" :class="tone(row.status)">{{ row.status }}</span>
          <InfoNote>辨識依據：{{ row.basis_text }}<template v-if="row.zone_source">；生效 zone 取自 {{ row.zone_source }}</template></InfoNote></template>
      </V2Table>
      <V2Table v-else-if="fv === 'member'" :rows="memRows" prefix="M" row-key="wwn" unit="台" export-name="SAN_Fabric_成員" empty="沒有成員資料（fabricshow 沒收到）"
               :cols="[{ k: 'fab_text', label: 'Fabric' }, { k: 'name', label: '交換器' }, { k: 'domain', label: 'Domain', mono: true },
                       { k: 'wwn', label: 'WWN', mono: true }, { k: 'enet_ip', label: '管理 IP', mono: true }, { k: 'switch_role', label: '角色' },
                       { k: 'collect_status', label: '收集' }, { k: 'miss_text', label: '缺哪部分' }, { k: 'collected_at', label: '收集時間', mono: true }]">
        <template #cell-collect_status="{ row }"><span class="pill" :class="tone(row.collect_status)">{{ row.collect_status }}</span>
          <InfoNote v-if="row.chassis_state === '未收到' && row.chassis_reason">機箱資訊沒收到：{{ row.chassis_reason }}</InfoNote></template>
      </V2Table>
      <V2Table v-else-if="fv === 'isl'" :rows="islRows" prefix="L" row-key="key" unit="條" export-name="SAN_Fabric_ISL" empty="沒有 ISL（單台 Fabric，或 islshow 沒收到）"
               :cols="[{ k: 'fab_text', label: 'Fabric' }, { k: 'local_name', label: '本端交換器' }, { k: 'local_port', label: '本端埠', mono: true },
                       { k: 'remote_name', label: '對端交換器' }, { k: 'remote_port', label: '對端埠', mono: true },
                       { k: 'speed', label: '速率', mono: true }, { k: 'bandwidth', label: '頻寬', mono: true }, { k: 'flags', label: '標記' },
                       { k: 'state', label: '狀態' }, { k: 'reported_by', label: '回報來源', mono: true }, { k: 'collected_at', label: '收集時間', mono: true }]" />
      <V2Table v-else :rows="zoneRows" prefix="Z" row-key="key" unit="筆" :max="200" export-name="SAN_Fabric_生效Zone" empty="沒有生效 zone（沒有生效設定，或 cfgactvshow 沒收到）"
               :cols="[{ k: 'fab_text', label: 'Fabric' }, { k: 'cfg_name', label: '生效設定' }, { k: 'zone_name', label: 'Zone' },
                       { k: 'member', label: '成員', mono: true }, { k: 'member_kind', label: '種類' }, { k: 'member_wwpn', label: 'WWPN', mono: true },
                       { k: 'member_alias', label: '別名' }, { k: 'collected_at', label: '收集時間', mono: true }]" />
    </template>
  </div>
</template>

<style scoped>
.bar { display: flex; gap: 8px; align-items: center; flex-wrap: wrap; margin: 6px 0 10px; font-size: 13px; }
.mono { font-family: var(--disp); font-variant-numeric: tabular-nums; }
.chip { border: 1px solid var(--border); border-radius: 999px; padding: 3px 12px; color: var(--ink-soft); text-decoration: none; font-size: 12px; }
.chip.on { border-color: var(--brand); background: var(--mint); color: var(--brand-dark); font-weight: 600; }
.lb { color: var(--link); text-decoration: none; font-size: 12px; }
.pill { font-size: 11.5px; padding: 2px 9px; border-radius: 999px; white-space: nowrap; }
.pill.ok { background: var(--good-soft); color: var(--brand-dark); }
.pill.warn { background: var(--warn-soft); color: var(--warn-text); }
.pill.none { background: var(--sub); color: var(--muted); }
.warnt { color: var(--warn-text); }
.muted { color: var(--muted); font-size: 12px; }
.err { color: var(--bad); }
</style>
