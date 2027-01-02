<script setup lang="ts">
// 6.2 設備收集四個頁籤共用（U121，2026-12-17）：「測連線」按鈕＋「連線狀況」篩選（網址 rc=）。
// POST /api/device-reach/test（管理員；盤中要本人輸入 Y＝useApi 統一處理）：只對收集用的埠做一次 TCP 連線，不登入、不送指令。
// 畫面只放觀測到的事實；可能原因收在註裡（不寫「被防火牆擋」這種結論）。
import { REACH_LABEL, REACH_ORDER, NOT_TESTED, reachKey } from '~/utils/deviceReach'
import { useElapsed } from '~/composables/useElapsed'

const props = defineProps<{ kind: string; targets: string[]; rows: any[]; limit?: number | null; port?: number | null; picked?: boolean; scoped?: boolean }>()
const emit = defineEmits<{ done: [] }>()
const { apiFetch } = useApi()
const { showToast } = useToast()
const route = useRoute()
const { isAdmin } = useAuth()
const errMsg = (e: any) => { const d = e?.data?.detail; return typeof d === 'string' ? d : d?.message ?? e?.message ?? '未知錯誤' }

const testing = ref(false)
const el = useElapsed()
async function run() {
  if (!props.targets.length || testing.value) return
  testing.value = true; el.start()
  try {
    const r = await apiFetch<any>('/api/device-reach/test', { method: 'POST', body: { kind: props.kind, ips: props.targets }, quietTarget: `${props.targets.length} 台（只測連線、不登入）` })
    const counts: Record<string, number> = {}
    for (const it of r.items ?? []) counts[it.label] = (counts[it.label] ?? 0) + 1
    const parts = Object.entries(counts).map(([k, v]) => `${k} ${v}`)
    if ((r.skipped ?? []).length) parts.push(`沒測 ${r.skipped.length}（${r.skipped[0].reason}${r.skipped.length > 1 ? '…' : ''}）`)
    if (r.stopped) parts.push(`進盤中停止：已測 ${r.stopped.tested}／${r.stopped.total} 台`)
    showToast(`測連線：${parts.join('、') || '沒有結果'}`, counts['可連'] === (r.items ?? []).length && !(r.skipped ?? []).length && !r.stopped ? 'success' : 'warn', 10000)
    emit('done')
  } catch (e: any) {
    if (e?.cancelled) return                         // 盤中按了取消：當沒按（useApi 的約定）
    showToast(`測連線失敗：${errMsg(e)}`, 'error', 10000)
  } finally { testing.value = false; el.stop() }
}

const rc = computed(() => (typeof route.query.rc === 'string' ? route.query.rc : ''))
const chips = computed(() => {
  const n: Record<string, number> = {}
  for (const r of props.rows) { const k = reachKey(r); n[k] = (n[k] ?? 0) + 1 }
  return REACH_ORDER.filter(k => n[k] || rc.value === k).map(k => ({ k, label: k === 'none' ? NOT_TESTED : REACH_LABEL[k], n: n[k] ?? 0 }))
})
const to = (k: string) => ({ path: (route as any).path || '/v2/collect', query: Object.fromEntries(Object.entries({ ...route.query, rc: k || undefined }).filter(([, v]) => v)) })
</script>

<template>
  <span class="reachbar" data-test="reachbar">
    <button v-if="isAdmin" type="button" class="btn2" data-test="reach-test" :disabled="testing || !targets.length" @click="run">
      {{ testing ? `測連線中… 已等 ${el.sec.value} 秒` : scoped ? `測這 ${targets.length} 台連線` : `測連線（${picked ? '勾選 ' : ''}${targets.length}）` }}</button>
    <span class="lab">連線</span>
    <NuxtLink :to="to('')" class="chip" :class="{ on: !rc }">全部</NuxtLink>
    <NuxtLink v-for="c in chips" :key="c.k" :to="to(c.k)" class="chip" :class="{ on: rc === c.k }" :data-test="`rc-${c.k}`">{{ c.label }} {{ c.n }}</NuxtLink>
    <InfoNote>測連線＝對收集用的埠（{{ port ?? 22 }}）做一次 TCP 連線，連上就關：不登入、不送指令；每台最多等 {{ limit ?? '—' }} 秒，盤中要輸入 Y。
      可能原因（只是可能，畫面只寫看到的事）：目的埠沒回應＝送出去沒有回音，常見是防火牆沒開通，也可能是設備關機、位址錯、回程路由；
      目的埠回拒絕＝線路有回應，多半是那個埠沒開服務，也可能是防火牆用拒絕回覆；路由不通＝收集端到不了那一段網路；名稱解析不到＝位址查不到。
      沒開通時可改用離線匯入。</InfoNote>
  </span>
</template>

<style scoped>
.reachbar { display: inline-flex; gap: 6px; align-items: center; flex-wrap: wrap; }
.lab { color: var(--ink-aux); font-size: 12px; margin-left: 4px; }
.btn2 { font-family: inherit; font-size: 13px; padding: 4px 12px; border-radius: 8px; border: 1px solid var(--border-strong); background: var(--card); cursor: pointer; }
.btn2:disabled { opacity: .5; cursor: default; }
.chip { border: 1px solid var(--border); border-radius: 999px; padding: 2px 10px; color: var(--ink-soft); text-decoration: none; font-size: 12px; }
.chip.on { border-color: var(--brand); background: var(--mint); color: var(--brand-dark); font-weight: 600; }
</style>
