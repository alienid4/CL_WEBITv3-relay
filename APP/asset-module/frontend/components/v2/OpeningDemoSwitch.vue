<script setup lang="ts">
// S06（2026-12-15）開盤尖峰示範開關：放在「⚙ 系統設定 › 收集 › 外部整合 › 中繼匯入」底下（開盤尖峰真資料目前走中繼）。
// 開了之後，1.1 今日概況在「今天沒有真資料、也沒有上一筆真資料」時，開盤尖峰區改用假主機 demo-esxi-* 顯示 Top10（標「示範」）。
// 假資料只在後端記憶體算、不寫任何 opening 表；關掉＝清除。管理員才能改，改了留紀錄（誰、何時）。
interface St { on: boolean; by: string | null; at: string | null; can_edit: boolean }
const { apiFetch } = useApi()
const { showToast } = useToast()
const errMsg = (e: any) => { const d = e?.data?.detail; return typeof d === 'string' ? d : d?.message ?? e?.message ?? '未知錯誤' }
const st = ref<St | null>(null)
const err = ref('')
const busy = ref(false)
const on = ref(false)
async function load() {
  err.value = ''
  try { st.value = await apiFetch<St>('/api/v2/opening/demo'); on.value = st.value.on }
  catch (e: any) { err.value = `讀取失敗：${errMsg(e)}` }
}
onMounted(load)
async function toggle() {
  busy.value = true
  try {
    st.value = await apiFetch<St>('/api/v2/opening/demo', { method: 'PUT', body: { on: on.value } })
    showToast(on.value ? '已開啟開盤尖峰示範（1.1 今日概況重新整理後看得到）' : '已關閉開盤尖峰示範', 'success')
  } catch (e: any) { on.value = !on.value; showToast(`沒有改成功：${errMsg(e)}`, 'error') } finally { busy.value = false }
}
</script>

<template>
  <div class="ods" data-testid="opening-demo">
    <div class="hd"><b>開盤尖峰示範</b>
      <InfoNote>真資料（Aria 每日 VMware 快照）還沒開之前，先用假主機 demo-esxi-* 看 1.1 今日概況「開盤尖峰 Top10」的長相。只在今天沒有真資料、也沒有上一筆真資料時才顯示，畫面標「示範」；真資料一到自動換掉。假資料只在記憶體計算，不寫進資料庫、不發 Teams、不算進任何統計；關掉就清除。</InfoNote>
    </div>
    <p v-if="err" class="err">{{ err }}</p>
    <template v-else-if="st">
      <label v-if="st.can_edit" class="chk"><input v-model="on" type="checkbox" :disabled="busy" aria-label="開盤尖峰示範" @change="toggle"> 開啟</label>
      <span v-else>{{ st.on ? '開啟' : '關閉' }}</span>
      <span v-if="st.at" class="muted">{{ st.by }}・{{ st.at }}</span>
    </template>
  </div>
</template>

<style scoped>
.ods { display: flex; align-items: center; gap: 12px; flex-wrap: wrap; border-top: 1px dashed var(--line); padding-top: 10px; font-size: 14px; }
.hd { display: flex; align-items: center; gap: 6px; }
.chk { display: inline-flex; align-items: center; gap: 6px; }
.muted { color: var(--ink-aux); font-size: 13px; }
.err { color: var(--bad); margin: 0; }
</style>
