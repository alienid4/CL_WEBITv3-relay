<script setup lang="ts">
// G7 SAN 單點（2.102.0）：1.3 設備風險 › 單點風險 › 「SAN 單點」。三個數字（R14）＋清單：哪台主機的哪幾顆碟，
// 所有活路徑都經過同一台交換器／VIOS／HBA／儲存節點，或只剩一條活路徑。判不出的另列，不算單點也不算沒有。
// 判定在後端 san_impact.spof（跟主機頁 SAN 路徑卡同一份路徑）。只讀。
// 資料由 1.3 頁傳進來（同一份也拿來算晶片上的數字，不打兩次）；三張卡各自下鑽到筆數相同的清單（審查第 7 點）
const props = defineProps<{ data: any, err?: string }>()
const route = useRoute()
const d = computed(() => props.data)
const err = computed(() => props.err ?? '')
const PARTS = ['core', 'high', 'unknown']
const noneDone = computed(() => !!d.value && d.value.kpi.coverage[1] > 0 && d.value.kpi.coverage[0] === 0)   // 一台都沒收齊：判不出，不是沒有
const part = computed(() => (PARTS.includes(String(route.query.part)) ? String(route.query.part) : noneDone.value ? 'unknown' : ''))
const partTo = (p: string) => ({ query: { ...route.query, part: p || undefined } })
const host = (r: any) => `/v2/machine/${encodeURIComponent(r.serial || r.hostname)}?tab=hw&sec=san_path`
const pct = (a: number, b: number) => (b ? `${Math.round((a / b) * 100)}%` : '—')
const allRows = computed(() => (d.value?.rows ?? [])
  .slice().sort((a: any, b: any) => (a.severity === '重大' ? 0 : 1) - (b.severity === '重大' ? 0 : 1) || String(a.hostname).localeCompare(String(b.hostname)))
  .map((r: any, i: number) => ({ ...r, __no: i + 1, sys: (r.api_ids ?? []).join('、') || '—', disksTx: `${r.disks.length} 顆：${r.disks.join('、')}`,
    sim: r.device === '只剩一條活路徑' || r.kind === 'HBA' ? '' : '模擬壞掉' })))
const rows = computed(() => allRows.value.filter((r: any) => part.value !== 'high' || r.severity === '重大'))
const coreRows = computed(() => (d.value?.core ?? []).map((c: any, i: number) => ({ ...c, __no: i + 1, state: c.ok ? '達成' : '未達成',
  whyTx: (c.why ?? []).join('；'), hostsTx: (c.hosts ?? []).join('、') })))
const coreCols = [{ k: 'api_id', label: '代號', mono: true, link: (r: any) => `/v2/system/${encodeURIComponent(r.api_id)}` },
  { k: 'state', label: '零單點' }, { k: 'whyTx', label: '沒達成的原因' }, { k: 'hostsTx', label: '重大主機' }]
const unkRows = computed(() => (d.value?.unknown ?? []).map((r: any, i: number) => ({ ...r, __no: i + 1, disksTx: (r.disks ?? []).join('、') || '—',
  gapsTx: (r.gaps ?? []).join('；') || '—', next: '看要補什麼' })))
const emptyTx = computed(() => (d.value && d.value.kpi.coverage[0] < d.value.kpi.coverage[1]
  ? `已收齊的 ${d.value.kpi.coverage[0]} 台沒有 SAN 單點；另 ${d.value.kpi.coverage[1] - d.value.kpi.coverage[0]} 台還沒收齊，無法判斷（點「路徑資料收齊」看是哪幾台）`
  : '沒有 SAN 單點'))
const cols = [{ k: 'hostname', label: '主機', link: host }, { k: 'sys', label: '業務系統' }, { k: 'severity', label: '重要度' },
  { k: 'kind', label: '單點在哪一層' }, { k: 'name', label: '設備' }, { k: 'disksTx', label: '受影響的碟' },
  { k: 'sim', label: '影響範圍', link: (r: any) => (r.sim ? `/v2/incident?tab=impact&sub=san&dev=${encodeURIComponent(r.device)}` : '') },
  { k: 'collected_at', label: '路徑收集時間', mono: true }]
const unkCols = [{ k: 'hostname', label: '主機', link: host }, { k: 'ip', label: 'IP', mono: true }, { k: 'why', label: '為什麼判不出' },
  { k: 'gapsTx', label: '缺什麼' }, { k: 'disksTx', label: '碟' }, { k: 'next', label: '下一步', link: host }]
</script>

<template>
  <div class="ss" data-testid="san-spof">
    <p v-if="err" class="err">{{ err }}</p>
    <template v-else-if="d">
      <div class="cards">
        <NuxtLink class="kc" :class="{ on: part === 'core' }" :to="partTo(part === 'core' ? '' : 'core')" data-testid="san-kpi-core"><b>{{ d.kpi.core_zero_spof[0] }} / {{ d.kpi.core_zero_spof[1] }} 套</b>
          <span>核心系統零單點（{{ pct(d.kpi.core_zero_spof[0], d.kpi.core_zero_spof[1]) }}）<InfoNote>核心＝有「重大」主機的業務系統；它的重大主機路徑都收齊、且沒有任何 SAN 單點才算達成。HA 對（G8）還沒建，整台主機壞掉不在此算。</InfoNote></span></NuxtLink>
        <NuxtLink class="kc" :class="{ bad: d.kpi.high_risk, on: part === 'high' }" :to="partTo(part === 'high' ? '' : 'high')" data-testid="san-kpi-high"><b>{{ d.kpi.high_risk }} 個</b><span>高風險單點（重大主機）</span></NuxtLink>
        <NuxtLink class="kc" :class="{ on: part === 'unknown' }" :to="partTo(part === 'unknown' ? '' : 'unknown')" data-testid="san-kpi-cov">
          <b>{{ d.kpi.coverage[0] }} / {{ d.kpi.coverage[1] }} 台</b><span>路徑資料收齊（{{ pct(d.kpi.coverage[0], d.kpi.coverage[1]) }}）</span></NuxtLink>
      </div>
      <p v-if="noneDone" class="warnline" data-testid="san-none-done">{{ d.kpi.coverage[1] }} 台 AIX 都還沒收齊路徑資料，無法判斷有沒有 SAN 單點</p>
      <p class="muted">{{ d.scope_note }}<template v-if="d.kpi.no_api_hosts">・{{ d.kpi.no_api_hosts }} 台 AIX 沒有業務系統代號</template></p>
      <V2Table v-if="part === 'core'" :rows="coreRows" :cols="coreCols" prefix="SC" row-key="api_id" unit="套" export-name="SAN 核心系統零單點_只含已盤點AIX" empty="沒有核心系統（沒有重大主機掛業務系統代號）" />
      <V2Table v-else-if="part === 'unknown'" :rows="unkRows" :cols="unkCols" prefix="SU" row-key="machine_key" unit="台" export-name="SAN 單點判不出_只含已盤點AIX" empty="沒有判不出的主機" />
      <V2Table v-else :rows="rows" :cols="cols" prefix="SS" unit="個" export-name="SAN 單點_只含已盤點AIX" :empty="emptyTx" />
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
</style>
