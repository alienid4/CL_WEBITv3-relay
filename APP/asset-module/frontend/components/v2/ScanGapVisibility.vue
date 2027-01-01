<script setup lang="ts">
// ⚙ 系統設定 › 收集 › 掃描可見環境（2.084.16，三層分離 M16）：6.1「掃描缺口」的「掃描機看得到哪些環境」搬來這裡。
// 同一組 API：GET /api/reports/scan-gaps（environments、visible_environments）、PUT /api/reports/scan-gaps/visibility（寫入關卡同 6.1）。
const { apiFetch } = useApi()
const { guardedFetch } = useGuardedFetch()
const { showToast } = useToast()
const { isViewer } = useAuth()
const gaps = ref<any>(null)
const err = ref('')
const visBusy = ref(false)
async function load() {
  try { gaps.value = await apiFetch<any>('/api/reports/scan-gaps'); err.value = '' } catch (e: any) { err.value = `讀取失敗：${e?.data?.detail ?? e?.message ?? '未知錯誤'}` }
}
onMounted(load)
async function toggleGapEnv(env: string) {
  if (!gaps.value || visBusy.value) return
  const cur = new Set<string>(gaps.value.visible_environments ?? [])
  cur.has(env) ? cur.delete(env) : cur.add(env)
  visBusy.value = true
  try {
    await guardedFetch('/api/reports/scan-gaps/visibility', { method: 'PUT', body: { environments: [...cur] } })
    await load()
  } catch (e: any) { showToast(`設定失敗：${e?.data?.detail ?? e?.message ?? '未知錯誤'}`, 'error') } finally { visBusy.value = false }
}
</script>

<template>
  <div>
    <p v-if="err" class="err">{{ err }}</p>
    <div v-else-if="gaps" class="card" data-test="gap-env-set">
      <div class="ct">掃描機看得到的環境<InfoNote>點環境切換「看得到／看不到」。沒設定＝不替你假設，全部一起列；設了之後，看不到的環境掃不到算「預期不通」，不算掃描缺口、不佔防火牆申請名單（6.1 掃描缺口頁籤）。</InfoNote></div>
      <div class="bar">
        <template v-if="!isViewer"><button v-for="e in gaps.environments" :key="e" type="button" class="chip" :class="{ on: (gaps.visible_environments ?? []).includes(e) }" :disabled="visBusy" @click="toggleGapEnv(e)">{{ e }}</button></template>
        <span v-else-if="gaps.visible_environments?.length">{{ gaps.visible_environments.join('、') }}</span>
        <span v-if="!gaps.visible_environments?.length" class="muted">未設定（全部環境一起列）</span>
      </div>
      <p class="muted"><NuxtLink to="/v2/onboard?tab=gaps">回 6.1 掃描缺口</NuxtLink></p>
    </div>
    <p v-else class="muted">讀取中…</p>
  </div>
</template>

<style scoped>
.card { border: 1px solid var(--border); border-radius: var(--radius); background: var(--card); padding: 10px 14px; }
.ct { font-size: 13px; font-weight: 700; color: var(--ink-soft); margin-bottom: 6px; }
.bar { display: flex; gap: 8px; align-items: center; flex-wrap: wrap; font-size: 13px; }
.chip { font-family: inherit; font-size: 12px; padding: 3px 10px; border-radius: 16px; border: 1px solid var(--border-strong); background: var(--card); color: var(--ink-aux); cursor: pointer; }
.chip.on { border-color: var(--brand); background: var(--brand); color: var(--card); }
.muted { color: var(--muted); font-size: 13px; }
.err { color: var(--bad); font-size: 13px; }
</style>
