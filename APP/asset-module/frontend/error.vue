<script setup lang="ts">
// 2.118.0（W-U100）全站錯誤頁（找不到頁面、頁面出錯）。原本用 Nuxt 預設頁，「回首頁」連到 / 之後轉 1.1 今日概況；
// 1.1 可能被管理員藏起來，所以「回首頁」改走系統入口 ENTRY_PATH（照這個人看得到的選單＋指定首頁決定落地頁）。
// R1（審查第 7 點）：主文固定繁體中文「這一頁打不開」＋狀態碼；原始錯誤訊息（常是英文）收進「詳細」，預設不展開。
import type { NuxtError } from '#app'
import { ENTRY_PATH } from '~/utils/navVisibility'
const props = defineProps<{ error: NuxtError }>()
const code = computed(() => props.error?.statusCode ?? 500)
const sub = computed(() => (code.value === 404 ? '找不到這一頁' : '頁面發生錯誤'))
const detail = computed(() => [props.error?.statusMessage, props.error?.message].filter(Boolean).join('：'))
function goHome() { return clearError({ redirect: ENTRY_PATH }) }
</script>

<template>
  <div class="errpage" data-testid="error-page">
    <div class="box">
      <h1 data-testid="error-title">這一頁打不開</h1>
      <div class="code">{{ code }}・{{ sub }}</div>
      <details v-if="detail" class="msg" data-testid="error-detail"><summary>詳細</summary>{{ detail }}</details>
      <button type="button" class="pri" data-testid="error-home" @click="goHome">回首頁</button>
    </div>
  </div>
</template>

<style scoped>
.errpage { min-height: 100vh; display: flex; align-items: center; justify-content: center; background: var(--paper); color: var(--ink);
  font-family: 'Noto Sans TC', 'Microsoft JhengHei', system-ui, sans-serif; }
.box { background: var(--card); border: 1px solid var(--border); border-radius: var(--radius); box-shadow: var(--shadow); padding: 28px 36px; text-align: center; min-width: 320px; max-width: 560px; }
h1 { font-size: 22px; margin: 0 0 6px; }
.code { font-family: var(--disp); font-size: 15px; color: var(--muted); margin-bottom: 12px; }
.msg { color: var(--ink-soft); font-size: 12.5px; margin: 0 0 14px; word-break: break-all; text-align: left; }
.msg summary { cursor: pointer; color: var(--ink-aux); text-align: center; }
.pri { font: inherit; font-size: 14px; padding: 7px 18px; border-radius: 8px; border: 0; background: var(--brand); color: var(--type-on); cursor: pointer; }
.pri:hover { background: var(--brand-hover); }
</style>
