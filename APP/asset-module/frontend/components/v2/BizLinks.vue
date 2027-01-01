<script setup lang="ts">
import { onBeforeUnmount, ref } from 'vue'
// N19：業務系統格。一台掛好幾個系統時每個都能點（裁判 12-11：只連第一個會誤導）；對照表沒有的系統不給連結。
// W-U138（一列一行）：格子裡只放第一個系統＋「+N」；滑鼠移上去（title）看全部名稱、點「+N」展開完整清單（每個系統各自可點，浮在表格外面不被截掉）。
const props = defineProps<{ systems?: { api_id: string; name: string; found: boolean }[]; text?: string }>()
const open = ref(false)
const pos = ref<{ top: number; left: number }>({ top: 0, left: 0 })
const allNames = () => (props.systems ?? []).map(s => s.name).join('、')
let attachTimer: ReturnType<typeof setTimeout> | null = null
function detach() {
  if (attachTimer !== null) { clearTimeout(attachTimer); attachTimer = null }
  document.removeEventListener('click', close)
}
function close() { open.value = false; detach() }
function toggle(e: MouseEvent) {
  if (open.value) { close(); return }
  const r = (e.currentTarget as HTMLElement).getBoundingClientRect()
  pos.value = { top: Math.round(r.bottom + 4), left: Math.round(Math.max(8, r.left)) }
  open.value = true
  attachTimer = setTimeout(() => { attachTimer = null; document.addEventListener('click', close) }, 0)   // 等這一下點擊結束再掛，不然馬上被自己關掉
}
onBeforeUnmount(detach)
</script>

<template>
  <span v-if="systems?.length" class="biz" :title="allNames()">
    <template v-if="systems.length === 1"><template v-for="(s, i) in systems" :key="s.api_id"><span v-if="i">、</span><NuxtLink v-if="s.found" :to="`/v2/system/${encodeURIComponent(s.api_id)}`">{{ s.name }}</NuxtLink><span v-else>{{ s.name }}（對照表沒有）</span></template></template>
    <template v-else>
      <NuxtLink v-if="systems[0].found" :to="`/v2/system/${encodeURIComponent(systems[0].api_id)}`">{{ systems[0].name }}</NuxtLink><span v-else>{{ systems[0].name }}（對照表沒有）</span>
      <button type="button" class="plus" data-test="biz-plus" :aria-expanded="open" :title="allNames()" @click.stop="toggle">+{{ systems.length - 1 }}</button>
      <span v-if="open" class="pop" data-test="biz-pop" role="dialog" aria-label="全部業務系統" :style="{ top: pos.top + 'px', left: pos.left + 'px' }" @click.stop>
        <template v-for="(s, i) in systems" :key="s.api_id"><span v-if="i">、</span><NuxtLink v-if="s.found" :to="`/v2/system/${encodeURIComponent(s.api_id)}`">{{ s.name }}</NuxtLink><span v-else>{{ s.name }}（對照表沒有）</span></template>
      </span>
    </template>
  </span>
  <span v-else>{{ text || '—' }}</span>
</template>

<style scoped>
.plus { font-family: inherit; font-size: 11px; padding: 0 6px; margin-left: 4px; border-radius: 10px; border: 1px solid var(--border-strong); background: var(--sub); color: var(--link); cursor: pointer; }
.pop { position: fixed; z-index: 50; max-width: 360px; padding: 8px 10px; border: 1px solid var(--border-strong); border-radius: var(--radius); background: var(--card); box-shadow: var(--shadow); font-size: 13px; white-space: normal; line-height: 1.6; }
</style>
