<script setup lang="ts">
// ⚙ 系統設定 › 通知 › 告警門檻（2.084.12，三層分離 H4）：全站「需要注意」三個門檻，原本夾在每台主機頁的「例行時段」裡。
// GET／PUT /api/v2/routine-settings（PUT 限管理員、寫入關卡與稽核照舊）。
const { apiFetch } = useApi()
const { showToast } = useToast()
const d = ref<any>(null)
const err = ref('')
const busy = ref(false)
const f = reactive({ attention_min: 10, attention_open_min: 5, longterm_hours: 24 })
async function load() {
  try { d.value = await apiFetch<any>('/api/v2/routine-settings'); Object.assign(f, { attention_min: d.value.attention_min, attention_open_min: d.value.attention_open_min, longterm_hours: d.value.longterm_hours }); err.value = '' } catch (e: any) { err.value = `讀取失敗：${e?.data?.detail ?? e?.message ?? '未知錯誤'}` }
}
onMounted(load)
async function save() {
  busy.value = true
  try {
    await apiFetch('/api/v2/routine-settings', { method: 'PUT', body: { attention_min: Number(f.attention_min), attention_open_min: Number(f.attention_open_min), longterm_hours: Number(f.longterm_hours) } })
    showToast('已儲存門檻', 'success')
    await load()
  } catch (e: any) { showToast(`失敗：${e?.data?.detail ?? e?.message ?? '未知錯誤'}`, 'error') } finally { busy.value = false }
}
</script>

<template>
  <div>
    <p v-if="err" class="err">{{ err }}</p>
    <div v-else-if="d" class="card" data-testid="att-set">
      <div class="ct">告警「需要注意」門檻（全站）<InfoNote>斷線滿這麼多分鐘還沒恢復，就列進 1.1「需要注意」與夜間速查；開盤時段門檻較短。長期未恢復＝超過這麼多小時還沒恢復，另列長期。主機自己的例行時段（例如每天固定重開）在主機頁「例行時段」登記，不影響這裡。</InfoNote></div>
      <div class="bar">
        <label>非開盤 <input v-model.number="f.attention_min" type="number" min="0" max="240" class="num" :disabled="!d.can_edit" aria-label="非開盤需要注意門檻（分鐘）"> 分</label>
        <label>開盤 <input v-model.number="f.attention_open_min" type="number" min="0" max="240" class="num" :disabled="!d.can_edit" aria-label="開盤需要注意門檻（分鐘）"> 分</label>
        <label>長期未恢復 <input v-model.number="f.longterm_hours" type="number" min="1" max="720" class="num" :disabled="!d.can_edit" aria-label="長期未恢復（小時）"> 小時</label>
        <button v-if="d.can_edit" type="button" class="btn" :disabled="busy" @click="save">儲存</button>
        <span v-else class="muted">只有管理員能改</span>
      </div>
    </div>
    <p v-else class="muted">讀取中…</p>
  </div>
</template>

<style scoped>
.card { border: 1px solid var(--border); border-radius: var(--radius); background: var(--card); padding: 10px 14px; }
.ct { font-size: 13px; font-weight: 700; color: var(--ink-soft); margin-bottom: 6px; }
.bar { display: flex; gap: 12px; align-items: center; flex-wrap: wrap; font-size: 13px; }
.num { width: 70px; font: inherit; padding: 3px 6px; border: 1px solid var(--border-strong); border-radius: 6px; }
.btn { border: 1px solid var(--brand); background: var(--brand); color: var(--card); border-radius: 8px; padding: 4px 12px; font-size: 13px; font-family: inherit; cursor: pointer; }
.muted { color: var(--muted); font-size: 13px; }
.err { color: var(--bad); font-size: 13px; }
</style>
