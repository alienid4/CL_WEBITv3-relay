<script setup lang="ts">
// 6.2 設備收集四個頁籤共用（U121）：收集失敗那一格——分類字樣（照 onboard_engine 既有錯誤分類）＋點開看原文。
// 只有「連不到（逾時）」才在註裡寫可能原因；其他分類不猜（以前 SAN 一律寫「多半是防火牆」，已拿掉）。
import { failKind, failText } from '~/utils/deviceReach'

const props = defineProps<{ msg: string; at?: string | null; kindLabel?: string | null; prefix?: boolean }>()
const kind = computed(() => failKind(props.msg))
</script>

<template>
  <span class="dfail" data-test="dfail">
    <b class="lab">{{ prefix ? '失敗：' : '' }}{{ failText(msg, kindLabel) }}</b><span v-if="at" class="at">{{ String(at).slice(5, 16) }}</span>
    <InfoNote v-if="kind === 'timeout'">送出連線後沒有回音。可能是防火牆沒開通、設備關機、位址錯或回程路由；可先按「測連線」確認目的埠，或改用離線匯入。</InfoNote>
    <details class="raw"><summary>原文</summary><div class="txt">{{ msg }}</div></details>
  </span>
</template>

<style scoped>
.dfail { display: inline-flex; flex-wrap: wrap; gap: 4px; align-items: baseline; max-width: 340px; }
.lab { color: var(--bad); font-size: 12px; }
.at { color: var(--muted); font-size: 11px; }
.raw { width: 100%; font-size: 11px; color: var(--ink-soft); }
.raw summary { cursor: pointer; color: var(--ink-aux); }
.txt { white-space: normal; word-break: break-word; margin-top: 2px; }
</style>
