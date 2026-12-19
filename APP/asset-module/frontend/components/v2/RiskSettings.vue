<script setup lang="ts">
// ⚙ 系統設定 › 系統 › 設備風險（2.084.11，三層分離 M8／M9）：1.3 的「逾期未重開機門檻」與「目錄清理夜間自動掃描」搬來這裡。
// 同一組 API、同一個寫入關卡：PUT /api/risk/settings（uptime_days）、PUT /api/housekeeping/night（enabled，先確認）。1.3 只留狀態與 ⚙ 連結。
import { nightConfirmText } from '~/utils/hkCandidates'
const { apiFetch } = useApi()
const { guardedFetch } = useGuardedFetch()
const { showToast } = useToast()
const { isViewer } = useAuth()
const risk = ref<any>(null)
const hk = ref<any>(null)
const err = ref('')
const setDraft = reactive({ uptime_days: 365 })
const setBusy = ref(false)
const nightBusy = ref(false)
const night = computed(() => hk.value?.night ?? null)
// G9 SAN 資料過舊門檻（2.107.0）
const san = ref<any>(null)
const sanDraft = reactive({ online: 14, offline: 7 })
const sanBusy = ref(false)
async function load() {
  const fails: string[] = []
  try { risk.value = await apiFetch<any>('/api/risk'); setDraft.uptime_days = Number(risk.value?.settings?.uptime_days ?? 365) } catch (e: any) { fails.push(`設備風險：${e?.data?.detail ?? e?.message ?? '未知錯誤'}`) }
  try { hk.value = await apiFetch<any>('/api/housekeeping/overview') } catch (e: any) { fails.push(`目錄清理：${e?.data?.detail ?? e?.message ?? '未知錯誤'}`) }
  try { san.value = await apiFetch<any>('/api/v2/san-impact/settings'); Object.assign(sanDraft, san.value.settings) } catch (e: any) { fails.push(`SAN 資料過舊門檻：${e?.data?.detail ?? e?.message ?? '未知錯誤'}`) }
  err.value = fails.join('；')
}
async function saveSan() {
  sanBusy.value = true
  try {
    await guardedFetch('/api/v2/san-impact/settings', { method: 'PUT', body: { ...sanDraft } })
    showToast('門檻已儲存', 'success')
    await load()
  } catch (e: any) { showToast(`儲存失敗：${e?.data?.detail ?? e?.message ?? '未知錯誤'}`, 'error') } finally { sanBusy.value = false }
}
onMounted(load)
async function saveSet() {
  setBusy.value = true
  try {
    await guardedFetch('/api/risk/settings', { method: 'PUT', body: { ...setDraft } })
    showToast('門檻已儲存', 'success')
    await load()
  } catch (e: any) { showToast(`儲存失敗：${e?.data?.detail ?? e?.message ?? '未知錯誤'}`, 'error') } finally { setBusy.value = false }
}
async function toggleNight() {
  const on = !night.value?.enabled
  if (!window.confirm(nightConfirmText(on))) return
  nightBusy.value = true
  try {
    await guardedFetch('/api/housekeeping/night', { method: 'PUT', body: { enabled: on } })
    showToast(on ? '已打開夜間自動掃描' : '已關閉夜間自動掃描', 'success')
    await load()
  } catch (e: any) { showToast(`沒有改成：${e?.data?.detail ?? e?.message ?? '未知錯誤'}`, 'error') } finally { nightBusy.value = false }
}
</script>

<template>
  <div>
    <p v-if="err" class="err">{{ err }}</p>
    <div v-if="risk && !isViewer" class="card" data-testid="risk-uptime-set">
      <div class="ct">1.3 逾期未重開機門檻<InfoNote>只有管理員能改。改了馬上套用到 1.3「逾期未重開機」的判斷。磁碟用量全站固定：使用率 80% 以上列「處理」、90% 以上列「高」。</InfoNote></div>
      <form class="bar" @submit.prevent="saveSet">
        <label>逾期未重開機（天）<input v-model.number="setDraft.uptime_days" type="number" min="1" max="3650" class="num"></label>
        <button type="submit" class="btn" :disabled="setBusy">{{ setBusy ? '儲存中…' : '儲存' }}</button>
        <span class="muted">目前 {{ risk.settings?.uptime_days }} 天</span>
      </form>
    </div>
    <div v-if="night && hk?.can_edit && !isViewer" class="card" data-testid="hk-night-set">
      <div class="ct">1.3 目錄清理：夜間自動掃描<InfoNote>{{ night.window }}；只掃描、不刪檔。開關要先確認。</InfoNote></div>
      <div class="bar">
        <span>目前：<b>{{ night.enabled ? '開啟' : '關閉' }}</b><span v-if="night.changed_by" class="muted">（{{ night.changed_by }}，{{ night.changed_at }}）</span></span>
        <button type="button" class="btn2" :disabled="nightBusy" @click="toggleNight">{{ night.enabled ? '關閉' : '開啟' }}</button>
      </div>
    </div>
    <div v-if="san?.settings && !isViewer" class="card" data-testid="san-stale-set">
      <div class="ct">1.3 SAN 單點、4.1 SAN 影響：資料過舊門檻<InfoNote>路徑上任一段（AIX 磁碟路徑、HBA、HMC、VIOS、SAN 交換器、儲存埠）收集時間超過門檻，該段變灰、判定改「資料不足」，不亮紅燈也不說不受影響；有資料卻沒有收集時間也算過舊。離線匯入預設 7 天（定案 R12），線上收集預設 14 天。</InfoNote></div>
      <form class="bar" @submit.prevent="saveSan">
        <label>線上收集（天）<input v-model.number="sanDraft.online" type="number" min="1" max="3650" class="num" :disabled="!san.can_edit"></label>
        <label>離線匯入（天）<input v-model.number="sanDraft.offline" type="number" min="1" max="3650" class="num" :disabled="!san.can_edit"></label>
        <button v-if="san.can_edit" type="submit" class="btn" :disabled="sanBusy">{{ sanBusy ? '儲存中…' : '儲存' }}</button>
        <span v-else class="muted">只有管理員可以修改</span>
        <span class="muted">目前 {{ san.settings.online }}／{{ san.settings.offline }} 天</span>
      </form>
    </div>
    <p class="muted"><NuxtLink to="/v2/risk">回 1.3 設備風險</NuxtLink></p>
  </div>
</template>

<style scoped>
.card { border: 1px solid var(--border); border-radius: var(--radius); background: var(--card); padding: 10px 14px; margin-bottom: 12px; }
.ct { font-size: 13px; font-weight: 700; color: var(--ink-soft); margin-bottom: 6px; }
.bar { display: flex; gap: 10px; align-items: center; flex-wrap: wrap; font-size: 13px; }
.num { width: 90px; font: inherit; padding: 3px 6px; border: 1px solid var(--border-strong); border-radius: 6px; }
.btn { border: 1px solid var(--brand); background: var(--brand); color: var(--card); border-radius: 8px; padding: 4px 12px; font-size: 13px; font-family: inherit; cursor: pointer; }
.btn2 { border: 1px solid var(--border-strong); background: var(--card); color: var(--ink); border-radius: 8px; padding: 4px 12px; font-size: 13px; font-family: inherit; cursor: pointer; }
.muted { color: var(--muted); font-size: 13px; }
.err { color: var(--bad); font-size: 13px; }
</style>
