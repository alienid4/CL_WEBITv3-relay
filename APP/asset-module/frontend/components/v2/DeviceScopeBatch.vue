<script setup lang="ts">
// 6.2 設備收集四個頁籤共用：批次人工確認（勾選後才出現，跟「收集選取」同一排，按鈕寫明台數；僅管理員）。
// 單台的人工確認在「範圍」欄點開的依據面板裡（看完依據當場確認）。送出與確認框在 composables/useDeviceScope／DeviceScopeHost。
// 「確認沒在用」只送能標的（後端 basis.can_mark_not_in_use）；不能標的台數寫在旁邊，點開看每台原因（後端給的白話）。
import { canMarkOut, cannotReason } from '~/utils/deviceScope'
import type { DeviceScope } from '~/composables/useDeviceScope'
const props = defineProps<{ ds: DeviceScope; rows?: any[]; picked?: Record<string, boolean> }>()
const sel = computed(() => (props.rows ?? []).filter((r: any) => props.picked?.[r.ip] && r.scope_key))
const okOut = computed(() => sel.value.filter((r: any) => canMarkOut(r)))
const blocked = computed(() => sel.value.filter((r: any) => !canMarkOut(r)))
const marked = computed(() => sel.value.filter((r: any) => r.basis?.mark))
const showWhy = ref(false)
watch(() => blocked.value.length, (n) => { if (!n) showWhy.value = false })
</script>

<template>
  <span v-if="ds.layered && ds.isAdmin && sel.length" class="mk" data-test="mk-batch">
    <button type="button" class="btn2" data-test="mk-in" @click="ds.askMark('in_use', sel)">確定在用（{{ sel.length }}）</button>
    <span class="outblk">
      <button type="button" class="btn2" :class="{ off: !okOut.length }" :disabled="!okOut.length" data-test="mk-out" @click="ds.askMark('not_in_use', okOut)"><template v-if="!okOut.length">⊘ </template>確認沒在用（{{ okOut.length }}）</button>
      <button v-if="blocked.length" type="button" class="lb" data-test="mk-blocked" @click="showWhy = !showWhy">另有 {{ blocked.length }} 台不能標</button>
    </span>
    <button v-if="marked.length" type="button" class="btn2" data-test="mk-clear" @click="ds.askMark('clear', marked)">取消確認（{{ marked.length }}）</button>
    <ul v-if="showWhy && blocked.length" class="why" data-test="mk-blocked-list">
      <li v-for="r in blocked" :key="r.ip" data-test="mk-blocked-item"><b>{{ ds.nameOf(r) }}</b>：{{ cannotReason(r) }}</li>
    </ul>
  </span>
</template>

<style scoped>
.mk { display: inline-flex; gap: 8px; align-items: center; flex-wrap: wrap; }
.btn2 { font-family: inherit; font-size: 13px; padding: 4px 12px; border-radius: 8px; border: 1px solid var(--border-strong); background: var(--card); cursor: pointer; }
.btn2.off, .btn2.off:disabled { border: 1.5px dashed var(--border-strong); background: repeating-linear-gradient(135deg, var(--sub) 0 5px, var(--border-strong) 5px 6px); color: var(--ink-aux); cursor: not-allowed; opacity: 1; }
.outblk { display: inline-flex; flex-direction: column; align-items: flex-start; gap: 3px; }
.lb { background: none; border: 0; color: var(--link); cursor: pointer; font-family: inherit; font-size: 12px; padding: 0; }
.why { flex-basis: 100%; margin: 2px 0 0; padding-left: 18px; font-size: 12px; color: var(--ink-aux); }
</style>
