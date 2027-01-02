<script setup lang="ts">
// 2.118.0（W-U100）：這頁＝使用者口中的「功能開關」，分兩區——上區「頁面（只藏入口）」（V2PageVisibility，選單逐頁顯示／隱藏＋首頁），
// 下區「模組（停用功能）」＝下面原本的模組清單，行為不動。
// ⚙ 開發工具 › 功能模組管理（2.056.3，V56 第 4 批；原舊 /settings 的 modules 分頁）。⚠D5（停用登入、寫入密碼保護）純搬移：
//   2.083.2 C3：停用登入、寫入密碼保護搬到 🛠 開發協作 › 測試開關（components/v2/TestSwitches.vue）；這裡只剩模組清單。
//   模組名稱裡的「未實機驗證」拆成獨立一欄「驗證」，名稱只留模組本身。
const { showToast } = useToast()
const route = useRoute()
const { flags, ensureLoaded, setEnabled } = useFeatureFlags()
const errMsg = (e: any, d: string) => { const x = e?.data?.detail; return typeof x === 'string' ? x : x?.message ?? d }

const togglingKey = ref<string | null>(null)
const flagErr = ref('')
async function toggleModule(moduleKey: string, enabled: boolean) {
  togglingKey.value = moduleKey
  flagErr.value = ''
  try { await setEnabled(moduleKey, enabled) } catch (err: any) { flagErr.value = errMsg(err, '切換失敗') } finally { togglingKey.value = null }
}
const disabledRow = computed<any>(() => {
  const key = route.query.disabled as string | undefined
  if (!key) return null
  return flags.value.find((f: any) => f.module_key === key) ?? { module_key: key, label: key, enabled: false }
})
const disabledModuleLabel = computed(() => (disabledRow.value ? splitLabel(disabledRow.value.label).name : null))
// NB 12-11 Q8MZT：導過來時講清楚是「安裝預設停用」還是「哪天被改成停用」，並可直接在這一行啟用
const disabledWhen = computed(() => (disabledRow.value?.updated_at ? `${disabledRow.value.updated_at} 改為停用` : '安裝時預設停用'))
const UNVERIFIED = /[（(，,]\s*未實機驗證\s*[）)]?/
function splitLabel(label: string) {
  if (!UNVERIFIED.test(label || '')) return { name: label, verify: '' }     // 沒標未驗證≠已驗證，不替它宣稱
  let name = label.replace(UNVERIFIED, '')
  if (name.includes('（') && !name.includes('）')) name += '）'        // 「儲存設備 API（Dell Unity，未實機驗證）」→ 補回括號
  return { name, verify: '未實機驗證' }
}
const rows = computed(() => flags.value.map((f: any, i: number) => ({ ...f, __no: i + 1, ...splitLabel(f.label), state: f.enabled ? '已啟用' : '已停用' })))
// 原文只給管理員（總開關）：看與改都只有管理員
const { apiFetch } = useApi()
const { isAdmin } = useAuth()
const rawMask = ref<boolean | null>(null)
const rawLocked = ref(false)        // 登入停用中：後端拒絕修改
const rawBusy = ref(false)
const rawErr = ref('')
async function loadRawMask() {
  if (!isAdmin.value) return
  try {
    const r = await apiFetch<{ enabled: boolean; locked: boolean }>('/api/admin/raw-mask')
    rawMask.value = r.enabled
    rawLocked.value = r.locked
  } catch (e: any) { rawErr.value = errMsg(e, '原文遮罩狀態讀取失敗') }
}
async function setRawMask(enabled: boolean) {
  rawBusy.value = true
  rawErr.value = ''
  try {
    rawMask.value = (await apiFetch<{ enabled: boolean }>('/api/admin/raw-mask', { method: 'PUT', body: { enabled } })).enabled
    showToast(rawMask.value ? '已打開：原文只給管理員' : '已關閉：原文所有登入者都看得到', rawMask.value ? 'success' : 'warn')
  } catch (e: any) { showToast(errMsg(e, '設定失敗'), 'error', 8000) } finally { rawBusy.value = false }
}
onMounted(() => { ensureLoaded(); loadRawMask() })
</script>


<template>
  <div>
    <p v-if="disabledRow && !disabledRow.enabled" class="warnline" data-test="mod-disabled">「{{ disabledModuleLabel }}」目前停用中（{{ disabledWhen }}）
      <button type="button" class="chip" :disabled="togglingKey === disabledRow.module_key" @click="toggleModule(disabledRow.module_key, true)">{{ togglingKey === disabledRow.module_key ? '處理中…' : '啟用' }}</button>
      <InfoNote>只有管理員能開關，開了之後全站有權限的人選單上都看得到。預設停用的是新功能、未實機驗證、或會連線到設備的功能；唯讀查詢類（例：影響範圍查詢）確認資料夠了就可以開。</InfoNote></p>
    <p v-else-if="disabledRow" class="okline">「{{ disabledModuleLabel }}」已啟用，可以回上一頁再進去。</p>
    <!-- 2.118.0（W-U100）上區：頁面（只藏入口）；下區：模組（停用功能，原本的模組開關，行為不動） -->
    <V2PageVisibility />
    <div class="sect" data-testid="mod-sect"><b class="ttl">模組（停用功能）</b>
      <InfoNote>關掉一個模組＝後端路由層真的擋下，網址直接打也進不去；歸這個模組的頁，一般同仁的選單上也不出現。只有管理員能開關。</InfoNote></div>
    <p v-if="flagErr" class="err">{{ flagErr }}</p>
    <p class="muted">停用登入、寫入保護在 <NuxtLink to="/v2/devkit?tab=test">🛠 開發協作 › 測試開關</NuxtLink></p>
    <V2Table :rows="rows" prefix="M" :max="200" empty="沒有功能模組"
             :cols="[{ k: 'name', label: '模組' }, { k: 'verify', label: '驗證' }, { k: 'state', label: '狀態' }, { k: 'ops', label: '操作', text: () => '' }]">
      <template #cell-ops="{ row }">
        <button type="button" class="chip" :disabled="togglingKey === row.module_key" @click="toggleModule(row.module_key, !row.enabled)">{{ togglingKey === row.module_key ? '處理中…' : row.enabled ? '停用' : '啟用' }}</button>
      </template>
    </V2Table>

    <p v-if="rawErr" class="err">{{ rawErr }}</p>
    <div v-if="rawMask !== null" class="sect" data-test="raw-mask"><b class="ttl">原文只給管理員</b>
      <InfoNote>打開時，一般與唯讀帳號看不到：組態檢核的整份主機輸出、SAN 交換器的整份指令輸出、服務與軟體收集及關聯圖重建的整輪錯誤訊息；批次查詢與存檔後的收集錯誤只顯示「僅管理員可看」。其他欄位這一版還沒遮。登入停用時全部看得到。每次開關都記在操作紀錄。</InfoNote>
      <span :class="rawMask ? 'okline' : 'err'">{{ rawMask ? '已打開' : '已關閉' }}</span>
      <button type="button" class="chip" :disabled="rawBusy || rawLocked" data-test="raw-mask-toggle" @click="setRawMask(!rawMask)">{{ rawBusy ? '處理中…' : rawMask ? '關閉' : '打開' }}</button>
      <template v-if="rawLocked"><span class="err">不能改</span><InfoNote>登入功能停用中，任何人打開網頁都算管理員，所以這個開關鎖住。停用期間原文全部看得到；恢復登入後，用管理員帳號才能改。</InfoNote></template>
    </div>
  </div>
</template>

<style scoped>
.okline { color: var(--good); }
.sect { display: flex; align-items: center; gap: 8px; border-top: 1px solid var(--line); padding-top: 12px; margin-top: 6px; }
.ttl { font-size: 15px; color: var(--ink); }
.card { border: 1px solid var(--border); border-radius: var(--radius); background: var(--card); padding: 10px 14px; margin-bottom: 12px; }
.ct { font-size: 13px; font-weight: 700; color: var(--ink-soft); margin-bottom: 6px; }
.bar { display: flex; gap: 10px; align-items: center; flex-wrap: wrap; font-size: 13px; }
.in { font-family: inherit; font-size: 13px; padding: 4px 8px; border: 1px solid var(--border-strong); border-radius: 6px; background: var(--card); color: var(--ink); max-width: 220px; }
.btn { border: 1px solid var(--brand); background: var(--brand); color: var(--card); border-radius: 8px; padding: 5px 14px; font-size: 13px; font-family: inherit; cursor: pointer; }
.btn:disabled { opacity: .5; }
.chip { font-family: inherit; font-size: 12px; padding: 3px 10px; border-radius: 16px; border: 1px solid var(--border-strong); background: var(--card); color: var(--ink-aux); cursor: pointer; }
.muted { color: var(--muted); font-size: 13px; }
.fold { margin: 14px 0 8px; font-size: 13px; }
.fold > summary { cursor: pointer; color: var(--ink-soft); font-weight: 700; padding: 6px 2px; }
.warnbar { background: var(--warn-soft); color: var(--warn-text); border-radius: 8px; padding: 8px 12px; margin: 6px 0 10px; font-weight: 700; }
.bad, .err, .warnline { color: var(--bad); font-size: 13px; }
</style>
