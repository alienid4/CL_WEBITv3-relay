<script setup lang="ts">
// N19：業務系統格。一台掛好幾個系統時每個都能點（裁判 12-11：只連第一個會誤導）；對照表沒有的系統不給連結。
defineProps<{ systems?: { api_id: string; name: string; found: boolean }[]; text?: string }>()
</script>

<template>
  <span v-if="systems?.length" class="biz"><template v-for="(s, i) in systems" :key="s.api_id"><span v-if="i">、</span><NuxtLink v-if="s.found" :to="`/v2/system/${encodeURIComponent(s.api_id)}`">{{ s.name }}</NuxtLink><span v-else>{{ s.name }}（對照表沒有）</span></template></span>
  <span v-else>{{ text || '—' }}</span>
</template>
