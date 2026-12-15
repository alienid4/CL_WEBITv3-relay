<script setup lang="ts">
// ⚙ 系統設定 → 通知設定 → 追蹤逾期升級（2026-12-04 戰情室第 3 線）。API：/api/v2/track/escalate-settings（GET 登入、PUT 管理員＋稽核）。
// 通知預設關閉；關著時 1.4 追蹤處理照樣標「逾期」，只是不送 Teams。送出走 Teams 通知設定的同一個頻道。
interface Cfg { enabled: boolean; workdays: number; supervisor: string; can_edit: boolean }
const { apiFetch } = useApi()
const { showToast } = useToast()
const cfg = ref<Cfg | null>(null)
const form = reactive({ enabled: false, workdays: 2, supervisor: '' })
const err = ref('')
const busy = ref(false)
const errMsg = (e: any) => { const d = e?.data?.detail; return typeof d === 'string' ? d : e?.message ?? '未知錯誤' }
async function load() {
  try { cfg.value = await apiFetch<Cfg>('/api/v2/track/escalate-settings'); Object.assign(form, { enabled: cfg.value.enabled, workdays: cfg.value.workdays, supervisor: cfg.value.supervisor }); err.value = '' } catch (e: any) { err.value = `載入失敗：${errMsg(e)}` }
}
onMounted(load)
async function save() {
  busy.value = true
  try { await apiFetch('/api/v2/track/escalate-settings', { method: 'PUT', body: { ...form } }); showToast('已儲存', 'success'); await load() } catch (e: any) { showToast(`儲存失敗：${errMsg(e)}`, 'error', 12000) } finally { busy.value = false }
}
</script>

<template>
  <div class="panel" data-testid="track-esc-settings">
    <div class="hd"><b>追蹤逾期升級</b>
      <InfoNote>1.4 追蹤處理裡等級「高」的項目，從第一次出現起滿設定的工作日數（週末、休市日不算）還沒轉綠、也沒有標「觀察中／待再檢查」＝逾期，畫面標紅。通知開著時，排程每小時把新逾期的合成一則送到 Teams 通知設定的頻道，同一項只送一次；關著時不送，之後打開也不補發舊的。</InfoNote>
    </div>
    <p v-if="err" class="err">{{ err }}</p>
    <div v-if="cfg" class="grid">
      <label>通知</label>
      <label class="sw"><input v-model="form.enabled" type="checkbox" :disabled="!cfg.can_edit || busy" data-testid="esc-switch"> {{ form.enabled ? '開啟' : '關閉' }}</label>
      <label for="esc-wd">逾期工作日數</label>
      <input id="esc-wd" v-model.number="form.workdays" type="number" min="1" max="10" :disabled="!cfg.can_edit || busy">
      <label for="esc-sv">主管</label>
      <input id="esc-sv" v-model="form.supervisor" type="text" maxlength="100" placeholder="例：系統部 王科長" :disabled="!cfg.can_edit || busy">
      <span />
      <div><button v-if="cfg.can_edit" type="button" class="btn" :disabled="busy" data-testid="esc-save" @click="save">儲存</button><span v-else class="muted">只有管理員能改</span></div>
    </div>
  </div>
</template>

<style scoped>
.panel { display: flex; flex-direction: column; gap: 10px; }
.hd { display: flex; gap: 6px; align-items: center; }
.err { color: var(--bad); }
.muted { color: var(--muted); font-size: 13px; }
.grid { display: grid; grid-template-columns: 140px minmax(200px, 360px); gap: 10px 12px; align-items: center; font-size: 14px; }
.grid input[type=number], .grid input[type=text] { border: 1px solid var(--border); border-radius: 8px; padding: 6px 10px; font-family: inherit; }
.sw { display: flex; gap: 6px; align-items: center; }
.btn { font-family: inherit; font-size: 13px; padding: 4px 14px; border-radius: 8px; border: 1px solid var(--brand); background: var(--brand); color: var(--type-on); cursor: pointer; }
</style>
