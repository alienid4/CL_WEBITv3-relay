<script setup lang="ts">
// Push Agent 安裝包的內容（6.1 與舊納管頁共用）。
// agent_key 是機密：不畫在畫面上、不寫瀏覽器儲存；只在按下時交給下載或剪貼簿。pkg 由父層持有，關窗就清掉。
import { computed, ref } from 'vue'
import { useClipboard } from '~/composables/useClipboard'
import { AGENT_DATA_FILES, AGENT_WATCHER_LOG, agentTaskCommands } from '~/utils/agentPackage'

const props = defineProps<{ pkg: any }>()
const { copy } = useClipboard()
const { showToast } = useToast()
const copied = ref('')
const cmds = computed(() => agentTaskCommands(props.pkg.ip).join('\n'))

async function copyFile(name: string) {
  if (await copy(props.pkg.files?.[name] ?? '')) {
    copied.value = name
    setTimeout(() => { copied.value = '' }, 2000)
  } else {
    showToast(name === 'bootstrap_watcher.sh' ? '複製失敗，請直接選取下方腳本內容複製' : '複製失敗，請改用下載', 'warn')
  }
}
function download(name: string) {
  // application/octet-stream：瀏覽器不替檔名加副檔名（腳本只認 agent_key／collector_url 這兩個名字）
  const url = URL.createObjectURL(new Blob([`${props.pkg.files?.[name] ?? ''}\n`], { type: 'application/octet-stream' }))
  const a = document.createElement('a')
  a.href = url
  a.download = name
  a.click()
  URL.revokeObjectURL(url)
}
</script>

<template>
  <div class="agentpkg">
    <p v-if="pkg.created_asset" class="muted">已為這台建立資產 {{ pkg.asset_serial }}，業務欄位請稍後補上。</p>
    <ol>
      <li>下方腳本存成該機自己家目錄的 ~/bootstrap_watcher.sh，執行：<span class="mono">{{ pkg.install_command }}</span></li>
      <li>兩個資料檔傳到同一個家目錄 ~：
        <span v-for="f in AGENT_DATA_FILES" :key="f" class="file">
          <span class="mono">{{ f }}</span>
          <button type="button" class="abtn" :data-test="`pkg-dl-${f}`" @click="download(f)">下載</button>
          <button type="button" class="abtn" :data-test="`pkg-cp-${f}`" @click="copyFile(f)">{{ copied === f ? '已複製' : '複製' }}</button>
        </span>
      </li>
      <li>接著依序執行：<pre class="mono" data-test="pkg-cmds">{{ cmds }}</pre></li>
      <li>看結果：<span class="mono">{{ AGENT_WATCHER_LOG }}</span></li>
      <li data-test="pkg-cleanup">刪掉自己電腦上下載的 agent_key、collector_url</li>
    </ol>
    <p class="muted">回報位址 {{ pkg.collector_url }}（每天 03 點多）
      <InfoNote>
        前提：該機已有 sysinfra 帳號。上傳與執行指令用同一個帳號；金鑰檔只放自己的家目錄，不要放共用目錄。兩個資料檔的檔名要一字不差（下載資料夾已有同名檔時瀏覽器會改名加 (1)，要傳這次下載的那份），只給這一台用。
        每按一次「取得安裝包」就換發新金鑰，舊的失效。
        第 3 步最後一行是馬上跑一次安裝，主機忙或沒跑成時每天 02:07 會自動再跑。
        裝好後由主機自己回報，不需要再用 root 登入這台。
      </InfoNote>
    </p>
    <textarea class="cmdbox" readonly :value="pkg.files?.['bootstrap_watcher.sh']" rows="10" aria-label="安裝腳本" />
    <button type="button" class="abtn" data-test="pkg-cp-script" @click="copyFile('bootstrap_watcher.sh')">{{ copied === 'bootstrap_watcher.sh' ? '已複製' : '複製腳本' }}</button>
  </div>
</template>

<style scoped>
.agentpkg { font-size: 13px; color: var(--ink); }
.agentpkg ol { padding-left: 20px; margin: 8px 0; line-height: 1.9; }
.agentpkg pre { margin: 4px 0; padding: 8px; background: var(--sub); border: 1px solid var(--border); border-radius: 8px; font-size: 12px; white-space: pre-wrap; overflow-wrap: anywhere; user-select: all; }
.file { display: inline-flex; align-items: center; gap: 6px; margin-right: 16px; }
.abtn { border: 1px solid var(--border-strong); background: var(--card); color: var(--ink); border-radius: 8px; padding: 3px 10px; font-size: 12px; font-family: inherit; cursor: pointer; }
.cmdbox { display: block; width: 100%; margin-bottom: 8px; font-family: Consolas, monospace; font-size: 12px; border: 1px solid var(--border-strong); border-radius: 8px; padding: 8px; background: var(--sub); color: var(--ink); }
</style>
