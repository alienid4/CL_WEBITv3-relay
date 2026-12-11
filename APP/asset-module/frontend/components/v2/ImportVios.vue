<script setup lang="ts">
// 資料匯入 → VIOS 對應（離線）（G3 線 B，2026-12-10）。VIOS 唯讀帳號進不去或不讓建時，VIOS 管理者照下面指令跑、
// 存成文字檔；管理員在這裡填 VIOS IP、選檔匯入 → POST /api/vios/import（管理員；只解析文字、不連任何設備）。
// 解析跟 6.2 設備收集 › VIOS 的線上收集共用同一份 parser（vios_parse），結果進同一張表。
const emit = defineEmits<{ changed: [] }>()
const { apiFetch } = useApi()
const { showToast } = useToast()
const { isAdmin } = useAuth()
const errMsg = (e: any) => { const d = e?.data?.detail; return typeof d === 'string' ? d : d?.message ?? e?.message ?? '未知錯誤' }

const guide = ref<any>(null)
const guideErr = ref('')
onMounted(async () => {
  try { guide.value = await apiFetch<any>('/api/vios/offline-guide') } catch (e: any) { guideErr.value = `指令清單載入失敗：${errMsg(e)}` }
})

const ip = ref('')
const name = ref('')
const file = ref<File | null>(null)
const busy = ref(false)
const err = ref('')
const done = ref<any>(null)
function pick(e: Event) { file.value = (e.target as HTMLInputElement).files?.[0] ?? null; done.value = null; err.value = '' }
async function copyCmds() {
  try { await navigator.clipboard.writeText(guide.value?.format ?? ''); showToast('已複製指令', 'success') }
  catch (e: any) { showToast(`複製失敗，請手動選取：${errMsg(e)}`, 'warn') }
}
async function submit() {
  if (!ip.value.trim()) { err.value = '先填 VIOS 的 IP'; return }
  if (!file.value) { err.value = '請先選擇檔案'; return }
  busy.value = true; err.value = ''
  try {
    const text = await file.value.text()
    done.value = await apiFetch<any>('/api/vios/import', { method: 'POST', body: { ip: ip.value.trim(), name: name.value.trim(), text } })
    showToast(`${done.value.ip} 已匯入`, 'success')
    file.value = null; emit('changed')
  } catch (e: any) { err.value = `匯入失敗：${errMsg(e)}`; showToast(err.value, 'error') } finally { busy.value = false }
}
const MAP: Record<string, string> = { ioslevel: 'ioslevel', lsmap_npiv: 'NPIV 對應', lsmap_vscsi: 'vSCSI 對應', lsnports: 'FC 埠', lsdev_virtual: '虛擬裝置' }
</script>

<template>
  <div>
    <div class="bar">
      <span>VIOS 上要跑的指令
        <InfoNote>VIOS 唯讀帳號進不去或不讓建時用。請 VIOS 管理者用 PuTTY 登入 VIOS、開 Session logging（All session output），
          依序貼下面每一行（受限 shell 不加 ioscli 也可以），結束後把紀錄檔交給管理員；或自己整理成純文字，每段輸出前一行寫「### 指令」。
          全部是查詢指令，不改 VIOS 任何設定。結果跟 6.2 設備收集 › VIOS 的線上收集同一張表；重匯同一台＝換成新的。</InfoNote></span>
      <button type="button" class="btn2" :disabled="!guide" @click="copyCmds">複製指令</button>
      <NuxtLink class="lb" to="/v2/collect?tab=vios">看 VIOS 對應 ›</NuxtLink>
    </div>
    <p v-if="guideErr" class="err">{{ guideErr }}</p>
    <pre v-else class="cmds" data-testid="vios-cmds">{{ guide?.format ?? '載入中…' }}</pre>

    <div v-if="isAdmin" class="bar">
      <input v-model="ip" class="in" placeholder="VIOS IP" aria-label="VIOS IP">
      <input v-model="name" class="in" placeholder="VIOS 名稱（選填）" aria-label="VIOS 名稱">
      <input type="file" accept=".txt,.log" :disabled="busy" @click="(e: Event) => ((e.target as HTMLInputElement).value = '')" @change="pick">
      <button type="button" class="btn" :disabled="!file || busy" @click="submit">{{ busy ? '匯入中…' : '匯入' }}</button>
    </div>
    <p v-else class="muted" data-test="admin-only">匯入限管理員</p>
    <p v-if="err" class="err">{{ err }}</p>
    <div v-if="done" class="res" data-testid="vios-import-result">
      <b>{{ done.ip }}</b>：NPIV {{ done.npiv_count ?? '—' }}・vSCSI {{ done.vscsi_count ?? '—' }}・FC 埠 {{ done.port_count ?? '—' }}・ioslevel {{ done.ioslevel || '—' }}
      <div v-if="done.missing?.length" class="warn">只收到一半：缺 {{ done.missing.map((k: string) => MAP[k] ?? k).join('、') }}（這幾段保留上次的資料）</div>
      <div v-for="(v, k) in (done.failed ?? {})" :key="k" class="warn">{{ MAP[k] ?? k }}：{{ v }}</div>
      <div v-if="done.unknown_sections?.length" class="warn">不認得的段落（沒匯入）：{{ done.unknown_sections.join('、') }}</div>
      <NuxtLink class="lb" :to="`/v2/collect?tab=vios&vd=${encodeURIComponent(done.ip)}`">看這台明細 ›</NuxtLink>
    </div>
  </div>
</template>

<style scoped>
.bar { display: flex; gap: 8px; align-items: center; flex-wrap: wrap; margin: 6px 0 10px; font-size: 13px; }
.in { padding: 5px 10px; border: 1px solid var(--border-strong); border-radius: 8px; background: var(--card); color: var(--ink); font: inherit; font-size: 13px; }
.btn { border: 1px solid var(--brand); background: var(--brand); color: var(--type-on); border-radius: 8px; padding: 5px 14px; font-size: 13px; font-family: inherit; cursor: pointer; }
.btn:disabled, .btn2:disabled { opacity: .5; cursor: default; }
.btn2 { font-family: inherit; font-size: 13px; padding: 4px 12px; border-radius: 8px; border: 1px solid var(--border-strong); background: var(--card); cursor: pointer; }
.lb { color: var(--link); font-size: 13px; text-decoration: none; }
.cmds { background: var(--sub); border: 1px solid var(--line); border-radius: 8px; padding: 8px 10px; font-size: 12px; white-space: pre; margin: 0 0 10px; }
.res { background: var(--card); border: 1px solid var(--border); border-radius: 12px; padding: 8px 12px; font-size: 13px; }
.warn { color: var(--warn-text); }
.muted { color: var(--muted); font-size: 12px; }
.err { color: var(--bad); }
</style>
