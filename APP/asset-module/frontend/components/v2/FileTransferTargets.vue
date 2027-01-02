<script setup lang="ts">
// ②傳檔／④指令共用：這次會送到哪幾台（預設收合）。吃的是送出時用的同一份 pickedHosts，不另外算。
import type { FtHost } from '~/types/fileTransfer'
defineProps<{ hosts: FtHost[] }>()
const sys = (h: FtHost) => (h.os_ver && h.os_ver !== '無法確認' ? h.os_ver : h.os_label)
</script>

<template>
  <details class="tg" data-test="ft-targets">
    <summary>目標清單（{{ hosts.length }} 台）</summary>
    <div class="list">
      <div v-for="h in hosts" :key="h.ip" class="ln" data-test="ft-target">
        <span>{{ h.hostname || '—' }}</span><span class="mono">{{ h.ip }}</span><span>{{ sys(h) }}</span>
      </div>
    </div>
  </details>
</template>

<style scoped>
.tg { font-size: 13px; margin-bottom: 8px; }
.tg summary { cursor: pointer; color: var(--brand-dark); }
.list { max-height: 220px; overflow: auto; border: 1px solid var(--border); border-radius: 8px; margin-top: 4px; }
.ln { display: grid; grid-template-columns: 1fr 1fr 1fr; gap: 8px; padding: 3px 10px; border-bottom: 1px solid var(--line); }
.mono { font-family: var(--disp); }
</style>
