<script setup lang="ts">
// 一鍵納管憑證輸入框（引擎 A，共用元件）。
// 系統用當下輸入的帳密去目標機建 webit3scan。
// ⚠️ 帳密只送這一次：前端用完即清、後端用完即丟（不進 DB/log/稽核）。
const props = defineProps<{
  ip: string
  osGuess?: string | null
  // 2.1 主機頁開窗時帶進來（2.069.3）：視窗頂部寫清楚是哪一台、依什麼判定平台、會建什麼；從 6.1 開的沒帶就不顯示這一塊
  hostname?: string | null
  serial?: string | null
  basis?: string | null
}>()
const emit = defineEmits<{ (e: 'done'): void; (e: 'tagged'): void; (e: 'close'): void }>()
import { validateLabel, authFailTag, LABEL_MAX, AUTH_REJECT_RE } from '~/composables/passwordLabel'


const { apiFetch } = useApi()
const { showToast } = useToast()
const { copy } = useClipboard()

const cred = reactive({ username: '', password: '', platform: '' })

// Q96：可改挑「系統設定→收集憑證」已設定的 SSH 憑證（只列名稱／帳號／適用範圍；密碼不會到前端，由伺服器端取用）。
// 只當這次 bootstrap 登入用；自己打的帳密仍然用完即丟，不會被存起來。
interface SshCred { id: number; name: string; kind: string; username: string; scope: string | null }
const sshCreds = ref<SshCred[]>([])
const credential = ref('')
watch(credential, (c) => { if (c) clearSecrets() })
// 獨立審查 #3：已設定的憑證只能用在 Linux／AIX（/api/onboard 對 Windows 帶憑證一律回 400）。
// 換成 Windows 時下拉會藏起來，先挑的那組要一起清掉，不然帳密欄也藏著、送出就被擋
watch(() => cred.platform, (p) => { if (p !== 'linux' && p !== 'aix') credential.value = '' })
onMounted(async () => {
  try { sshCreds.value = (await apiFetch<SshCred[]>('/api/credentials')).filter(c => c.kind === 'ssh') }
  catch (e: any) { showToast(`憑證清單載入失敗：${e?.data?.detail ?? e?.message ?? '未知錯誤'}`, 'error') }
})
// 這組密碼的代號（v1.468.6，選填）：帳密被拒就自動貼「試過<代號>失敗」。只記代號，不存密碼
const pwLabel = ref('')
const labelErr = computed(() => validateLabel(pwLabel.value, cred.password))
const autoTagMsg = ref('')
/** 帳密被拒 → 貼「試過<代號>失敗」。**只送代號與 IP，絕不送密碼** */
async function autoTag(label: string, message: string) {
  if (!label || !AUTH_REJECT_RE.test(message || '')) return
  const { tag, note } = authFailTag(label, '帳密被拒')
  try {
    const r = await apiFetch<any>('/api/asset-tags/batch',
      { method: 'POST', body: { tag, note, items: [{ ip: props.ip }] } })
    const x = (r.results || [])[0]
    autoTagMsg.value = x?.ok ? `已貼標籤「${tag}」` : `沒貼上「${tag}」：${x?.reason ?? '原因不明'}`
    if (x?.ok) emit('tagged')
  } catch (e: any) {
    autoTagMsg.value = `自動貼「${tag}」失敗：${e?.data?.detail ?? e?.message ?? '未知錯誤'}`
  }
}
const busy = ref(false)
// U44 ③（2.100.0）：這次不佈 root 收集金鑰（逐次可選；預設照舊會佈）
const noRootKey = ref(false)
// U45 ②（2.100.0）：選憑證 → 預覽（腳本全文、憑證範圍、root 金鑰）→ 確認。預覽只讀，不登入、不改任何東西；
// 預覽之後改了平台／憑證／root 金鑰就要重新預覽，畫面上的腳本永遠是這次真的會送的那一份。
const preview = ref<any>(null)
const previewBusy = ref(false)
const previewErr = ref('')
const previewKey = computed(() => `${cred.platform}|${credential.value}|${noRootKey.value}`)
let previewedKey = ''
watch(previewKey, () => { if (previewedKey && previewKey.value !== previewedKey) { preview.value = null; previewedKey = '' } })
// 預覽回來的憑證清單已照「對這台最精確」排好（範圍外的排最後、不能選）；改選別組後仍沿用這份排序
const ranked = ref<any[]>([])
const suggested = ref('')
const credOptions = computed(() => ranked.value.length ? ranked.value : sshCreds.value.map((c) => ({ ...c, in_scope: true })))
async function loadPreview() {
  if (!cred.platform) { showToast('請先選平台', 'warn'); return }
  previewBusy.value = true; previewErr.value = ''
  try {
    preview.value = await apiFetch<any>('/api/onboard/preview', { method: 'POST',
      body: { ip: props.ip, platform: cred.platform, credential: credential.value || null, deploy_root_key: !noRootKey.value } })
    previewedKey = previewKey.value
    ranked.value = preview.value?.credentials ?? []
    suggested.value = preview.value?.suggested ?? ''
  } catch (e: any) {
    preview.value = null
    previewErr.value = `預覽失敗：${e?.data?.detail ?? e?.message ?? '未知錯誤'}`
  } finally { previewBusy.value = false }
}
// 主按鈕：還沒預覽（或預覽後改過選擇）→ 預覽；預覽過且可以納管 → 確認納管
function primary() {
  if (!preview.value) { loadPreview(); return }
  if (!preview.value.can_onboard) { showToast(preview.value.refusal || preview.value.chosen?.reason || preview.value.script_error || '這台現在不能納管', 'warn'); return }
  submit()
}
// 「我怎知道有在做？」——按鈕變灰加一行靜態字看不出是在跑還是卡死（使用者 2026-08-16）。
// 後端是一次阻塞呼叫，沒有真的分階段進度可回報，所以**不做假的進度條**；
// 改成給看得出「還活著、還要多久」的事實：已經幾秒、上限幾秒、超過上限就明講。
// 上限來自引擎：連線 timeout 40s、子行程 timeout+30，最壞約 70s 會回失敗。
const ONBOARD_LIMIT = 70
const elapsed = ref(0)
let ticker: ReturnType<typeof setInterval> | null = null
// 真正的作業狀態：後端邊跑邊把目標主機的輸出寫進進度表，這裡輪詢它。
// 顯示的是腳本自己印的話（「已建立帳號 webit3scan」「佈署收集公鑰」…），
// 不是前端猜的階段——猜的一定會跟腳本漂走。
const stage = ref('')
const stageLines = ref<string[]>([])
let poller: ReturnType<typeof setInterval> | null = null
async function pollProgress() {
  try {
    const r = await apiFetch<{ stage: string; lines: string[] }>(
      '/api/onboard/progress', { params: { ip: props.ip } })
    if (r.stage) stage.value = r.stage
    stageLines.value = r.lines || []
  } catch { /* 輪詢失敗不影響主流程 */ }
}
function startTicker() {
  elapsed.value = 0
  stage.value = ''
  stageLines.value = []
  ticker = setInterval(() => { elapsed.value += 1 }, 1000)
  poller = setInterval(pollProgress, 1500)
}
function stopTicker() {
  if (ticker) { clearInterval(ticker); ticker = null }
  if (poller) { clearInterval(poller); poller = null }
}
// 密碼生命週期（2.069.3 審查 #16）：切模式、改挑已存憑證、關視窗、元件卸載，一律主動清空；只放在這個元件的記憶體，不進網址、不寫紀錄
function clearSecrets() { cred.password = '' }
function closeIt() { clearSecrets(); emit('close') }
onBeforeUnmount(() => { stopTicker(); clearSecrets() })

// 失敗結果留在視窗裡。原本只丟一個 toast，關掉就沒了——而使用者多半是從
// 資產詳細頁開這個視窗的，納管紀錄卻只放在納入管理頁，等於要換頁才查得到。
const failed = ref<{ stage: string; message: string; output: string; category?: string; who?: string } | null>(null)
const hint = ref<any>(null)

// 帳號慣例每個平台不同，預設值與提示要跟著平台走——
// Linux 有 sysinfra 這種標準管理帳號（OS 初始化就佈到全機隊），Windows 沒有
// （亂帶反而誤導）。⚠️ 預設值曾經寫 sysctl——那是開發機的服務帳號，公司機隊上
// 根本沒有這個帳號，使用者 2026-08-16 在公司實機指正。account_collector.py 的
// STD_MGMT_ACCOUNTS 早就記著 sysinfra(Linux)／sys004(AIX)，這裡沒跟上。
const ACCOUNT_HINT: Record<string, string> = {
  linux: '能 sudo 建帳號的管理帳號（例：sysinfra）；沒有 sysinfra 就用 root＋root 密碼也可以',
  aix: '必須是 root。AIX 未必裝 sudo（常在 /opt/freeware/bin 或改用 RBAC），'
    + '所以這條路不走 sudo，直接以 root 執行。',
  windows: '需要「系統管理員」帳號＋密碼，且該機 OpenSSH Server 要在跑。'
    + 'Windows 沒有固定的維運帳號慣例——若不確定，問管理員哪個帳號可登入。',
}
watch(() => cred.platform, (p) => {
  if (!cred.username || cred.username === 'sysinfra' || cred.username === 'root') {
    // AIX 一定是 root（沒 sudo）；Windows 留空讓人自己填（沒有維運帳號慣例）
    // AIX 的標準管理帳號是 sys004，但納管要建帳號改 sshd，一律以 root 執行最單純
    cred.username = p === 'linux' ? 'sysinfra' : p === 'aix' ? 'root' : ''
  }
}, { immediate: true })

// 三條路：遠端（要帳密）／本機（複製指令自己跑，不要密碼）／整批（給維運的 playbook）。
// 很多情況拿不到帳密——Windows 沒維運帳號慣例、單機無網域、或人就坐在那台前面。
// 整批那條是 2026-08-16 加的：資安／維運同意佈一次性 playbook 之後，Linux 那批
// 不必一台一台點，直接把 playbook 交出去。
const mode = ref<'remote' | 'local' | 'batch'>('remote')
const localCmd = ref('')
const localNote = ref('')
const copied = ref(false)
const playbook = ref('')
const playbookName = ref('')
const playbookNote = ref('')
const pbCopied = ref(false)
async function loadLocalCmd() {
  if (!cred.platform) { showToast('請先選平台', 'warn'); return }
  try {
    const r = await apiFetch<any>('/api/onboard/script', { params: { platform: cred.platform } })
    localCmd.value = r.command
    localNote.value = r.note
  } catch { showToast('取得指令失敗', 'error') }
}
async function loadPlaybook() {
  try {
    const r = await apiFetch<any>('/api/onboard/script',
      { params: { platform: 'linux', fmt: 'ansible' } })
    playbook.value = r.content
    playbookName.value = r.filename
    playbookNote.value = r.note
  } catch { showToast('取得 playbook 失敗', 'error') }
}
async function copyCmd() {
  try {
    const ok = await copy(localCmd.value)
  if (!ok) showToast('複製失敗，請直接選取下方指令複製', 'warn', 8000)
    copied.value = true
    setTimeout(() => (copied.value = false), 2000)
  } catch { showToast('複製失敗，請手動選取', 'warn') }
}

// 使用者 2026-08-17 明確要求：「本機執行」這條路完成後不明顯——原本只能等下一輪
// 重新掃描或自己猜。改成跑完就地按一下，立即試連一次，成功直接看到 hostname/os，
// 失敗直接看到原因，不用等、不用猜。
const verifyBusy = ref(false)
const verifyResult = ref<{ ok: boolean; hostname?: string; os?: string; error?: string } | null>(null)
async function verifyLocal() {
  if (!cred.platform) return
  verifyBusy.value = true
  verifyResult.value = null
  try {
    const r = await apiFetch<any>('/api/onboard/verify', {
      method: 'POST', body: { ip: props.ip, platform: cred.platform },
    })
    verifyResult.value = r
    if (r.ok) {
      showToast(`驗證成功：${r.hostname || props.ip}`, 'success')
      emit('done')
    } else {
      showToast('驗證失敗，見下方原因', 'error')
    }
  } catch (err: any) {
    verifyResult.value = { ok: false, error: err?.data?.detail ?? '請稍後重試' }
    showToast('驗證失敗', 'error')
  } finally {
    verifyBusy.value = false
  }
}
watch(() => cred.platform, () => { verifyResult.value = null })
async function copyPlaybook() {
  try {
    const ok2 = await copy(playbook.value)
  if (!ok2) showToast('複製失敗，請直接選取下方內容複製', 'warn', 8000)
    pbCopied.value = true
    setTimeout(() => (pbCopied.value = false), 2000)
  } catch { showToast('複製失敗，請手動選取', 'warn') }
}
watch(mode, (m) => {
  clearSecrets()
  if (m === 'local' && !localCmd.value) loadLocalCmd()
  if (m === 'batch' && !playbook.value) loadPlaybook()
})
watch(() => cred.platform, () => { localCmd.value = ''; if (mode.value === 'local') loadLocalCmd() })

// ⚠️ 平台**即時向後端探測，不信登記值**——登記的 OS 可能過時或是假資料
// （實例：.101 登記成 Ubuntu，實際 banner 是 OpenSSH_for_Windows）。
// 拿錯平台的腳本去打一定失敗，所以開啟時就抓一次真實 banner，並顯示衝突警告。
onMounted(async () => {
  try {
    hint.value = await apiFetch<any>('/api/onboard/hint', { params: { ip: props.ip } })
    if (hint.value?.platform) cred.platform = hint.value.platform
  } catch { /* 探測失敗就讓使用者自己選，不擋 */ }
})

async function submit() {
  if (!cred.platform) { showToast('請先選平台', 'warn'); return }
  if (!credential.value && !cred.password) { showToast('請輸入登入密碼，或改挑一組已設定的憑證', 'warn'); return }
  if (!credential.value && labelErr.value) { showToast(labelErr.value, 'warn'); return }
  const label = credential.value ? '' : pwLabel.value.trim()
  autoTagMsg.value = ''
  busy.value = true
  failed.value = null
  startTicker()
  try {
    const r = await apiFetch<any>('/api/onboard', {
      method: 'POST',
      body: {
        ...(credential.value
          ? { ip: props.ip, platform: cred.platform, credential: credential.value }
          : { ip: props.ip, platform: cred.platform, username: cred.username, password: cred.password }),
        ...(noRootKey.value ? { deploy_root_key: false } : {}),
      },
    })
    cred.password = ''
    if (r.ok) {
      showToast(noRootKey.value ? `已納管 ${props.ip}（這次沒有佈 root 收集金鑰）` : `已納管 ${props.ip}`, 'success')
      emit('done')
    } else if (r.script_ok) {
      // 腳本跑成了、帳號也建好了，但**一個欄位都收不到**——這不是「納管失敗」四個字
      // 講得清楚的事。2026-09-22 使用者就是在這裡被誤導：畫面報成功，
      // 然後帳號／軟體／硬體全空，他做了三次才發現。
      // 兩種失敗要分開講，因為下一步完全不同：
      //   腳本失敗 → 帳密或權限問題，重跑
      //   收不到   → 帳號建好了，是平台判錯或收集端問題，重跑沒有用
      failed.value = { stage: r.stage, message: r.message, output: r.output || '', category: r.category, who: r.who }
      showToast('收集帳號已建立，但收不到任何資料', 'error')
    } else {
      failed.value = { stage: r.stage, message: r.message, output: r.output || '', category: r.category, who: r.who }
      showToast(`納管失敗（${r.stage}）`, 'error')
      await autoTag(label, r.message)
    }
  } catch (err: any) {
    failed.value = { stage: 'connect', message: err?.data?.detail ?? '請稍後重試', output: '' }
    showToast('納管失敗', 'error')
  } finally {
    cred.password = ''
    busy.value = false
    stopTicker()
  }
}
</script>

<template>
  <!-- 點背景**不關視窗**（2026-09-17 使用者：「這個頁面如果我沒有點好，很容易整個頁面就跳掉」）。
       這幾個視窗都要打字（密碼、原因），點歪一下就整個關掉、打的東西全沒了。
       關閉一律走「取消」按鈕——明確的動作才關，滑鼠失手不算。 -->
    <div class="modal-mask">
    <div class="modal" :class="{ wide: mode === 'batch' }">
      <div class="mhead">⚡ 一鍵納管 — {{ ip }}</div>
      <div v-if="hostname || serial || basis" class="msum" data-test="modal-target">
        <div><b>主機</b>{{ hostname || '—' }}　<b>IP</b>{{ ip }}　<b>資產序號</b>{{ serial || '—' }}</div>
        <div v-if="basis"><b>平台判定</b>{{ basis }}</div>
        <div><b>將建立</b>唯讀收集帳號、收集公鑰（sudoers 只開唯讀指令）；<b>不建立</b>其他帳號、不改其他設定。</div>
      </div>

      <!-- 兩條路：拿得到帳密就遠端；拿不到（或人就在機器旁）就複製指令本機跑 -->
      <div class="mtabs">
        <button class="mtab" :class="{ on: mode === 'remote' }" @click="mode = 'remote'">遠端納管（要帳密）</button>
        <button class="mtab" :class="{ on: mode === 'local' }" @click="mode = 'local'">本機執行（不用帳密）</button>
        <button class="mtab" :class="{ on: mode === 'batch' }" @click="mode = 'batch'">整批佈署</button>
      </div>

      <p class="mhint">
        <template v-if="mode === 'remote'">
          系統會用下方帳密登入這台，建立唯讀收集帳號，之後自動收集。
          <br><b>帳密只用這一次，不會被儲存</b>（不進資料庫、不寫紀錄）。
        </template>
        <template v-else-if="mode === 'local'">
          複製指令、到那台機器上執行即可，<b>完全不需要密碼</b>。
          適合：拿不到管理員帳密、Windows 單機沒網域、或你人就坐在那台前面。
        </template>
        <template v-else>
          把下面的 Ansible playbook 交給資安／維運，一次佈完整批 Linux 主機，
          不用一台一台點。<br>公鑰是<b>現在即時產生</b>的，永遠跟收集端同步——
          不要另外存一份舊的下來用（金鑰換過之後那份會安靜地失效：每台都佈成功，
          但收集全部連不進來）。
        </template>
      </p>
      <label v-if="mode !== 'batch'" class="mf">平台
        <select v-model="cred.platform">
          <option value="">— 請選 —</option>
          <option value="linux">Linux</option>
          <option value="aix">AIX</option>
          <option value="windows">Windows</option>
        </select>
        <span v-if="hint && hint.platform" class="mguess">
          實測研判：{{ hint.platform === 'windows' ? 'Windows' : 'Linux' }}
          <template v-if="hint.confidence === 'confirmed'">（{{ hint.banner }}，確定）</template>
          <template v-else>（{{ hint.evidence }}，推測）</template>
        </span>
        <span v-else-if="osGuess" class="mguess">研判：{{ osGuess }}</span>
        <!-- 誠實標示：AIX 從外面認不出來，不要讓「研判 Linux」被當成已經確認 -->
        <span class="ahint">AIX 從網路上分辨不出來（SSH banner 跟 Linux 一樣），
          若這台是 AIX 請自己選——選錯平台腳本一定失敗。</span>
      </label>
      <p v-if="hint && hint.conflict" class="mconflict">
        ⚠ {{ hint.conflict }}——請以實測為準，登記資料可能過時或有誤。
      </p>
      <!-- 遠端：要帳密 -->
      <template v-if="mode === 'remote'">
        <template v-if="cred.platform === 'linux' || cred.platform === 'aix'">
        <label class="mf">登入憑證
          <select v-model="credential">
            <option value="">自己輸入帳號密碼（用完即丟）</option>
            <option v-for="c in credOptions" :key="c.name" :value="c.name" :disabled="c.in_scope === false">{{ c.name }}（{{ c.username }}{{ c.scope ? `，適用 ${c.scope}` : '' }}{{ c.in_scope === false ? '，不在範圍' : suggested === c.name ? '，最精確' : '' }}）</option>
          </select>
          <InfoNote>只能挑「系統設定 → 收集身分 → 收集憑證」裡已設定的 SSH 憑證；密碼不會顯示、也不用再打。這組憑證只用來這次登入目標機、佈好收集帳號，之後的收集不會用它。目標 IP 不在這組的適用範圍就不會使用，每次使用都會留下紀錄。</InfoNote>
        </label>
        </template>
        <label v-if="!credential" class="mf">登入帳號
          <input v-model="cred.username" autocomplete="off"
                 :placeholder="cred.platform === 'windows' ? '例：Administrator' : '例：sysinfra'" />
          <span v-if="cred.platform" class="ahint">{{ ACCOUNT_HINT[cred.platform] }}</span>
        </label>
        <p v-if="cred.platform === 'windows'" class="mtip">
          💡 拿不到帳密、或你就坐在這台前面？改用上面的「本機執行」分頁，不需要密碼。
        </p>
        <label v-if="!credential" class="mf">登入密碼
          <input v-model="cred.password" type="password" autocomplete="new-password" @keyup.enter="primary" />
        </label>
        <label v-if="!credential" class="mf">這組密碼的代號（選填）
          <InfoNote>例：A、B、PAM-1。帳密被拒會自動貼標籤「試過A失敗」，下次就知道這台要換哪一組。<b>只記代號，不存密碼</b>。這台沒登記就沒有「台」可掛標籤，會寫出來。</InfoNote>
          <input v-model="pwLabel" :maxlength="LABEL_MAX" autocomplete="off" placeholder="A" />
          <span v-if="labelErr" class="ahint" style="color: var(--bad)">{{ labelErr }}</span>
        </label>
        <label v-if="cred.platform === 'linux' || cred.platform === 'aix'" class="mf mrow" data-test="no-root-key">
          <span><input v-model="noRootKey" type="checkbox"> 不佈 root 收集金鑰</span>
          <InfoNote>預設會佈：沒有可用 sudo 的 Linux 與 AIX，收集端用一把受限的 root 金鑰收需要 root 的項目（只限收集器位址、不可開終端機、不可轉發）。勾了這次就不佈，需要 root 的收集項目會是權限不足；結果與納管紀錄會寫明「這次選了不佈 root 收集金鑰」。這台若已有先前佈的那一把，這次不會動它，要移除請撤銷納管。</InfoNote>
        </label>
        <p v-if="autoTagMsg" class="ahint">{{ autoTagMsg }}</p>
        <p v-if="previewErr" class="ahint" style="color: var(--bad)" data-test="preview-err">{{ previewErr }}</p>
        <div v-if="preview" class="pvbox" data-test="onboard-preview">
          <div><b>目標</b>{{ preview.ip }}<template v-if="preview.hostname">（{{ preview.hostname }}）</template></div>
          <div v-if="preview.refusal" class="pvbad"><b>不能納管</b>{{ preview.refusal }}</div>
          <div><b>登入</b><template v-if="preview.chosen">{{ preview.chosen.name }}<template v-if="preview.chosen.username">（{{ preview.chosen.username }}）</template>
            <span v-if="!preview.chosen.usable" class="pvbad">・{{ preview.chosen.reason }}</span>
            <span v-else-if="!preview.chosen.in_scope" class="pvbad">・{{ preview.chosen.reason }}</span><span v-else>・在適用範圍內</span></template>
            <template v-else>自己輸入的帳號（{{ cred.username || '—' }}），密碼用完即丟</template></div>
          <div v-if="preview.pref" data-test="onboard-pref"><b>既有指定</b>{{ preview.pref.name }}
            <span v-if="!preview.pref.in_scope" class="pvbad">・{{ preview.pref.note }}（範圍 {{ preview.pref.scope }}）</span><span v-else>・在適用範圍內</span></div>
          <div v-if="preview.root_key_note"><b>root 金鑰</b>{{ preview.root_key_note }}</div>
          <div v-if="preview.script_error" class="pvbad"><b>腳本</b>{{ preview.script_error }}</div>
          <details v-else><summary>腳本全文（sha256 {{ (preview.sha256 || '').slice(0, 12) }}…<template v-if="preview.bundle_sha256 && preview.bundle_sha256 !== preview.sha256">・原包 {{ preview.bundle_sha256.slice(0, 12) }}…</template>）</summary><pre class="cmdbox pvscript">{{ preview.script }}</pre></details>
        </div>
        <div class="macts">
          <button class="btn primary" :disabled="busy || previewBusy" data-test="onboard-primary" @click="primary">
            {{ busy ? `納管中… ${elapsed}s` : previewBusy ? '預覽中…' : preview ? '確認納管' : '預覽' }}
          </button>
          <button class="btn ghost" :disabled="busy" @click="closeIt()">取消</button>
        </div>
        <!-- 失敗：結果留在原地，不用換頁去納入管理頁找 -->
        <div v-if="failed && !busy" class="failbox">
          <div class="fb-head">
            納管失敗 · 階段 <b>{{ failed.stage }}</b>
          </div>
          <p v-if="failed.category" class="fb-msg" data-test="fail-category">失敗類別 <b>{{ failed.category }}</b><template v-if="failed.who">・下一步找：{{ failed.who }}</template></p>
          <p class="fb-msg">{{ failed.message }}</p>
          <pre v-if="failed.output" class="cmdbox short">{{ failed.output }}</pre>
          <p class="ahint">
            <b>connect</b> = 還沒進到目標機（帳密錯／連不上／平台選錯）；
            <b>execute</b> = 進去了但腳本沒跑完（多半權限或 sudo）。
            這筆已存進納管紀錄，之後在「納入管理」頁最下方也查得到。
          </p>
        </div>

        <!-- 執行中：講清楚現在在做什麼、還要多久，而不是一顆轉不停的圈圈 -->
        <div v-if="busy" class="working">
          <span class="dots"><i /><i /><i /></span>
          <div class="w-txt">
            <!-- 有拿到目標主機的實際輸出就顯示它；那是機器自己說的，不是前端猜的 -->
            <template v-if="stage">
              <b class="stage">{{ stage }}</b>
              <div v-if="stageLines.length" class="stage-log">
                <div v-for="(l, i) in stageLines.slice(-6)" :key="i">{{ l }}</div>
              </div>
            </template>
            <template v-else-if="elapsed <= ONBOARD_LIMIT">
              正在以 <b>{{ cred.username }}</b> 登入 <b>{{ ip }}</b>…
              還沒收到目標主機的回應（SSH 連線建立中）。
            </template>
            <template v-else>
              已超過預期的 {{ ONBOARD_LIMIT }} 秒，仍在等後端回覆。
              多半是網路或 SSH 連線卡住；等它自己逾時即可，
              <b>結果無論成敗都會寫進納管紀錄</b>，關掉這個視窗也查得到。
            </template>
          </div>
        </div>
      </template>

      <!-- 整批：給維運的 Ansible playbook（只有 Linux 有；AIX 不支援 Ansible） -->
      <template v-else-if="mode === 'batch'">
        <p v-if="playbookNote" class="ahint" style="margin-bottom:6px">
          {{ playbookNote }}｜存成 <code>{{ playbookName }}</code>
        </p>
        <textarea v-if="playbook" class="cmdbox tall" readonly :value="playbook"
                  @focus="($event.target as HTMLTextAreaElement).select()" />
        <p v-else class="ahint">產生中…</p>
        <p class="mtip">
          AIX 不在這裡：Ansible 不支援 AIX。那 8 台請改用「本機執行」分頁、平台選 AIX，
          把指令交給人以 root 跑一次。
        </p>
        <div class="macts">
          <button class="btn primary" :disabled="!playbook" @click="copyPlaybook">
            {{ pbCopied ? '✓ 已複製' : '複製 playbook' }}
          </button>
          <button class="btn ghost" @click="closeIt()">關閉</button>
        </div>
      </template>

      <!-- 本機：給指令自己跑 -->
      <template v-else>
        <p v-if="localNote" class="ahint" style="margin-bottom:6px">{{ localNote }}</p>
        <textarea v-if="localCmd" class="cmdbox" readonly :value="localCmd" @focus="($event.target as HTMLTextAreaElement).select()" />
        <p v-else class="ahint">選好平台後會產生指令。</p>
        <div class="macts">
          <button class="btn primary" :disabled="!localCmd" @click="copyCmd">
            {{ copied ? '✓ 已複製' : '複製指令' }}
          </button>
          <button class="btn ghost" :disabled="!cred.platform || verifyBusy" @click="verifyLocal">
            {{ verifyBusy ? '驗證中…' : '✓ 跑完了，驗證看看' }}
          </button>
          <button class="btn ghost" @click="closeIt()">關閉</button>
        </div>
        <p class="ahint" style="margin-top:8px">
          在目標機貼上指令執行完之後，按「驗證看看」立即試連一次——
          不用等重新掃描，成功會直接顯示抓到的主機名稱／作業系統。
        </p>
        <div v-if="verifyResult" class="vresult" :class="{ ok: verifyResult.ok }">
          <template v-if="verifyResult.ok">
            ✓ 驗證成功——已收到
            <b>{{ verifyResult.hostname || '（無主機名稱）' }}</b>
            <span v-if="verifyResult.os">／{{ verifyResult.os }}</span>
          </template>
          <template v-else>
            ✗ 驗證失敗：{{ verifyResult.error }}
          </template>
        </div>
      </template>
    </div>
  </div>
</template>

<style scoped>
.stage { color: var(--brand-dark); font-size: 12px; }
.stage-log { font-family: ui-monospace, Consolas, monospace; font-size: 10px; line-height: 1.6;
  color: var(--muted); margin-top: 5px; max-height: 90px; overflow: auto; }
.failbox { border: 1px solid var(--bad); background: var(--bad-soft); padding: 10px 12px; margin-top: 12px; }
.vresult { margin-top: 10px; padding: 9px 11px; border-radius: 6px; font-size: 12px; line-height: 1.6;
  border: 1px solid var(--bad); background: var(--bad-soft); color: var(--ink); }
.vresult.ok { border-color: var(--good, #009142); background: rgba(0,145,66,.1); }
.vresult b { color: var(--brand-dark); }
.fb-head { font-size: 12px; font-weight: 700; color: var(--bad); }
.fb-msg { font-size: 11.5px; color: var(--ink); line-height: 1.6; margin: 6px 0; }
.cmdbox.short { height: 110px; }
.mrow span { display: inline-flex; gap: 6px; align-items: center; color: var(--ink-soft); }
.pvbox { font-size: 12px; background: var(--sub); border: 1px solid var(--border); border-radius: 8px; padding: 8px 10px; margin: 0 0 10px; line-height: 1.7; }
.pvbox b { color: var(--ink-soft); margin-right: 6px; font-weight: 600; }
.pvbad { color: var(--bad); }
pre.pvscript { height: 160px; margin-top: 6px; }

.working { display: flex; gap: 10px; align-items: flex-start; margin-top: 12px;
  padding: 9px 11px; border: 1px solid var(--border-strong); background: var(--card); border-radius: 6px; }
.w-txt { font-size: 11px; color: var(--muted); line-height: 1.6; }
.w-txt b { color: var(--ink-soft); }
.dots { display: inline-flex; gap: 3px; padding-top: 5px; flex-shrink: 0; }
.dots i { width: 5px; height: 5px; border-radius: 50%; background: var(--brand);
  animation: blink 1.2s infinite ease-in-out; }
.dots i:nth-child(2) { animation-delay: .2s; }
.dots i:nth-child(3) { animation-delay: .4s; }
@keyframes blink { 0%, 80%, 100% { opacity: .25; } 40% { opacity: 1; } }

.modal-mask { position: fixed; inset: 0; background: rgba(0,0,0,.55); display: flex;
  align-items: center; justify-content: center; z-index: 50; }
.modal.wide { width: 640px; }
.modal { width: 380px; max-width: 92vw; background: var(--card-solid, #12211c);
  border: 1px solid var(--border-strong); border-radius: 12px; padding: 22px 24px; }
.mhead { font-size: 15px; font-weight: 700; margin-bottom: 10px; color: var(--brand-dark); }
.msum { font-size: 12px; background: var(--sub); border: 1px solid var(--border); border-radius: 8px; padding: 8px 10px; margin: 0 0 12px; line-height: 1.7; }
.msum b { color: var(--ink-soft); margin-right: 4px; font-weight: 600; }
.mhint { font-size: 11.5px; color: var(--muted); line-height: 1.6; margin: 0 0 16px; }
.mhint code { color: var(--brand-dark); }
.mf { display: flex; flex-direction: column; gap: 4px; font-size: 12px; color: var(--muted); margin-bottom: 12px; }
.mf input, .mf select { font-family: inherit; font-size: 13px; padding: 8px 10px;
  border: 1px solid var(--border-strong); background: var(--card); color: var(--ink); border-radius: 6px; }
.mguess { font-size: 11px; color: var(--brand-dark); }
.ahint { font-size: 10.5px; color: var(--muted); line-height: 1.5; }
.mtabs { display: flex; gap: 4px; margin-bottom: 12px; }
.mtab { flex: 1; font-family: inherit; font-size: 11.5px; padding: 6px 8px; cursor: pointer;
  border: 1px solid var(--border-strong); background: transparent; color: var(--muted); border-radius: 6px; }
.mtab.on { border-color: var(--brand); color: var(--brand-dark); background: rgba(0,145,66,.1); font-weight: 700; }
.cmdbox.tall { height: 300px; }
/* <pre> 預設 white-space:pre 不換行，主機吐回來的長訊息會整行衝出畫面右邊
   （2026-09-08 公司截圖：sudo 那句 `either use` 之後全被切掉，看不到重點）。
   .cmdbox 雖然有 word-break:break-all，但沒有允許換行時它不生效。 */
pre.cmdbox { white-space: pre-wrap; overflow: auto; margin: 0; }
.mhint code, .ahint code { font-family: ui-monospace, Consolas, monospace; color: var(--brand-dark); }
.cmdbox { width: 100%; height: 110px; font-family: ui-monospace, Consolas, monospace;
  font-size: 10px; line-height: 1.4; padding: 8px; border: 1px solid var(--border-strong);
  background: var(--card); color: var(--ink); border-radius: 6px; resize: vertical; word-break: break-all; }
.mtip { font-size: 11px; color: var(--ink-aux); background: rgba(127,179,234,.1);
  border-radius: 6px; padding: 7px 10px; margin: -4px 0 12px; line-height: 1.5; }
.mconflict { font-size: 11.5px; color: var(--warn-text); background: rgba(255,184,103,.1);
  border: 1px solid rgba(255,184,103,.3); border-radius: 6px; padding: 7px 10px; margin: -4px 0 12px; }
.macts { display: flex; gap: 10px; margin-top: 6px; }
.btn { font-family: inherit; font-size: 12.5px; font-weight: 700; padding: 9px 20px;
  border: none; border-radius: 6px; cursor: pointer; }
.btn.primary { background: var(--brand); color: #fff; }
.btn.primary:hover:not(:disabled) { background: var(--brand-dark); }
.btn.ghost { background: var(--card); border: 1px solid var(--border-strong); color: var(--ink-soft); }
.btn:disabled { opacity: .6; cursor: not-allowed; }
</style>
