<script setup lang="ts">
// ⚙ 系統設定 › 收集 › 收集身分 › 設備範圍（U139，2026-12-20）：6.2 設備收集三層範圍的兩個開關。設定全在這裡，6.2 操作畫面不放開關。
// API：GET／PUT /api/device-scope/settings（PUT 管理員、後端留稽核、寫入後讀回確認）。兩個開關沒有設定值時都是開（2026-12-30），管理員可關。
// 從 6.2 某個頁籤過來（?from=san|hmc|flash|vios|fabric）時，「‹ 回 6.2 設備收集」會回到原頁籤。
const { apiFetch } = useApi()
const { showToast } = useToast()
const route = useRoute()
const errMsg = (e: any) => { const d = e?.data?.detail; return typeof d === 'string' ? d : d?.message ?? e?.message ?? '請稍後重試' }

const form = reactive({ device_scope_layers: true, existence_device_evidence: true })
const loadErr = ref('')
const saving = ref(false)
const saved = ref<{ device_scope_layers: boolean; existence_device_evidence: boolean } | null>(null)
const dirty = computed(() => !!saved.value && (form.device_scope_layers !== saved.value.device_scope_layers || form.existence_device_evidence !== saved.value.existence_device_evidence))
const from = computed(() => (typeof route.query.from === 'string' && /^[a-z]+$/.test(route.query.from) ? route.query.from : ''))
const backTo = computed(() => (from.value ? `/v2/collect?tab=${from.value}` : '/v2/collect'))

async function load() {
  try {
    const r = await apiFetch<any>('/api/device-scope/settings')
    form.device_scope_layers = !!r.device_scope_layers; form.existence_device_evidence = !!r.existence_device_evidence
    saved.value = { device_scope_layers: form.device_scope_layers, existence_device_evidence: form.existence_device_evidence }
    loadErr.value = ''
  } catch (e: any) { loadErr.value = `設定載入失敗：${errMsg(e)}` }
}
onMounted(load)
async function save() {
  saving.value = true
  try {
    await apiFetch('/api/device-scope/settings', { method: 'PUT', body: { ...form } })
    showToast('已儲存設備範圍設定（操作紀錄已留）', 'success')
    await load()
  } catch (e: any) { showToast(`沒有儲存：${errMsg(e)}`, 'error', 12000) } finally { saving.value = false }
}
</script>

<template>
  <div data-test="device-scope-settings">
    <div class="bar"><NuxtLink :to="backTo" data-test="ds-back">‹ 回 6.2 設備收集</NuxtLink><b>設備範圍</b></div>
    <p v-if="loadErr" class="err" data-test="ds-err">{{ loadErr }}</p>
    <form class="form" @submit.prevent="save">
      <label class="ck"><input v-model="form.device_scope_layers" type="checkbox" data-test="ds-layers"> 6.2 分三層顯示
        <InfoNote>開：6.2 的 SAN 交換器、HMC、IBM FlashSystem、VIOS 四個頁籤，母體改成「現役設備」（排除退役、合併同一台登記多列），並分成在用／待確認／疑似沒在用；
          頁首只算待處理（在用＋待確認），疑似沒在用不進要你處理，點得開看依據，也可以人工確認。關：四個頁籤與改前完全一樣。預設開。</InfoNote></label>
      <label class="ck"><input v-model="form.existence_device_evidence" type="checkbox" data-test="ds-evidence"> 設備收集與測連線算全站存在證據
        <InfoNote>開：6.2 收集成功、或測連線／收集嘗試 30 天內有主機回應，算「有主機回應」的存在證據（存在等級多一級「設備收集或測連線 30 天內有主機回應」，比掃描與納管弱）；
          這會讓全站「疑似下線」台數與月報跟著變少。關：全站存在性與改前逐欄相同。預設開。</InfoNote></label>
      <div class="acts"><button type="submit" class="btn" :disabled="saving || !dirty" data-test="ds-save">{{ saving ? '儲存中…' : '儲存' }}</button></div>
    </form>
  </div>
</template>

<style scoped>
.bar { display: flex; gap: 10px; align-items: center; flex-wrap: wrap; margin-bottom: 10px; font-size: 13px; }
.form { display: flex; flex-direction: column; gap: 12px; font-size: 13px; margin-bottom: 10px; }
.ck { display: flex; align-items: center; gap: 6px; }
.acts { display: flex; gap: 8px; }
.btn { border: 1px solid var(--brand); background: var(--brand); color: var(--type-on); border-radius: 8px; padding: 5px 14px; font-size: 13px; font-family: inherit; cursor: pointer; }
.btn:disabled { opacity: .5; cursor: default; }
.err { color: var(--bad); font-size: 13px; }
</style>
