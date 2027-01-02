<script setup lang="ts">
// 7.4 服務盤點（2.x 第二批）：共用盤點流程（任務＝凍結當下已收集的監聽服務埠＋與上一次比較）
// ＋「服務清單」頁籤（2.007.52，舊版 /services 翻新：目前收到的監聽埠與行程，即時、不是盤點任務凍結的那份）。
// 資料＝/api/services（舊版同一支）；數字卡的條件在後端 service_inventory.CARD_WHERE，卡片數字＝點下去的列數。
definePageMeta({ layout: 'v2' })
import { emptyProps, collectEntry, type CovStatus } from '~/utils/coverageGate'
// W-U102C：涵蓋台數（已收 N 台／應收 M 台）由 InventoryFlow 放在每個頁籤主表上方；空表分「沒收到／沒有符合／已收 N 台，沒有…／讀取失敗」
const { canSee } = useNavVisibility()
const flow = ref<any>(null)
const { isViewer } = useAuth()    // Q91：只能看的帳號不顯示寫入按鈕（後端另外擋，這裡只是別讓人白按）
const { apiFetch } = useApi()
const { guardedFetch } = useGuardedFetch()
const { showToast } = useToast()
const route = useRoute()
const router = useRouter()
const errMsg = (e: any) => { const d = e?.data?.detail; return typeof d === 'string' ? d : d?.message ?? e?.message ?? '未知錯誤' }
const q = (k: string) => (typeof route.query[k] === 'string' ? String(route.query[k]) : '')
const EXTRA = [{ k: 'list', label: '服務清單' }]

type Card = 'live' | 'current' | 'stale' | 'hosts' | 'exposed' | 'confirmed' | 'gone'
const CARDS: { k: Card; label: string }[] = [
  { k: 'live', label: '目前在聽的服務' }, { k: 'current', label: '現行' }, { k: 'stale', label: '過期' }, { k: 'hosts', label: '收到服務的主機' }, { k: 'exposed', label: '對外開放' },
  { k: 'confirmed', label: '已確認服務' }, { k: 'gone', label: '已消失' },
]
const EXPOSURE: Record<string, string> = { all: '對外', localhost: '僅本機', specific: '限特定網卡', unknown: '未知' }
const card = computed(() => (CARDS.some(c => c.k === q('card')) ? (q('card') as Card) : ''))
const port = computed(() => (/^\d+$/.test(q('port')) ? Number(q('port')) : null))
const showInfra = ref(false)      // 預設收合 SSH／NTP 這類管理服務，先看業務服務
const showGone = ref(false)
const exposure = ref('')
const kw = ref('')
const data = ref<{ items: any[]; summary: any } | null>(null)
const err = ref('')
const busy = ref(false)
const ipFilter = computed(() => q('ip'))                  // 從資產詳細頁點過來：只看那一台（舊版 ?ip= / ?asset_serial= 契約）
const serialFilter = computed(() => q('asset_serial'))
const drilled = computed(() => !!(card.value || port.value || ipFilter.value || serialFilter.value))
async function load() {
  if (route.query.tab !== 'list') return
  busy.value = true
  try {
    data.value = await apiFetch('/api/services', { query: {
      // 下鑽（點卡片或埠）時含管理服務與已消失：點「22」是要看全部在跑 SSH 的機器，被預設篩選擋掉會以為資料不見了
      include_infra: drilled.value ? true : showInfra.value, include_gone: drilled.value ? true : showGone.value,
      exposure: exposure.value || undefined, port: port.value || undefined, ip: ipFilter.value || undefined, asset_serial: serialFilter.value || undefined, card: card.value || undefined, sort_by: 'ip', order: 'asc' } })
    err.value = ''
  } catch (e: any) { err.value = `服務清單載入失敗：${errMsg(e)}` } finally { busy.value = false }
}
watch(() => [route.query.tab, route.query.card, route.query.port, route.query.ip, route.query.asset_serial, showInfra.value, showGone.value, exposure.value], load, { immediate: true })
const pick = (c: Card) => {
  kw.value = ''                // 點卡＝看該卡的完整範圍：清掉先前的關鍵字／對外篩選（與舊版 pickCard 一致）
  exposure.value = ''
  return router.push({ query: { tab: 'list', ...(card.value === c ? {} : { card: c }) } })
}
const clearDrill = () => router.push({ query: { tab: 'list' } })

// 項次以預設排序（IP、埠）為準、固定不變——使用者重排或篩選後同一筆仍是同一號
const rows = computed(() => {
  const ipKey = (ip: string) => (ip || '').split('.').map(n => n.padStart(3, '0')).join('.')
  const all = [...(data.value?.items ?? [])].sort((a, b) => ipKey(a.ip).localeCompare(ipKey(b.ip)) || a.port - b.port || a.id - b.id)
    .map((r, i) => ({ ...r, __no: i + 1, host: r.hostname || r.ip || '—', exp: EXPOSURE[r.exposure] ?? r.exposure ?? '—', bind: r.bind_addr || '—',   // N22：綁定位址（舊頁曝露格旁顯示）
     
      svc: r.service_guess || r.process || '未知服務', sure: r.process ? '確定' : '推測', state: r.gone_at ? '已消失' : '在聽', stale: !r.gone_at && !!r.is_stale,
      first: (r.first_seen || '').slice(0, 10), last: (r.last_seen || '').slice(0, 16) }))
  const t = kw.value.trim().toLowerCase()
  return t ? all.filter(r => [r.ip, r.hostname, r.process, r.service_guess, String(r.port)].some(v => String(v ?? '').toLowerCase().includes(t))) : all
})
const hostCount = computed(() => new Set(rows.value.map(r => r.ip)).size)

const collecting = ref(false)
async function collect() {
  if (collecting.value) return
  collecting.value = true
  showToast('開始收集服務，連線中…', 'info')
  try {
    const r = await guardedFetch<any>('/api/services/collect', { method: 'POST' })
    const gone = r.hosts.reduce((n: number, h: any) => n + (h.gone || 0), 0)
    const added = r.hosts.reduce((n: number, h: any) => n + (h.added || 0), 0)
    if (r.candidates === 0) showToast('沒有已納管的主機可收——先到 6.1 納管作業把主機納管', 'warn')
    else if (r.status !== 'ok') showToast(`${r.status === 'failed' ? '收集失敗' : r.status === 'empty' ? '沒收到' : '只收到一半'}：${r.summary || `${r.failed.length} 台失敗`}；新增 ${added}、消失 ${gone}`, r.status === 'failed' ? 'error' : 'warn')
    else showToast(`完成：${r.candidates} 台、${r.services} 個服務（新增 ${added}、消失 ${gone}）`, 'success')
    flow.value?.reloadCov?.()
    await load()
  } catch (e: any) { showToast(`收集失敗：${errMsg(e)}`, 'error') } finally { collecting.value = false }
}
// 篩選前有資料（data.items）→ 一律「沒有符合的服務」；卡片／下鑽／對外／關鍵字條件造成的空，要有收到才寫「沒有符合」，沒收到寫「沒收到」
const emptyOf = (cov: CovStatus | null | undefined) => ({ ...emptyProps(cov, { what: '服務', hasBase: (data.value?.items.length ?? 0) > 0,
  queried: drilled.value || !!exposure.value || !!kw.value.trim(), to: collectEntry(canSee) }), ...(busy.value ? { empty: '載入中…', emptyTo: null } : {}) })
const host = (r: any) => (r.asset_serial ? `/v2/machine/${encodeURIComponent(r.asset_serial)}` : null)
</script>

<template>
  <V2InventoryFlow ref="flow" kind="service" no="7.4" title="服務盤點" item-label="服務埠" :extra-tabs="EXTRA">
    <template #extra="{ tab, cov }">
      <template v-if="tab === 'list'">
        <p v-if="err" class="err">{{ err }}</p>
        <template v-else>
          <div class="bar">
            <button v-for="c in CARDS" :key="c.k" type="button" class="chip" :class="{ on: card === c.k }" @click="pick(c.k)">
              {{ c.label }} {{ cov?.k === 'none' ? '—' : data ? (data.summary[c.k] ?? 0) : '…' }}
            </button>
            <InfoNote>已納管主機上正在監聽的服務埠與行程。「確定」＝主機回報了行程名；「推測」＝只有埠號，依常見埠號對照判斷。只綁本機的服務從外面掃不到，跟網路掃描不一樣是正常的。點卡片看是哪幾筆。</InfoNote>
          </div>
          <div class="bar">
            <template v-if="drilled">
              <b>{{ card ? CARDS.find(c => c.k === card)?.label : `埠 ${port}` }}</b>
              <button type="button" class="btn2" @click="clearDrill">看全部</button>
            </template>
            <template v-else>
              <label class="ck"><input v-model="showInfra" type="checkbox"> 顯示管理服務</label>
              <label class="ck"><input v-model="showGone" type="checkbox"> 顯示已消失</label>
            </template>
            <select v-model="exposure" class="fsel" aria-label="對外">
              <option value="">對外：全部</option>
              <option v-for="(l, k) in EXPOSURE" :key="k" :value="k">{{ l }}</option>
            </select>
            <input v-model="kw" class="fin" type="search" placeholder="IP／主機／行程／服務／埠" aria-label="搜尋服務">
            <span class="muted">{{ cov?.k === 'none' ? '沒收到' : `${rows.length} 筆・${hostCount} 台` }}</span>
            <span v-if="data?.summary?.last_run" class="muted" data-test="last-run">上次收集 {{ (data.summary.last_run.started_at || '').slice(0, 16) }}・<b :class="data.summary.last_run.status_effective === 'ok' ? '' : 'c-bad'" data-test="run-status">{{ data.summary.last_run.status_label }}</b><template v-if="data.summary.last_run.status_effective !== 'ok' && data.summary.last_run.summary">（{{ data.summary.last_run.summary }}）</template></span>
            <button v-if="!isViewer" type="button" class="btn" :disabled="collecting" @click="collect">{{ collecting ? '收集中…' : '收集服務' }}</button>
          </div>
          <V2Table :rows="rows" prefix="V" :max="200" v-bind="emptyOf(cov)"
                   :cols="[{ k: 'host', label: '主機', link: host }, { k: 'port', label: '埠', mono: true, link: (r: any) => `/v2/inventory/service?tab=list&port=${r.port}` },
                   { k: 'svc', label: '服務' }, { k: 'exp', label: '對外' }, { k: 'sure', label: '可信度' }, { k: 'state', label: '狀態' }, { k: 'last', label: '資料時間', mono: true }]"
                   :export-cols="[{ k: 'ip', label: 'IP' }, { k: 'proto', label: '協定' }, { k: 'bind', label: '綁定位址' }, { k: 'process', label: '行程' }, { k: 'first', label: '首見' }, { k: 'stale', label: '資料過期', text: (r: any) => (r.stale ? '是' : '') }]">
            <template #cell-host="{ row }"><NuxtLink v-if="host(row)" :to="host(row)!"><b>{{ row.host }}</b></NuxtLink><b v-else>{{ row.host }}</b><div v-if="row.hostname" class="sm mono">{{ row.ip }}</div></template>
            <template #cell-port="{ row }"><NuxtLink :to="`/v2/inventory/service?tab=list&port=${row.port}`"><b>{{ row.port }}</b></NuxtLink><div v-if="row.proto" class="sm">{{ row.proto }}</div></template>
            <template #cell-svc="{ row }"><b>{{ row.svc }}</b><div v-if="row.process && row.process !== row.svc" class="sm">{{ row.process }}</div></template>
            <template #cell-exp="{ row }">{{ row.exp }}<div v-if="row.bind_addr" class="sm mono">{{ row.bind }}</div></template>
            <template #cell-state="{ row }">{{ row.state }} <span v-if="row.stale" class="tg warn">過期</span></template>
          </V2Table>
        </template>
      </template>
    </template>
  </V2InventoryFlow>
</template>

<style scoped>
b.c-bad { color: var(--bad); }
.bar { display: flex; gap: 8px; align-items: center; flex-wrap: wrap; margin-bottom: 8px; font-size: 13px; }
.chip { font-family: inherit; font-size: 12px; padding: 3px 10px; border-radius: 16px; border: 1px solid var(--border-strong); background: var(--card); color: var(--ink-aux); cursor: pointer; }
.chip.on { border-color: var(--brand); color: var(--brand-dark); background: var(--mint); }
.btn { border: 1px solid var(--brand); background: var(--brand); color: var(--type-on); border-radius: 8px; padding: 5px 12px; font-size: 13px; font-family: inherit; cursor: pointer; }
.btn:disabled { opacity: .45; cursor: default; }
.btn2 { border: 1px solid var(--border-strong); background: var(--card); color: var(--ink); border-radius: 8px; padding: 4px 12px; font-size: 13px; font-family: inherit; cursor: pointer; }
.fin { font-family: inherit; font-size: 13px; padding: 5px 10px; border: 1px solid var(--border-strong); border-radius: 8px; background: var(--card); color: var(--ink); min-width: 240px; }
.fsel { font-family: inherit; font-size: 13px; padding: 5px 8px; border: 1px solid var(--border-strong); border-radius: 8px; background: var(--card); color: var(--ink); }
.ck { display: inline-flex; gap: 4px; align-items: center; color: var(--ink-soft); }
.muted { color: var(--muted); font-size: 13px; }
.sm { color: var(--ink-aux); font-size: 12px; }
.tg { display: inline-block; padding: 0 8px; border-radius: 10px; font-size: 12px; }
.tg.warn { background: var(--warn-soft); color: var(--warn-text); }
.err { color: var(--bad); }
</style>
