<script setup lang="ts">
// U93（2.116.0）：OpenShift 節點全站同一個標籤、同一個顏色（--chart-4），一眼分得出「這台不是一般 Linux、不走納管」。
// cluster 有值就接在後面；to 有值整個標籤可點（到 3-7 該座叢集逐台明細）。
const props = defineProps<{ cluster?: string | null; to?: string | null }>()
const text = computed(() => (props.cluster ? `OCP 節點｜${props.cluster}` : 'OCP 節點'))
</script>

<template>
  <NuxtLink v-if="to" class="ocp-tag" :to="to" data-test="ocp-tag" title="OpenShift 節點：不走 Linux 納管，資料經叢集 API 讀">{{ text }}</NuxtLink>
  <span v-else class="ocp-tag" data-test="ocp-tag" title="OpenShift 節點：不走 Linux 納管，資料經叢集 API 讀">{{ text }}</span>
</template>

<style scoped>
.ocp-tag { display: inline-flex; align-items: center; padding: 1px 8px; border-radius: 10px; border: 1px solid var(--chart-4); color: var(--chart-4); background: var(--card); font-size: 12px; font-weight: 600; white-space: nowrap; text-decoration: none; }
a.ocp-tag:hover { background: var(--sub); }
</style>
