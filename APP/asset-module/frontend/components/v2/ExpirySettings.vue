<script setup lang="ts">
// ⚙ 系統設定 → 通知設定 → 到期預警：1.6 到期預警的燈號門檻（/api/expiry/settings，expiry_watch.py）。
// 讀：登入即可；存：管理員（後端擋，操作紀錄同一個交易）。本頁只有門檻，沒有寄送開關（到期預警不寄任何通知）。
const { apiFetch } = useApi()
const { showToast } = useToast()
const errMsg = (e: any) => { const d = e?.data?.detail; return typeof d === 'string' ? d : d?.message ?? e?.message ?? '未知錯誤' }
const st = ref<any>(null)
const remind = ref('')
const canEdit = ref(false)
const err = ref('')
const busy = ref(false)
async function load() {
  err.value = ''
  try {
    const r = await apiFetch<any>('/api/expiry/settings')
    st.value = JSON.parse(JSON.stringify(r.settings)); canEdit.value = !!r.can_edit
    remind.value = st.value.cert.remind.join('、')
  } catch (e: any) { err.value = `設定讀取失敗：${errMsg(e)}` }
}
onMounted(load)
async function save() {
  busy.value = true
  try {
    const rem = remind.value.split(/[、,，\s]+/).filter(Boolean).map(Number)
    const body = { eos: st.value.eos, contract: st.value.contract, cert: { remind: rem, red: st.value.cert.red } }
    const out = await apiFetch<any>('/api/expiry/settings', { method: 'PUT', body })
    st.value = out.settings; remind.value = out.settings.cert.remind.join('、')
    showToast('門檻已存', 'success')
  } catch (e: any) { showToast(`存檔失敗：${errMsg(e)}`, 'error') } finally { busy.value = false }
}
</script>

<template>
  <div class="exs" data-testid="expiry-settings">
    <p v-if="err" class="err">{{ err }} <button type="button" class="mini" @click="load">重試</button></p>
    <p v-else-if="!st" class="muted">讀取中…</p>
    <template v-else>
      <h4>停止支援（EOS）</h4>
      <div class="frm">
        <label>黃燈（天內） <input v-model.number="st.eos.yellow" type="number" min="1" max="3650" :disabled="!canEdit"></label>
        <label>紅燈（天內） <input v-model.number="st.eos.red" type="number" min="1" max="3650" :disabled="!canEdit"></label>
      </div>
      <h4>憑證</h4>
      <div class="frm">
        <label>提醒（天內，可多個） <input v-model="remind" maxlength="40" :disabled="!canEdit"></label>
        <label>紅燈（天內） <input v-model.number="st.cert.red" type="number" min="1" max="3650" :disabled="!canEdit"></label>
      </div>
      <h4>保固／維護合約<InfoNote>合約迄日在「⚙ 系統設定 › 聯絡資訊」手動填，或用「合約匯入」整批匯入。</InfoNote></h4>
      <div class="frm">
        <label>黃燈（天內） <input v-model.number="st.contract.yellow" type="number" min="1" max="3650" :disabled="!canEdit"></label>
        <label>紅燈（天內） <input v-model.number="st.contract.red" type="number" min="1" max="3650" :disabled="!canEdit"></label>
        <NuxtLink class="mini lk" to="/v2/settings?st=contacts&tab=import">合約匯入</NuxtLink>
      </div>
      <div class="frm">
        <button v-if="canEdit" type="button" class="mini pri" :disabled="busy" @click="save">{{ busy ? '存檔中…' : '儲存' }}</button>
        <span v-else class="muted">只有管理員可以修改</span>
        <NuxtLink class="mini lk" to="/v2/expiry">回 1.6 到期預警</NuxtLink>
      </div>
    </template>
  </div>
</template>

<style scoped>
.exs { display: flex; flex-direction: column; gap: 10px; }
.exs h4 { margin: 4px 0 0; font-size: 14px; }
.frm { display: flex; gap: 12px; flex-wrap: wrap; align-items: center; font-size: 13px; }
.frm input { font-family: inherit; font-size: 13px; padding: 2px 6px; width: 90px; border: 1px solid var(--border-strong); border-radius: 6px; }
.mini { font-family: inherit; font-size: 12px; padding: 2px 10px; border-radius: 6px; border: 1px solid var(--border-strong); background: var(--card); color: var(--ink); cursor: pointer; text-decoration: none; }
.mini.pri { background: var(--brand); color: var(--type-on); border-color: var(--brand); }
.muted { color: var(--muted); font-size: 13px; }
.err { color: var(--bad); font-size: 13px; }
</style>
