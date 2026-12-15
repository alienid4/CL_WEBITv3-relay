<script setup lang="ts">
// ⚙ 系統設定 › 資料 › 資料完整度（2.084.8，三層分離 L24）：9.1 待補資料「每台要檢查哪些必填項目」搬來這裡。
// 同一組 API：GET /api/data-fix（items[].required）、PUT /api/data-fix/required（寫入關卡同 9.1，guardedFetch）。只有管理員能改。
const { apiFetch } = useApi()
const { guardedFetch } = useGuardedFetch()
const { showToast } = useToast()
const { isAdmin } = useAuth()
const df = ref<any>(null)
const err = ref('')
const draft = ref<string[]>([])
const busy = ref(false)
async function load() {
  try { df.value = await apiFetch<any>('/api/data-fix'); draft.value = (df.value?.items ?? []).filter((i: any) => i.required).map((i: any) => i.key); err.value = '' } catch (e: any) { err.value = `讀取失敗：${e?.data?.detail ?? e?.message ?? '未知錯誤'}` }
}
onMounted(load)
async function save() {
  busy.value = true
  try {
    await guardedFetch('/api/data-fix/required', { method: 'PUT', body: { items: draft.value } })
    showToast('必填項目已儲存', 'success')
    await load()
  } catch (e: any) { showToast(`儲存失敗：${e?.data?.detail ?? e?.message ?? '未知錯誤'}`, 'error') } finally { busy.value = false }
}
</script>

<template>
  <div>
    <p v-if="err" class="err">{{ err }}</p>
    <form v-else-if="df" class="card" @submit.prevent="save">
      <div class="ct">9.1 待補資料：每台要檢查哪些必填項目<InfoNote>缺一項就列入 9.1「有缺漏」。只有管理員能改；改了 9.1 的完整度分數會跟著重算。</InfoNote></div>
      <label v-for="i in df.items" :key="i.key" class="rq"><input v-model="draft" type="checkbox" :value="i.key" :disabled="!isAdmin || busy"> {{ i.label }}<span v-if="i.physical_only" class="sm">只看實體機</span></label>
      <div v-if="isAdmin" class="bar"><button type="submit" class="btn" :disabled="busy">{{ busy ? '儲存中…' : '儲存' }}</button>
        <NuxtLink to="/v2/datafix" class="lk">回 9.1 待補資料</NuxtLink></div>
    </form>
    <p v-else class="muted">讀取中…</p>
  </div>
</template>

<style scoped>
.card { border: 1px solid var(--border); border-radius: var(--radius); background: var(--card); padding: 10px 14px; }
.ct { font-size: 13px; font-weight: 700; color: var(--ink-soft); margin-bottom: 6px; }
.rq { display: inline-flex; gap: 4px; align-items: center; margin: 4px 14px 4px 0; font-size: 13px; }
.sm { font-size: 11px; color: var(--muted); margin-left: 4px; }
.bar { display: flex; gap: 12px; align-items: center; margin-top: 10px; }
.btn { border: 1px solid var(--brand); background: var(--brand); color: var(--card); border-radius: 8px; padding: 5px 14px; font-size: 13px; font-family: inherit; cursor: pointer; }
.lk { color: var(--link); font-size: 13px; }
.muted { color: var(--muted); font-size: 13px; }
.err { color: var(--bad); font-size: 13px; }
</style>
