<script setup lang="ts">
// ⚙ 系統設定 → 通知設定 → 趨勢預警（影子）：磁碟預估幾天滿、CPU／記憶體持續吃緊的開關與門檻。只記錄、不寄信、不送 Teams。
// API：/api/daily-check/forecast（GET，admin）、/settings（PUT，admin，改動寫稽核）、/run（POST，admin，只寫本機表）。結果看操作頁 /v2/forecast。
const { apiFetch } = useApi()
const { showToast } = useToast()
const errMsg = (e: any) => { const d = e?.data?.detail; return typeof d === 'string' ? d : e?.message ?? '未知錯誤' }
const sv = ref<any>(null)
const err = ref('')
const busy = ref(false)
const thDraft = ref<number | null>(null)
async function load() {
  err.value = ''
  try { sv.value = await apiFetch<any>('/api/daily-check/forecast'); thDraft.value = sv.value?.perf?.threshold ?? 80 } catch (e: any) { sv.value = null; err.value = `載入失敗：${errMsg(e)}` }
}
onMounted(load)
async function save(body: Record<string, any>, ok: string) {
  busy.value = true
  try { await apiFetch('/api/daily-check/forecast/settings', { method: 'PUT', body }); showToast(ok, 'success'); await load() } catch (e: any) { showToast(`儲存失敗：${errMsg(e)}`, 'error', 12000) } finally { busy.value = false }
}
const ST: Record<string, string> = { disabled: '尚未開啟', no_data: '還沒有資料', stale: '最新資料太舊' }
async function runNow() {
  busy.value = true
  try {
    const r = await apiFetch<any>('/api/daily-check/forecast/run', { method: 'POST' })
    const t = (x: any, n: string) => (x.status === 'ok' ? `${n}已試算` : `${n}沒有試算（${ST[x.status] ?? x.status}）`)
    showToast(`${t(r.disk, '磁碟')}；${t(r.perf, 'CPU／記憶體')}（不會寄信）`, 'success')
    await load()
  } catch (e: any) { showToast(`試算失敗：${errMsg(e)}`, 'error', 12000) } finally { busy.value = false }
}
</script>

<template>
  <div class="panel" data-testid="forecast-set">
    <div class="hd"><b>趨勢預警（影子）</b>
      <InfoNote>只記錄、不寄信、不送 Teams。磁碟：每天 07:00 後用 WhatsUp 每日中繼的近 14 天每日最高值推算，至少 7 天才估；30 天內滿＝黃、14 天內＝紅、3 天內＝立即。CPU／記憶體：每天 15:30 收盤後用 WhatsUp 上次輪循（每 30 分鐘一批）的盤中值算，最近 7 個盤中日有 5 天高峰超過門檻＝長期吃緊、P95 連 4 天上升且超過門檻＝連續上升。兩個開關預設關閉；先累積 7～14 天量出基準，再調門檻、再討論要不要正式通知。只有管理員能看與改，改動會留稽核紀錄。</InfoNote>
      <NuxtLink class="lnk" to="/v2/forecast">看結果 ›</NuxtLink>
    </div>
    <p v-if="err" class="err" data-testid="fc-err">{{ err }}</p>
    <template v-if="sv">
      <div class="row">
        <label class="sw"><input type="checkbox" :checked="sv.disk.enabled" :disabled="busy" data-testid="fc-disk-switch"
          @change="save({ disk_enabled: ($event.target as HTMLInputElement).checked }, '已更新磁碟趨勢預警（只記錄、不寄信）')"> 磁碟趨勢預警{{ sv.disk.enabled ? '：開啟中' : '：關閉' }}</label>
        <span class="mono">{{ sv.disk.last_run ? `上次算：${sv.disk.last_run.at}（資料日 ${sv.disk.last_run.day}）` : '還沒算過' }}</span>
      </div>
      <div class="row">
        <label class="sw"><input type="checkbox" :checked="sv.perf.enabled" :disabled="busy" data-testid="fc-perf-switch"
          @change="save({ perf_enabled: ($event.target as HTMLInputElement).checked }, '已更新 CPU／記憶體吃緊預警（只記錄、不寄信）')"> CPU／記憶體吃緊預警{{ sv.perf.enabled ? '：開啟中' : '：關閉' }}</label>
        <span class="mono">{{ sv.perf.last_run ? `上次算：${sv.perf.last_run.at}（資料日 ${sv.perf.last_run.day}）` : '還沒算過' }}</span>
      </div>
      <form class="row" @submit.prevent="save({ perf_threshold: thDraft }, '門檻已更新')">
        <label>CPU／記憶體門檻（%）<input v-model.number="thDraft" type="number" min="50" max="100" step="1" class="num" data-testid="fc-th"></label>
        <button type="submit" class="btn small" :disabled="busy || thDraft === sv.perf.threshold">儲存</button>
        <button type="button" class="btn small" :disabled="busy || (!sv.disk.enabled && !sv.perf.enabled)" data-testid="fc-run" @click="runNow">立即試算</button>
      </form>
    </template>
  </div>
</template>

<style scoped>
.panel { background: var(--card); border: 1px solid var(--border); border-radius: var(--radius); padding: 14px 16px; }
.hd { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; margin-bottom: 8px; }
.lnk { margin-left: auto; font-size: 13px; color: var(--brand-dark); }
.row { display: flex; gap: 12px; flex-wrap: wrap; margin: 8px 0; align-items: center; font-size: 13px; color: var(--ink-soft); }
.sw { display: flex; align-items: center; gap: 6px; }
.num { width: 70px; margin-left: 6px; }
.mono { font-family: var(--disp); font-size: 12.5px; color: var(--ink-aux); }
.btn { font-family: inherit; font-size: 12.5px; font-weight: 600; padding: 6px 14px; border: 1px solid var(--border-strong); border-radius: 8px; background: var(--card); color: var(--ink); cursor: pointer; }
.btn:hover:not(:disabled) { border-color: var(--brand); color: var(--brand-dark); }
.err { color: var(--bad); }
</style>
