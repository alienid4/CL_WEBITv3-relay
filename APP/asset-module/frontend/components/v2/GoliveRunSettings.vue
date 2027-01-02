<script setup lang="ts">
// 系統設定 › 收集身分 › 新機上線按 A（NB-Q6）：可操作人員名單、解鎖有效時間、登入失敗暫停、預設重開機、盤中正式環境擋 A、
// 重開機後等多久、支援的作業系統版本。只有管理員能改，每一項異動都留紀錄（後端 golive_run.set_config）。功能開關在「功能開關」頁。
const { apiFetch } = useApi()
const { showToast } = useToast()
const cfg = ref<any>(null)
const err = ref('')
const saving = ref(false)
const form = reactive<any>({ operators: '', unlock_minutes: 120, login_fail_max: 3, login_fail_pause_min: 30, default_reboot: 1, block_market_hours: 1, reboot_wait_min: 15, supported_os: '', executor_mode: 'demo' })
const osText = (o: Record<string, number[]>) => Object.entries(o || {}).map(([k, v]) => `${k}: ${v.join(',')}`).join('\n')
function fill(c: any) {
  cfg.value = c
  Object.assign(form, { operators: (c.operators || []).join('\n'), unlock_minutes: c.unlock_minutes, login_fail_max: c.login_fail_max,
    login_fail_pause_min: c.login_fail_pause_min, default_reboot: c.default_reboot, block_market_hours: c.block_market_hours,
    reboot_wait_min: c.reboot_wait_min, supported_os: osText(c.supported_os), executor_mode: c.executor_mode || c.executor || 'demo' })
}
async function load() {
  try { fill(await apiFetch<any>('/api/golive-run/config')); err.value = '' } catch (e: any) { err.value = `讀不到設定：${e?.data?.detail ?? e?.message ?? '未知錯誤'}` }
}
onMounted(load)
function parseOs(t: string) {
  const out: Record<string, number[]> = {}
  for (const line of t.split('\n').map(s => s.trim()).filter(Boolean)) {
    const [k, v] = line.split(':')
    if (!k || v === undefined) throw new Error(`看不懂這一行：${line}`)
    out[k.trim()] = v.split(',').map(s => Number(s.trim())).filter(n => Number.isInteger(n))
  }
  return out
}
async function save() {
  if (saving.value) return
  let os
  try { os = parseOs(form.supported_os) } catch (e: any) { showToast(e.message, 'warn'); return }
  saving.value = true
  try {
    const changes = { operators: String(form.operators).split(/[\n,，、]/).map((s: string) => s.trim()).filter(Boolean),
      unlock_minutes: form.unlock_minutes, login_fail_max: form.login_fail_max, login_fail_pause_min: form.login_fail_pause_min,
      default_reboot: form.default_reboot, block_market_hours: form.block_market_hours, reboot_wait_min: form.reboot_wait_min, supported_os: os, executor_mode: form.executor_mode }
    fill(await apiFetch<any>('/api/golive-run/config', { method: 'PUT', body: { changes } }))
    showToast('已儲存，異動已留紀錄', 'success')
  } catch (e: any) { const d = e?.data?.detail; showToast(typeof d === 'string' ? d : d?.message ?? '儲存失敗', 'error') } finally { saving.value = false }
}
const lim = (k: string) => cfg.value?.limits?.[k] ?? [0, 999]
</script>

<template>
  <section class="gs" data-testid="golive-run-settings">
    <div class="hd"><b>新機上線按 A</b>
      <span class="tag" :class="cfg?.enabled ? 'on' : ''">{{ cfg ? (cfg.enabled ? '功能已開啟' : '功能未開啟') : '' }}</span>
      <NuxtLink class="lnk" to="/v2/settings?st=dev">功能開關 ›</NuxtLink>
      <span v-if="cfg?.executor === 'demo'" class="tag warn" data-testid="gs-exec">示範模式・不連線</span>
      <span v-else-if="cfg?.executor === 'real'" class="tag on" data-testid="gs-exec">正式執行器・會連線改主機</span>
      <InfoNote>名單上的人可以按 A、只檢查、標記已交 PAM；解鎖與這一頁只有管理員。每一項異動都記在主機頁「上線檢查 › 鎖定與設定異動」。</InfoNote>
    </div>
    <p v-if="err" class="err">{{ err }}</p>
    <div v-else-if="cfg" class="form">
      <label>可操作人員（帳號）</label><textarea v-model="form.operators" class="inp" rows="4" data-testid="gs-operators" />
      <label>解鎖有效（分鐘）</label><input v-model.number="form.unlock_minutes" class="inp n" type="number" :min="lim('unlock_minutes')[0]" :max="lim('unlock_minutes')[1]">
      <label>連續登入失敗幾次暫停</label><input v-model.number="form.login_fail_max" class="inp n" type="number" :min="lim('login_fail_max')[0]" :max="lim('login_fail_max')[1]">
      <label>暫停多久（分鐘）</label><input v-model.number="form.login_fail_pause_min" class="inp n" type="number" :min="lim('login_fail_pause_min')[0]" :max="lim('login_fail_pause_min')[1]">
      <label>A 預設跑完重開機</label><select v-model.number="form.default_reboot" class="inp n"><option :value="1">是</option><option :value="0">否</option></select>
      <label>盤中正式環境不能按 A</label><select v-model.number="form.block_market_hours" class="inp n"><option :value="1">是</option><option :value="0">否</option></select>
      <label>重開機後最多等（分鐘）</label><input v-model.number="form.reboot_wait_min" class="inp n" type="number" :min="lim('reboot_wait_min')[0]" :max="lim('reboot_wait_min')[1]">
      <label>工具支援的版本</label><textarea v-model="form.supported_os" class="inp" rows="4" data-testid="gs-os" />
      <label>執行器</label>
      <div><select v-model="form.executor_mode" class="inp n" data-testid="gs-executor"><option value="demo">示範（不連線）</option>
        <option value="real" :disabled="!cfg.toolkit_ready && cfg.executor !== 'real'">正式（連線執行）</option></select>
        <span v-if="!cfg.toolkit_ready" class="muted">工具包還沒備齊，不能選正式</span>
        <InfoNote>正式：真的連進主機放工具、跑上線工具（會改主機名、DNS、root 密碼，最後可能重開機）。只檢查還沒接上（主程式呼叫參數待工具端確認），正式模式下只檢查按不了。</InfoNote></div>
      <span /><div><button type="button" class="btn pri" :disabled="saving" data-testid="gs-save" @click="save">{{ saving ? '儲存中…' : '儲存' }}</button></div>
    </div>
    <p v-else class="muted">讀取中…</p>
    <V2GoliveToolkit @changed="load" />
  </section>
</template>

<style scoped>
.gs { background: var(--card); border: 1px solid var(--border); border-radius: var(--radius); padding: 12px 16px; display: flex; flex-direction: column; gap: 10px; }
.hd { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; }
.form { display: grid; grid-template-columns: 180px 1fr; gap: 8px 12px; align-items: center; }
.inp { font: inherit; font-size: 13px; padding: 4px 8px; border: 1px solid var(--border-strong); border-radius: 6px; background: var(--card); color: var(--ink); max-width: 360px; }
.inp.n { max-width: 120px; }
textarea.inp { font-family: var(--disp); }
.tag { font-size: 12px; padding: 2px 8px; border-radius: 999px; background: var(--sub); color: var(--ink-soft); }
.tag.on { background: var(--good-soft); color: var(--good); }
.tag.warn { background: var(--warn-soft); color: var(--warn-text); }
.btn { font: inherit; font-size: 13px; padding: 5px 14px; border-radius: 8px; border: 1px solid var(--brand); background: var(--brand); color: #fff; cursor: pointer; }
.btn:disabled { opacity: .6; }
.lnk { font-size: 13px; color: var(--link, var(--brand-dark)); }
.err { color: var(--bad); margin: 0; }
.muted { color: var(--ink-aux); font-size: 13px; }
@media (max-width: 640px) { .form { grid-template-columns: 1fr; } }
</style>
