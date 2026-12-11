<script setup lang="ts">
// 長官總覽（WR-N2＋WR-N3，2.084.0）：長官 30 秒看完——燈號＋一行結論、要你決定、這一季（立即處理／本年規劃）。
// 設計：AI/設計_N2長官版首頁_N3季報_2026-12-06.md（Antigravity 以部長／處長角度審 12 點後改版）。
// 入口：1.1 今日概況右上「長官總覽」；網址 /v2/brief 可直接加書籤（選單編號照藍圖，不自己加組）。
// 資料：GET /api/v2/brief（brief.py；每個數字都呼叫既有計算：8.3 EOS、1.3 設備風險、6.1 納管進度、1.4 追蹤升級）。
// 三層：只有結論、要你決定、可點的數字卡；沒有設定、沒有診斷。不同單位不相加；讀不到寫讀不到、不寫 0。
definePageMeta({ layout: 'v2' })
const { apiFetch } = useApi()
const route = useRoute()
const data = ref<any>(null)
const err = ref('')
async function load() {
  try { data.value = await apiFetch<any>('/api/v2/brief'); err.value = '' } catch (e: any) { err.value = `讀取失敗：${e?.data?.detail ?? e?.message ?? '未知錯誤'}` }
}
onMounted(load)

const v = computed(() => data.value?.values ?? {})
// WR-N7 汰換路線圖：依原廠支援結束年份分組（8.3 同一份 EOS 項目）；點年份列看是哪些版本／機型，再點到 8.3
const rmRows = computed(() => (data.value?.roadmap?.rows ?? []).map((r: any, i: number) => ({ ...r, __no: i + 1, total: r.os + r.hw })))
const rmKey = computed(() => String(route.query.ry || ''))
const rmSel = computed(() => rmRows.value.find((r: any) => r.key === rmKey.value) ?? null)
const rmItems = computed(() => (rmSel.value?.items ?? []).map((x: any, i: number) => ({ ...x, __no: i + 1 })))
const LIGHT: Record<string, { t: string; cls: string }> = { red: { t: '紅燈', cls: 'bad' }, yellow: { t: '黃燈', cls: 'warn' }, green: { t: '綠燈', cls: 'good' } }
const num = (x: any, unit: string) => (x == null ? null : `${x} ${unit}`)
const trendText = (k: string) => {
  const t = data.value?.trend?.[k]
  if (!t) return ''
  return `較本季初（${t.since}）${t.delta > 0 ? '+' : ''}${t.delta}`
}
const headline = computed(() => {
  const d = data.value
  if (!d) return ''
  const parts: string[] = []
  const n = d.decisions?.total
  parts.push(n == null ? '要你決定：讀不到' : n ? `要你決定 ${n} 件` : '沒有要你決定的事')
  if (v.value.hw_fault) parts.push(`硬體故障 ${v.value.hw_fault} 台`)
  if (v.value.eos_expired) parts.push(`已過 EOS ${v.value.eos_expired} 台`)
  if (v.value.spof) parts.push(`單點風險 ${v.value.spof} 套系統`)
  return parts.join('・')
})
interface Card { k: string; t: string; v: string | null; sub: string; to: any; tone?: string; err?: string }
const now = computed<Card[]>(() => [
  { k: 'eos_expired', t: '已過 EOS', v: num(v.value.eos_expired, '台'), sub: '作業系統已過原廠支援', to: { path: '/v2/eos', query: { tab: 'os', es: 'host_os', est: 'expired' } }, tone: v.value.eos_expired ? 'bad' : '', err: data.value?.errors?.eos },
  { k: 'spof', t: '單點風險', v: num(v.value.spof, '套系統'), sub: `正式機只有一台或全在同一機房・其中第一類 ${v.value.spof_first ?? 0} 套`, to: { path: '/v2/risk', query: { tab: 'spof' } }, tone: v.value.spof ? 'warn' : '', err: data.value?.errors?.risk },
  { k: 'hw_fault', t: '硬體故障', v: num(v.value.hw_fault, '台'), sub: '收集到故障燈號的主機', to: { path: '/v2/risk', query: { tab: 'hardware' } }, tone: v.value.hw_fault ? 'bad' : '', err: data.value?.errors?.risk },
])
const plan = computed<Card[]>(() => [
  { k: 'eos_upcoming', t: '一年內 EOS', v: num(v.value.eos_upcoming, '台'), sub: '要編入明年汰換', to: { path: '/v2/eos', query: { tab: 'os', es: 'host_os', est: 'upcoming' } }, err: data.value?.errors?.eos },
  { k: 'onboard_pct', t: '納管覆蓋率', v: v.value.onboard_pct == null ? null : `${v.value.onboard_pct}%`, sub: v.value.onboard_den != null ? `運作中伺服器 ${v.value.onboard_num}／${v.value.onboard_den} 台已納管` : '', to: { path: '/v2/onboard', query: { tab: 'progress' } }, err: data.value?.errors?.onboard },
  { k: 'capacity', t: '容量（開盤尖峰）', v: null, sub: '尚無監控資料：接上每日開盤尖峰後才有', to: { path: '/v2/capacity' } },
])
</script>

<template>
  <V2Page width="wide">
    <template #title><h1 class="h1">長官總覽</h1></template>
    <template #conclusion>
      <p v-if="err" class="err">{{ err }}</p>
      <span v-else-if="data" data-testid="brief-head"><b :class="LIGHT[data.light]?.cls">● {{ LIGHT[data.light]?.t }}</b>　{{ headline }}
        <span class="muted">・資料更新 {{ data.updated_at }}</span>
        <InfoNote>燈號：有要你決定或硬體故障＝紅；有已過 EOS 或單點風險（或有數字讀不到）＝黃；其他綠。每個數字都跟對應頁面同一份計算，點了就是那幾台。</InfoNote></span>
      <span v-else class="muted">載入中…</span>
    </template>
    <template #default>
      <template v-if="data">
        <section class="todo" :class="{ ok: !data.decisions.total }" data-testid="brief-decide">
          <b>{{ data.decisions.total == null ? '要你決定：讀不到' : data.decisions.total ? `要你決定（${data.decisions.total} 件）` : '沒有要你決定的事' }}</b>
          <InfoNote>1.4 追蹤處理裡高風險、超過逾期門檻（系統設定的工作日數）還沒處理、已升級主管的項目。上線當下就已逾期的舊積案不算。</InfoNote>
          <p v-if="data.decisions.error" class="err">讀不到追蹤資料（{{ data.decisions.error }}）</p>
          <div v-for="(d, i) in data.decisions.items" :key="d.item" class="it">
            <span class="no">D{{ i + 1 }}</span>
            <span class="sp"><b>{{ d.target || d.item }}</b>　{{ d.cat_label }}・從 {{ String(d.first_seen || '').slice(0, 10) }} 起・{{ String(d.escalated_at || '').slice(0, 10) }} 升級</span>
            <NuxtLink class="pbtn" :to="{ path: '/v2/track', query: { over: '1' } }">到 1.4 處理</NuxtLink>
          </div>
          <p v-if="data.decisions.total > data.decisions.items.length" class="muted">只列前 {{ data.decisions.items.length }} 件，<NuxtLink :to="{ path: '/v2/track', query: { over: '1' } }">看全部</NuxtLink></p>
        </section>

        <h3 class="h3">立即處理（{{ data.quarter }}）</h3>
        <div class="cards">
          <NuxtLink v-for="c in now" :key="c.k" class="kc" :class="c.tone" :to="c.to" :data-testid="`brief-${c.k}`">
            <span class="t">{{ c.t }}</span><b :class="{ dim: c.v == null }">{{ c.v ?? (c.err ? '讀不到' : '—') }}</b>
            <span>{{ c.err ? `讀不到（${c.err}）` : c.sub }}</span><span v-if="trendText(c.k)" class="tr">{{ trendText(c.k) }}</span>
          </NuxtLink>
        </div>
        <h3 class="h3">本年規劃</h3>
        <div class="cards">
          <NuxtLink v-for="c in plan" :key="c.k" class="kc" :to="c.to" :data-testid="`brief-${c.k}`">
            <span class="t">{{ c.t }}</span><b :class="{ dim: c.v == null }">{{ c.v ?? (c.err ? '讀不到' : '—') }}</b>
            <span>{{ c.err ? `讀不到（${c.err}）` : c.sub }}</span><span v-if="trendText(c.k)" class="tr">{{ trendText(c.k) }}</span>
          </NuxtLink>
        </div>
        <h3 class="h3" data-testid="brief-roadmap">汰換路線圖（3 年）</h3>
        <p v-if="!data.roadmap" class="muted">讀不到 EOS 資料</p>
        <template v-else>
          <V2Table :rows="rmRows" prefix="Y" row-key="key" unit="列" export-name="汰換路線圖" :search="false"
                   :cols="[{ k: 'label', label: '原廠支援結束', link: (r: any) => `?ry=${r.key}` }, { k: 'os', label: '作業系統（台）', mono: true }, { k: 'hw', label: '硬體（台）', mono: true }, { k: 'total', label: '合計（台）', mono: true, link: (r: any) => `?ry=${r.key}` }]" />
          <p class="muted">更遠的 {{ data.roadmap.later }} 台、查不到原廠日期的 {{ data.roadmap.unknown }} 台不列入<InfoNote>台數跟 8.3 生命週期同一份計算（作業系統＋硬體，逐台去重）。同一台作業系統與硬體都到期會各算一次（兩件事、兩筆預算）。</InfoNote></p>
          <template v-if="rmSel">
            <p class="muted">{{ rmSel.label }}：{{ rmSel.items.length }} 個版本／機型 <NuxtLink :to="{ query: {} }">收起</NuxtLink></p>
            <V2Table :rows="rmItems" prefix="E" unit="項" :export-name="`汰換路線圖_${rmSel.label}`"
                     :cols="[{ k: 'name', label: '版本／機型', link: (r: any) => `/v2/eos?tab=${r.kind === '硬體' ? 'hw' : 'os'}&eq=${encodeURIComponent(r.name)}` }, { k: 'kind', label: '種類' }, { k: 'eos_date', label: '原廠支援結束', mono: true }, { k: 'count', label: '台數', mono: true }]" />
          </template>
        </template>
        <p class="muted">系統每月記一筆，下一季起每張卡顯示「較本季初」。<InfoNote>已過 EOS 與一年內 EOS 分開算、不相加；單點風險以業務系統為單位，硬體故障以台為單位。容量要等每日開盤尖峰的監控資料接上才有，沒有資料不寫 0。</InfoNote></p>
      </template>
    </template>
  </V2Page>
</template>

<style scoped>
.h1 { margin: 0; font-size: 22px; font-weight: 700; }
.h3 { margin: 16px 0 6px; font-size: 15px; }
.muted { color: var(--muted); font-size: 13px; }
.err, .bad { color: var(--bad); }
.warn { color: var(--warn-text); }
.good { color: var(--good); }
.todo { background: var(--card); border: 1px solid var(--border); border-left: 4px solid var(--warn); border-radius: 12px; padding: 10px 14px; font-size: 14px; }
.todo.ok { border-left-color: var(--good); }
.todo .it { display: flex; gap: 10px; align-items: center; padding: 6px 0; border-top: 1px solid var(--line); }
.todo .no { color: var(--muted); font-size: 12px; min-width: 2.4em; }
.todo .sp { flex: 1; }
.pbtn { font-size: 13px; padding: 3px 12px; border-radius: 8px; border: 1px solid var(--border-strong); background: var(--card); color: var(--ink); text-decoration: none; }
.cards { display: grid; grid-template-columns: repeat(auto-fit, minmax(190px, 1fr)); gap: 10px; }
.kc { display: flex; flex-direction: column; gap: 2px; text-decoration: none; color: var(--ink); background: var(--card); border: 1px solid var(--border); border-radius: var(--radius); padding: 10px 14px; }
.kc:hover { border-color: var(--brand); }
.kc .t { font-size: 13px; color: var(--ink-soft); }
.kc b { font-family: var(--disp); font-size: 24px; color: var(--brand); }
.kc b.dim { font-size: 18px; color: var(--muted); }
.kc.bad b { color: var(--bad); } .kc.warn b { color: var(--warn-text); }
.kc span { font-size: 12px; color: var(--ink-aux); }
.kc .tr { color: var(--ink-soft); }
</style>
