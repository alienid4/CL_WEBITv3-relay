<script setup lang="ts">
// 6.2 設備收集四個頁籤共用的「範圍」欄格（U139）：單行文字，點了開「判定依據」面板（單台人工確認也在那裡）。
// 在用寫「在用」（純文字、不是徽章）；待確認／疑似沒在用寫來源標籤；人工確認過的寫「人工：…」。文字一律用後端 layer／reason 組出，理由碼沒見過也只是少一段來源標籤，白話原因在面板與提示字裡直接顯示後端給的文字。
import type { DeviceScope } from '~/composables/useDeviceScope'
import { markIneffective, retiredAliveText } from '~/utils/deviceScope'

const props = defineProps<{ ds: DeviceScope; row: any }>()
const text = computed(() => props.row.scope_text)
const ra = computed(() => retiredAliveText(props.row))
const bad = computed(() => markIneffective(props.row))   // 人工確認目前不生效（後端 A5）：範圍照系統判定，旁邊小標提醒
</script>

<template>
  <span class="sc">
    <button v-if="text" type="button" class="tg" :data-test="`scope-${row.ip}`" :title="row.basis?.reason_text || '看判定依據'" @click="ds.openBasis(row)">{{ text }}</button>
    <span v-else class="muted">—</span>
    <span v-if="ra" class="tg2" data-test="ra-tag">{{ ra }}</span>
    <button v-if="bad" type="button" class="tg2" :data-test="`ineff-${row.ip}`" title="這筆人工確認目前不生效，點開看原因" @click="ds.openBasis(row)">確認不生效</button>
  </span>
</template>

<style scoped>
.sc { white-space: nowrap; }
.muted { color: var(--muted); }
.tg2 { margin-left: 6px; font: inherit; font-size: 11px; padding: 0 7px; border-radius: 999px; border: 1px solid var(--warn); background: var(--warn-soft); color: var(--warn-text); cursor: pointer; white-space: nowrap; }
.tg { background: none; border: 0; padding: 0; font: inherit; color: var(--link); cursor: pointer; text-align: left; white-space: nowrap; }
</style>
