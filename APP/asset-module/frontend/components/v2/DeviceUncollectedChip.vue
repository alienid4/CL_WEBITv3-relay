<script setup lang="ts">
// 6.2 四個設備頁籤共用（X13）：「只看未收集」的開關。狀態在網址 un=1（可分享），點一下套用／清掉，其他網址參數照留。
const route = useRoute()
const on = computed(() => route.query.un === '1')
const to = computed(() => ({ path: (route as any).path || '/v2/collect', query: Object.fromEntries(Object.entries({ ...route.query, un: on.value ? undefined : '1' }).filter(([, v]) => v)) }))
</script>

<template>
  <NuxtLink :to="to" class="chip" :class="{ on }" data-test="uncollected-only">只看未收集<template v-if="on"> ✕</template></NuxtLink>
</template>

<style scoped>
.chip { border: 1px solid var(--border); border-radius: 999px; padding: 3px 12px; color: var(--ink-soft); text-decoration: none; font-size: 12px; }
.chip.on { border-color: var(--brand); background: var(--mint); color: var(--brand-dark); font-weight: 600; }
</style>
