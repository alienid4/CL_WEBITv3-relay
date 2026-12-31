<script setup lang="ts">
// 每週自動範圍漏斗的下鑽清單（W-U96b；診斷層）：GET /api/collect/dispatch/weekly?detail=<類別>（只限管理員，後端留大量讀取紀錄）。
// params 有給＝用設定頁上還沒存的值（envs、advice_managed）；沒給＝用已存設定。
// 上方「找位址」＝detail=find&ip=…，直接回答這個位址落在哪一類。表格用共用 V2Table（排序、搜尋、匯出目前畫面）。
const props = defineProps<{ kind: string; params?: { envs: string; advice_managed: boolean } | null }>()
const emit = defineEmits<{ close: [] }>()
const { apiFetch } = useApi()
const errMsg = (e: any) => { const x = e?.data?.detail; return typeof x === 'string' ? x : x?.message ?? e?.message ?? '未知錯誤' }

interface Item { ip: string; envs: string; why: string; text?: string; seg_id?: number | null; purpose?: string }
const data = ref<{ label: string; total: number; items: Item[]; available: boolean; note?: string; baseline_at?: string | null } | null>(null)
const err = ref('')
const q = computed(() => {
  const p = props.params
  return p ? `&envs=${encodeURIComponent(p.envs)}&advice_managed=${p.advice_managed ? 1 : 0}` : ''
})
async function load() {
  err.value = ''
  data.value = null
  try { data.value = await apiFetch<any>(`/api/collect/dispatch/weekly?detail=${props.kind}${q.value}`) }
  catch (e: any) { err.value = `清單讀取失敗：${errMsg(e)}` }
}
const SEG = computed(() => ['unparsed', 'ipv6_segments'].includes(props.kind))
const cols = computed(() => SEG.value
  ? [{ k: 'why', label: '種類' }, { k: 'text', label: '原文' }, { k: 'envs', label: '機房' }, { k: 'purpose', label: '用途' },
     { k: 'seg', label: '網段配置表', text: (r: Item) => (r.seg_id ? '去改' : '—'), link: (r: Item) => (r.seg_id ? '/v2/settings?st=segments' : null) }]
  : [{ k: 'ip', label: '位址', mono: true }, { k: 'envs', label: '環境' }, { k: 'why', label: '原因' }])

// 找位址
const findIp = ref('')
const found = ref<{ ip: string; registered: boolean; hits: { kind: string; label: string; why: string }[] } | null>(null)
const findErr = ref('')
async function find() {
  findErr.value = ''
  found.value = null
  const ip = findIp.value.trim()
  if (!ip) return
  try { found.value = await apiFetch<any>(`/api/collect/dispatch/weekly?detail=find&ip=${encodeURIComponent(ip)}${q.value}`) }
  catch (e: any) { findErr.value = `查詢失敗：${errMsg(e)}` }
}
watch(() => props.kind, load)
onMounted(load)
</script>

<template>
  <div class="mask" @click.self="emit('close')">
    <aside class="drawer" data-test="weekly-drawer" role="dialog" aria-modal="true">
      <div class="hd">
        <b>{{ data?.label ?? '清單' }}</b>
        <span v-if="data" class="muted">{{ data.total }} 筆<template v-if="params">（試算值）</template></span>
        <button type="button" class="x" aria-label="關閉" @click="emit('close')">×</button>
      </div>
      <form class="row" @submit.prevent="find">
        <input v-model="findIp" class="in" placeholder="10.99.1.5" aria-label="找位址" data-test="weekly-find-ip">
        <button type="submit" class="btn ghost">找位址</button>
        <span v-if="found && !found.registered" class="muted" data-test="weekly-find-result">沒有現役登記</span>
        <span v-else-if="found" data-test="weekly-find-result">{{ found.hits.map(h => `${h.label}${h.why ? `（${h.why}）` : ''}`).join('、') || '登記了，但不在任何一類' }}</span>
      </form>
      <p v-if="findErr" class="err">{{ findErr }}</p>
      <p v-if="err" class="err">{{ err }}</p>
      <p v-else-if="data && !data.available" class="muted" data-test="weekly-no-snapshot">{{ data.note }}</p>
      <V2Table v-else-if="data" :rows="data.items" :cols="cols" prefix="W" empty="沒有" :export-name="`每週收集_${data.label}`" />
      <p v-else class="muted">讀取中…</p>
    </aside>
  </div>
</template>

<style scoped>
.mask { position: fixed; inset: 0; background: rgba(0, 0, 0, .25); z-index: 50; display: flex; justify-content: flex-end; }
.drawer { width: min(720px, 96vw); height: 100%; overflow: auto; background: var(--card); border-left: 1px solid var(--border); padding: 12px 16px; }
.hd { display: flex; gap: 10px; align-items: center; margin-bottom: 8px; font-size: 14px; }
.x { margin-left: auto; border: 0; background: none; font-size: 20px; cursor: pointer; color: var(--ink-soft); }
.row { display: flex; gap: 8px; align-items: center; flex-wrap: wrap; font-size: 13px; margin-bottom: 8px; }
.in { font-family: inherit; font-size: 13px; padding: 4px 8px; border: 1px solid var(--border-strong); border-radius: 6px; background: var(--card); color: var(--ink); }
.btn { border: 1px solid var(--brand); border-radius: 8px; padding: 4px 12px; font-size: 13px; font-family: inherit; cursor: pointer; }
.btn.ghost { background: var(--card); color: var(--brand); }
.err { color: var(--bad); font-size: 13px; }
.muted { color: var(--muted); font-size: 12.5px; }
</style>
