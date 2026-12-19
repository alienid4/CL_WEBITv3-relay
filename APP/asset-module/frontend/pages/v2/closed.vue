<script setup lang="ts">
// 2.118.0（W-U100）說明頁，三種情況共用：
//  ?from=<原網址>：那一頁目前被藏起來（任何人都先看到這張；管理員多「仍要預覽」「到功能開關」）
//  ?none=1：目前登入者一頁都看不到（保底頁：上面不放會再觸發重導的按鈕，避免無限重導）
//  ?err=1：選單設定讀不到（不當成全部顯示，給重試）
// 字面刻意不寫「已關閉／已停用」：這只是藏入口，不是權限控管（Antigravity 2a）。
definePageMeta({ layout: 'v2' })
import { ENTRY_PATH, navItemFor } from '~/utils/navVisibility'
const route = useRoute()
const { isAdmin } = useAuth()
const vis = useNavVisibility()
const q = (k: string) => (typeof route.query[k] === 'string' ? String(route.query[k]) : '')
const from = computed(() => { const f = q('from'); return f.startsWith('/') && !f.startsWith('//') ? f : '' })
const mode = computed<'none' | 'err' | 'hidden'>(() => (q('none') === '1' ? 'none' : q('err') === '1' ? 'err' : 'hidden'))
const item = computed(() => (from.value ? navItemFor(from.value) : null))
function preview() {
  if (!item.value || !from.value) return
  vis.allowPreview(item.value.to)
  return navigateTo(from.value)
}
async function retry() {
  if (await vis.ensureLoaded(true)) return navigateTo(from.value || ENTRY_PATH)
}
</script>

<template>
  <div class="closed" data-testid="nav-closed">
    <template v-if="mode === 'none'">
      <h1 data-testid="nav-closed-none">目前沒有可使用的頁面，請聯絡管理員</h1>
    </template>
    <template v-else-if="mode === 'err'">
      <h1>選單設定讀不到</h1>
      <p class="err" data-testid="nav-closed-err">{{ vis.error.value || '請稍後再試' }}</p>
      <div class="acts"><button type="button" class="pri" @click="retry">重試</button></div>
    </template>
    <template v-else>
      <h1 data-testid="nav-closed-title">這一頁目前在這台系統沒有開放</h1>
      <p v-if="item" class="muted">{{ item.no }} {{ item.label }}</p>
      <div class="acts">
        <NuxtLink :to="ENTRY_PATH" class="pri" data-testid="nav-closed-back">返回首頁</NuxtLink>
        <template v-if="isAdmin && item">
          <button type="button" class="ghost" data-testid="nav-closed-preview" @click="preview">仍要預覽（僅管理員）</button>
          <NuxtLink to="/v2/settings?st=dev&sub=modules" class="ghost" data-testid="nav-closed-editor">到功能開關</NuxtLink>
        </template>
      </div>
    </template>
  </div>
</template>

<style scoped>
.closed { max-width: 560px; margin: 60px auto; background: var(--card); border: 1px solid var(--border); border-radius: var(--radius); box-shadow: var(--shadow); padding: 28px 30px; text-align: center; }
h1 { font-size: 20px; font-weight: 700; color: var(--ink); margin: 0 0 10px; }
.muted { color: var(--muted); font-size: 13px; margin: 0 0 14px; }
.err { color: var(--bad); font-size: 13px; }
.acts { display: flex; gap: 10px; justify-content: center; flex-wrap: wrap; margin-top: 14px; }
.pri { font: inherit; font-size: 14px; padding: 7px 16px; border-radius: 8px; border: 0; background: var(--brand); color: var(--type-on); text-decoration: none; cursor: pointer; }
.pri:hover { background: var(--brand-hover); }
.ghost { font: inherit; font-size: 14px; padding: 6px 14px; border-radius: 8px; border: 1px solid var(--border-strong); background: var(--card); color: var(--ink); text-decoration: none; cursor: pointer; }
.ghost:hover { border-color: var(--brand); color: var(--brand-dark); }
</style>
