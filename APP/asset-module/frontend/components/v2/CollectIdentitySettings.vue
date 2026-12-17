<script setup lang="ts">
// ⚙ 系統設定 › 收集身分 › 收集金鑰與備註：收集身分、收集器位址（2.086.2，三層分離 H9；從 7.2 帳號盤點的「設定（管理員）」搬來，程式不變）。
// ⚠D1：同一支 GET／PUT /api/accounts/collect-config（後端限管理員）。選非收集帳號時顯示要授權的公鑰。
const { apiFetch } = useApi()
const { showToast } = useToast()
const { isAdmin } = useAuth()
const errMsg = (e: any) => { const d = e?.data?.detail; return typeof d === 'string' ? d : d?.message ?? e?.message ?? '未知錯誤' }
const cfg = ref<any>(null)
const cfgErr = ref('')
async function loadCfg() {
  try { cfg.value = await apiFetch<any>('/api/accounts/collect-config'); cfgErr.value = '' } catch (e: any) { cfgErr.value = `收集身分設定載入失敗：${errMsg(e)}` }
}
watch(isAdmin, (v) => { if (v && !cfg.value) loadCfg() }, { immediate: true })   // 登入狀態晚到也會載入（檢核 12-07）
// ---- 收集身分、收集器位址 ----
// 我們自己佈的唯讀收集帳號（新名＋舊名）：選它們不需要另外授權收集公鑰
const COLLECTOR_NAMES = ['webit3sc', 'webit3scan']
const showProvision = ref(false)
async function setAccount(account: string) {
  try {
    await apiFetch('/api/accounts/collect-config', { method: 'PUT', body: { account } })
    if (cfg.value) cfg.value.account = account
    if (!COLLECTOR_NAMES.includes(account)) showProvision.value = true
    showToast(`收集身分已設為 ${account}`, 'success')
  } catch (e: any) { showToast(`設定失敗：${errMsg(e)}`, 'error'); await loadCfg() /* 下拉回到實際生效的值 */ }
}
const ipEdit = ref('')
const savingIp = ref(false)
async function saveIp() {
  if (savingIp.value || !cfg.value) return
  savingIp.value = true
  try {
    const r = await apiFetch<any>('/api/accounts/collect-config', { method: 'PUT', body: { account: cfg.value.account, collector_ip: ipEdit.value } })
    await loadCfg(); showToast(`收集器位址已設為 ${r.collector_ip}`, 'success')
  } catch (e: any) { showToast(`設定失敗：${errMsg(e)}`, 'error') } finally { savingIp.value = false }
}

</script>

<template>
  <div v-if="isAdmin" class="card" data-test="collect-identity">
    <div class="ct">收集身分與收集器位址</div>
    <!-- U37（2026-12-10）：使用者在這頁找不到存帳密的地方（SAN storage 憑證建錯頁）；帳密只在「收集憑證」頁籤 -->
    <p class="muted" data-test="cred-link"><NuxtLink :to="{ path: '/v2/settings', query: { st: 'cred' } }">帳密（WinRM／SSH／SAN 儲存設備…）在「收集憑證」 ›</NuxtLink></p>
      <p v-if="cfgErr" class="err">{{ cfgErr }}</p>
      <div v-if="cfg" class="box">
        <div class="bar">
          <label class="lbl"><b>收集身分</b>
            <select :value="cfg.account" class="in" aria-label="收集身分" @change="setAccount(($event.target as HTMLSelectElement).value)">
              <option v-for="o in cfg.options" :key="o.value" :value="o.value">{{ o.label }}</option>
            </select></label>
          <button v-if="!COLLECTOR_NAMES.includes(cfg.account)" type="button" class="lb" @click="showProvision = !showProvision">{{ showProvision ? '收起' : '看授權步驟' }}</button>
        </div>
        <template v-if="showProvision && !COLLECTOR_NAMES.includes(cfg.account)">
          <p class="muted">{{ cfg.provision_hint }}</p>
          <p class="muted">把這把收集公鑰加進各機的 <code>~sysinfra/.ssh/authorized_keys</code>：</p>
          <pre class="pre">{{ cfg.pubkey }}</pre>
        </template>
        <div class="bar">
          <b>收集器位址</b><code class="val">{{ cfg.collector_ip }}</code><span class="tag">{{ cfg.collector_ip_source }}</span>
          <InfoNote>一般不用改；多網卡、NAT 或要用 DNS 名才需指定。填錯會讓之後收不到資料。目前偵測到 {{ cfg.collector_ip_detected }}；留空儲存＝改回自動偵測。</InfoNote>
          <input v-model="ipEdit" class="in" :placeholder="cfg.collector_ip" aria-label="收集器位址" :disabled="savingIp" @keyup.enter="saveIp">
          <button type="button" class="btn2" :disabled="savingIp" @click="saveIp">{{ savingIp ? '儲存中…' : '儲存' }}</button>
        </div>
      </div>
  </div>
</template>

<style scoped>
.card { border: 1px solid var(--border); border-radius: var(--radius); background: var(--card); padding: 10px 14px; margin-bottom: 12px; }
.ct { font-size: 13px; font-weight: 700; color: var(--ink-soft); margin-bottom: 6px; }
.bar { display: flex; gap: 8px; align-items: center; flex-wrap: wrap; margin: 6px 0 10px; font-size: 13px; }
.val { font-family: var(--disp); color: var(--brand-dark); font-weight: 700; }
.lbl { display: inline-flex; gap: 6px; align-items: center; }
.in { padding: 5px 10px; border: 1px solid var(--border-strong); border-radius: 8px; background: var(--card); color: var(--ink); font: inherit; font-size: 13px; }
.btn2 { font-family: inherit; font-size: 13px; padding: 4px 12px; border-radius: 8px; border: 1px solid var(--border-strong); background: var(--card); cursor: pointer; }
.btn2:disabled { opacity: .5; cursor: default; }
.lb { background: none; border: 0; color: var(--link); cursor: pointer; font-family: inherit; font-size: 12px; padding: 0 6px 0 0; }
.tag { font-size: 11px; padding: 1px 6px; border-radius: 6px; background: var(--sub); color: var(--ink-aux); }
.pre { background: var(--sub); padding: 10px; border-radius: 6px; white-space: pre-wrap; word-break: break-all; font-size: 12px; }
.muted { color: var(--muted); font-size: 13px; }
.err { color: var(--bad); font-size: 13px; }
</style>
