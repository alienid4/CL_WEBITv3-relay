<script setup lang="ts">
// ⚙ 系統設定 › 收集 › 收集身分 › SAN 排程收集（2026-12-10，NB 留言 D3）。
// 設定全在這裡（不用設定檔）：開關、每日時間（預設 17:30，盤中靜默時段存檔就擋）、storage 憑證、哪幾台 SAN switch。
// API：GET／PUT /api/san/schedule（PUT 管理員、留稽核）、GET /api/san/switches（設備清單）、GET /api/credentials（只取 storage）。
// 每台最近一次結果與失敗原因在 6.2 設備收集 › SAN 交換器（操作畫面）與 1.5 每日檢查；這裡只放欄位。
const { apiFetch } = useApi()
const { showToast } = useToast()
const errMsg = (e: any) => { const d = e?.data?.detail; return typeof d === 'string' ? d : d?.message ?? e?.message ?? '請稍後重試' }

const form = reactive({ enabled: false, time: '17:30', credential: '' })
const picked = ref<Record<string, boolean>>({})
const legacyPicked = ref<Record<string, boolean>>({})     // 允許舊版 SSH（ssh-dss）的設備：逐台勾，沒勾的談不攏就報錯、不自動降級
const breaker = ref<any>(null)
const resuming = ref(false)
async function resume() {
  resuming.value = true
  try { await apiFetch('/api/san/schedule/resume', { method: 'POST' }); showToast('已重新啟動排程', 'success'); await load() }
  catch (e: any) { showToast(`沒有重新啟動：${errMsg(e)}`, 'error') } finally { resuming.value = false }
}
const switches = ref<any[]>([])
const creds = ref<{ name: string; username: string; scope: string | null }[]>([])
const loadErr = ref('')
const saving = ref(false)

async function load() {
  try {
    const [s, sw, cr] = await Promise.all([
      apiFetch<any>('/api/san/schedule'),
      apiFetch<any>('/api/san/switches'),
      apiFetch<any[]>('/api/credentials'),
    ])
    form.enabled = !!s.config.enabled; form.time = s.config.time; form.credential = s.config.credential || ''
    picked.value = Object.fromEntries((s.config.ips as string[]).map(ip => [ip, true]))
    legacyPicked.value = Object.fromEntries(((s.config.legacy_ips ?? []) as string[]).map(ip => [ip, true]))
    breaker.value = s.breaker ?? null
    switches.value = sw.items ?? []
    creds.value = (cr ?? []).filter((c: any) => c.kind === 'storage')
    loadErr.value = ''
  } catch (e: any) { loadErr.value = `載入失敗：${errMsg(e)}` }
}
onMounted(load)

const rows = computed(() => switches.value.map((s: any, i: number) => ({ ...s, __no: i + 1 })))
const pickedIps = computed(() => Object.keys(picked.value).filter(k => picked.value[k]))
// 設定裡選了、但資產庫已經沒有這台（改 IP／下線）：照樣列出來，免得存檔時默默消失
const legacyIps = computed(() => Object.keys(legacyPicked.value).filter(k => legacyPicked.value[k]))
const orphan = computed(() => pickedIps.value.filter(ip => !switches.value.some((s: any) => s.ip === ip)))

async function save() {
  saving.value = true
  try {
    await apiFetch('/api/san/schedule', { method: 'PUT', body: { ...form, ips: pickedIps.value, legacy_ips: legacyIps.value } })
    showToast(`已儲存：${form.enabled ? `每天 ${form.time}，${pickedIps.value.length} 台` : '排程關閉'}`, 'success')
    await load()
  } catch (e: any) { showToast(`沒有儲存：${errMsg(e)}`, 'error', 12000) } finally { saving.value = false }
}
</script>

<template>
  <div data-test="san-schedule">
    <div class="bar"><b>SAN 交換器排程收集</b>
      <InfoNote>每天在設定時間後，對勾選的 SAN switch 各收一次（一分鐘一台），只跑唯讀指令，用下面選的 storage 憑證登入。
        平日 08:30–15:00 盤中靜默時段不會連線；時間設在這段內存檔會被擋。失敗當天不重試（避免密碼錯時鎖帳號），
        結果與原因記在「收集紀錄」，排程開著時 1.5 每日檢查會多一列「SAN 交換器排程收集」。只給 ssh-dss 的舊設備會自動改用舊版 SSH。</InfoNote>
    </div>
    <p v-if="loadErr" class="err">{{ loadErr }}</p>
    <p v-if="breaker" class="err" data-test="breaker">熔斷中：憑證「{{ breaker.credential }}」{{ breaker.at }} 在 {{ breaker.ip }} 認證失敗，排程已停
      <button type="button" class="btn" :disabled="resuming" data-test="resume" @click="resume">{{ resuming ? '處理中…' : '重新啟動排程' }}</button>
      <InfoNote>{{ breaker.message }}　先到「收集憑證」改好這組的密碼，再按重新啟動；今天還沒收的設備下一分鐘起接著收。</InfoNote></p>
    <form class="form" @submit.prevent="save">
      <label class="ck"><input v-model="form.enabled" type="checkbox" data-test="enabled"> 啟用</label>
      <label>每日時間<input v-model="form.time" class="in" placeholder="17:30" data-test="time"></label>
      <label>storage 憑證
        <select v-model="form.credential" class="in" data-test="cred">
          <option value="">（未選）</option>
          <option v-for="c in creds" :key="c.name" :value="c.name">{{ c.name }}（{{ c.username }}・範圍 {{ c.scope || '未設定' }}）</option>
        </select>
      </label>
      <p v-if="!creds.length && !loadErr" class="muted" data-test="no-cred">沒有可用的 storage 憑證・
        <NuxtLink :to="{ path: '/v2/settings', query: { st: 'cred', kind: 'storage' } }">到收集憑證建一筆</NuxtLink></p>
      <div class="acts"><button type="submit" class="btn" :disabled="saving">{{ saving ? '儲存中…' : '儲存' }}</button></div>
    </form>
    <p class="muted">已選 {{ pickedIps.length }} 台<template v-if="orphan.length">（其中 {{ orphan.join('、') }} 已不在 SAN 清單）</template></p>
    <V2Table v-model:selected="picked" :selectable="true" :rows="rows" prefix="Q" row-key="ip" unit="台" export-name="SAN 排程收集設備" empty="資產庫裡沒有 SAN switch"
             :cols="[{ k: 'hostname', label: '主機名' }, { k: 'ip', label: 'IP', mono: true }, { k: 'device_model', label: '型號' }, { k: 'environment', label: '環境' }, { k: 'collected_at', label: '上次收集', mono: true }]" />
    <div class="bar top"><b>允許舊版 SSH（{{ legacyIps.length }} 台）</b>
      <InfoNote>只給 ssh-dss 等舊加密的舊韌體 switch（例 FOS 6.4）才勾。沒勾的設備遇到「主機金鑰類型談不攏」會直接報錯、不會自動改用舊版——
        避免中間人故意讓新版談判失敗、把連線降級到弱加密。人為收集與排程收集都照這份。勾或取消都會留操作紀錄；按上面「儲存」才生效。</InfoNote>
    </div>
    <V2Table v-model:selected="legacyPicked" :selectable="true" :rows="rows" prefix="L" row-key="ip" unit="台" export-name="SAN 允許舊版 SSH" empty="資產庫裡沒有 SAN switch"
             :cols="[{ k: 'hostname', label: '主機名' }, { k: 'ip', label: 'IP', mono: true }, { k: 'device_model', label: '型號' }]" />
  </div>
</template>

<style scoped>
.bar { display: flex; gap: 10px; align-items: center; flex-wrap: wrap; margin-bottom: 10px; font-size: 13px; }
.bar.top { margin-top: 16px; }
.form { display: grid; grid-template-columns: repeat(auto-fill, minmax(220px, 1fr)); gap: 10px 16px; font-size: 13px; margin-bottom: 10px; }
.form label { display: flex; flex-direction: column; gap: 4px; color: var(--ink-aux); }
.form label.ck { flex-direction: row; align-items: center; gap: 6px; }
.acts { display: flex; gap: 8px; align-items: end; }
.in { font-family: inherit; font-size: 13px; padding: 5px 8px; border: 1px solid var(--border-strong); border-radius: 6px; background: var(--card); color: var(--ink); }
.btn { border: 1px solid var(--brand); background: var(--brand); color: var(--card); border-radius: 8px; padding: 5px 14px; font-size: 13px; font-family: inherit; cursor: pointer; }
.btn:disabled { opacity: .5; }
.muted { color: var(--muted); font-size: 12px; }
.err { color: var(--bad); font-size: 13px; }
</style>
