<script setup lang="ts">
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
const disabledModuleLabel = computed(() => {
  const key = route.query.disabled as string | undefined
  if (!key) return null
  return flags.value.find((f: any) => f.module_key === key)?.label ?? key
})
const UNVERIFIED = /[（(，,]\s*未實機驗證\s*[）)]?/
function splitLabel(label: string) {
  if (!UNVERIFIED.test(label || '')) return { name: label, verify: '' }     // 沒標未驗證≠已驗證，不替它宣稱
  let name = label.replace(UNVERIFIED, '')
  if (name.includes('（') && !name.includes('）')) name += '）'        // 「儲存設備 API（Dell Unity，未實機驗證）」→ 補回括號
  return { name, verify: '未實機驗證' }
}
const rows = computed(() => flags.value.map((f: any, i: number) => ({ ...f, __no: i + 1, ...splitLabel(f.label), state: f.enabled ? '已啟用' : '已停用' })))
onMounted(() => { ensureLoaded() })
</script>


<template>
  <div>
    <p v-if="disabledModuleLabel" class="warnline">「{{ disabledModuleLabel }}」目前停用中，要用請在下面啟用。</p>
    <p v-if="flagErr" class="err">{{ flagErr }}</p>
    <p class="muted">停用登入、寫入保護在 <NuxtLink to="/v2/devkit?tab=test">🛠 開發協作 › 測試開關</NuxtLink></p>
    <V2Table :rows="rows" prefix="M" :max="200" empty="沒有功能模組"
             :cols="[{ k: 'name', label: '模組' }, { k: 'verify', label: '驗證' }, { k: 'state', label: '狀態' }, { k: 'ops', label: '操作', text: () => '' }]">
      <template #cell-ops="{ row }">
        <button type="button" class="chip" :disabled="togglingKey === row.module_key" @click="toggleModule(row.module_key, !row.enabled)">{{ togglingKey === row.module_key ? '處理中…' : row.enabled ? '停用' : '啟用' }}</button>
      </template>
    </V2Table>

  </div>
</template>

<style scoped>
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
