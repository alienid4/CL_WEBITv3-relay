<script setup lang="ts">
// ⚙ 收集身分 › 收集金鑰與備註：佈 root 收集金鑰總開關（E8，2026-12-15；屬 U44，使用者評估中）。
//   GET／PUT /api/onboard/root-key-policy（body { enabled, reason }）；預設開＝維持現狀。
//   開、關兩個方向都要填理由（後端也擋），按鈕切換前跳確認框（不是點一下勾選就送出）；
//   管理員才能改（後端 ADMIN_WRITE），改了留稽核（含來源 IP）。狀態沒變後端回 changed=false，不重寫稽核。
const { apiFetch } = useApi()
const { showToast } = useToast()
const errMsg = (e: any) => { const x = e?.data?.detail; return typeof x === 'string' ? x : x?.message ?? e?.message ?? '未知錯誤' }

const rootKey = ref<boolean | null>(null)
const busy = ref(false)
const loadErr = ref('')
const why = ref('')
async function load() {
  try { rootKey.value = (await apiFetch<{ enabled: boolean }>('/api/onboard/root-key-policy')).enabled } catch (e: any) { loadErr.value = `root 收集金鑰設定讀取失敗：${errMsg(e)}` }
}
async function flip() {
  if (rootKey.value === null) return
  const want = !rootKey.value
  const reason = why.value.trim()
  if (!reason) {
    showToast(want ? '重新開啟前請先填理由（例如變更單號）' : '關掉前請先填理由（例如變更單號）', 'error')
    return
  }
  const msg = want
    ? `確定重新開啟？\n沒有可用 sudo 的 Linux 與 AIX 納管時會佈 root 收集金鑰、改 sshd。\n理由：${reason}`
    : `確定關閉？\n沒有可用 sudo 的 Linux 與所有 AIX 納管結果會是「本波不納管」；已佈的主機不受影響。\n理由：${reason}`
  if (!confirm(msg)) return
  busy.value = true
  try {
    const r = await apiFetch<{ enabled: boolean; changed?: boolean }>('/api/onboard/root-key-policy', { method: 'PUT', body: { enabled: want, reason } })
    rootKey.value = r.enabled
    why.value = ''
    if (r.changed === false) showToast('狀態沒變（可能別人剛改過），沒有寫入', 'info')
    else showToast(want ? '已開啟：沒有可用 sudo 的 Linux／AIX 會佈 root 收集金鑰' : '已關閉：沒有可用 sudo 的 Linux 與 AIX 不納管', 'success')
  } catch (e: any) {
    showToast(`儲存失敗：${errMsg(e)}`, 'error')
  } finally { busy.value = false }
}
onMounted(load)
</script>

<template>
  <div class="card">
    <div class="ct">佈 root 收集金鑰（沒有可用 sudo 的 Linux／AIX）
      <InfoNote>U44（評估中）：預設開＝維持現狀。開：沒有可用 sudo 的 Linux／AIX 納管時佈受限的 root 收集金鑰。關：不再新佈；沒有可用 sudo 的 Linux（沒有 sudo、沒有 /etc/sudoers.d、或 /etc/sudoers 沒有 includedir）與所有 AIX（AIX 不佈 sudoers）納管結果是「無可用 sudo，本波不納管，另案處理」，在任何異動之前就停下；已經佈過 root 金鑰的主機不受影響（撤銷納管才會移除）。開、關都要填理由並確認，變更寫進操作紀錄（含來源 IP）；只有管理員能改。開關重新打開後，排程會再試這些主機；還關著時每 7 天重探一次。</InfoNote></div>
    <p v-if="loadErr" class="err">{{ loadErr }}</p>
    <div class="bar">
      <span class="st">{{ rootKey === null ? '讀取中…' : rootKey ? '開：會佈（現狀）' : '關：沒有可用 sudo 的 Linux 與 AIX 不納管' }}</span>
      <input v-model="why" class="in" placeholder="理由（必填）" maxlength="200" :disabled="busy" aria-label="變更理由">
      <button class="btn" type="button" :disabled="busy || rootKey === null" @click="flip">{{ rootKey ? '改成關閉…' : '改成開啟…' }}</button>
    </div>
  </div>
</template>

<style scoped>
.card { border: 1px solid var(--border); border-radius: var(--radius); background: var(--card); padding: 10px 14px; margin-bottom: 12px; }
.ct { font-size: 13px; font-weight: 700; color: var(--ink-soft); margin-bottom: 6px; }
.bar { display: flex; gap: 10px; align-items: center; flex-wrap: wrap; font-size: 13px; }
.st { font-weight: 600; color: var(--ink); }
.in { font-family: inherit; font-size: 13px; padding: 4px 8px; border: 1px solid var(--border-strong); border-radius: 6px; background: var(--card); color: var(--ink); min-width: 240px; }
.btn { font-family: inherit; font-size: 13px; padding: 4px 12px; border: 1px solid var(--border-strong); border-radius: 6px; background: var(--card); color: var(--ink); cursor: pointer; }
.btn:disabled { opacity: .5; cursor: default; }
.err { color: var(--bad); font-size: 13px; }
</style>
