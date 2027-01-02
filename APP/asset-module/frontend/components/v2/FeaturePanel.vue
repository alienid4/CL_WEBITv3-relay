<script setup lang="ts">
// U103「全部功能」面板：從頂端搜尋框旁的按鈕（或搜尋下拉最下面的「看全部 N 項功能」）展開。
// 一張可搜尋、可排序、可匯出的表（共用 V2Table）：編號｜名稱｜種類｜一句用途｜所屬組｜看說明（連到手冊該章）。
// 列只有這個人現在點得進去的（管理員限定、頁面開關藏起來的、功能模組停用的都不給一般同仁看到，也不會出現在匯出）；
// 管理員多看到被藏／停用的，加「狀態」欄標出來。比對用的關鍵字與同義詞不顯示。
import { buildFeatureIndex, panelRows } from '~/utils/featureSearch'
import { useFeatureCtx } from '~/composables/useFeatureCtx'
const props = defineProps<{ open: boolean; initialQ?: string }>()
const emit = defineEmits<{ close: [] }>()
const { ctx, ensureFlags } = useFeatureCtx()
const { isAdmin } = useAuth()
const route = useRoute()
const entries = buildFeatureIndex()
const q = ref(props.initialQ ?? '')
const inputEl = ref<HTMLInputElement | null>(null)
watch(() => props.open, (o) => {
  if (!o) return
  q.value = props.initialQ ?? ''
  ensureFlags()
  nextTick(() => inputEl.value?.focus())
})
watch(() => route.fullPath, () => { if (props.open) emit('close') })
const rows = computed(() => panelRows(entries, ctx.value, q.value))
const cols = computed(() => [
  { k: 'noKey', label: '編號', mono: true, text: (r: any) => r.no },
  { k: 'name', label: '名稱', link: (r: any) => r.to },
  { k: 'kind_t', label: '種類' },
  { k: 'desc', label: '一句用途', min: 240 },
  { k: 'group', label: '所屬組' },
  { k: 'manual_t', label: '看說明', link: (r: any) => (r.manual ? `/v2/manual?s=${r.manual}` : null) },
  ...(isAdmin.value ? [{ k: 'state_t', label: '狀態' }] : []),
])
function onClick(e: MouseEvent) { if ((e.target as HTMLElement | null)?.closest?.('a')) emit('close') }
</script>

<template>
  <Teleport to="body">
    <div v-if="open" class="ov" data-testid="feature-panel" @click.self="emit('close')" @keydown.esc="emit('close')">
      <div class="box" role="dialog" aria-label="全部功能" @click="onClick">
        <div class="hd">
          <b>全部功能</b>
          <input ref="inputEl" v-model="q" class="in" type="search" autocomplete="off" aria-label="搜尋功能" placeholder="輸入功能名稱或常用說法（例：密碼、到期、匯入）">
          <span class="cnt">{{ rows.length }} 項</span>
          <button type="button" class="x" aria-label="關閉" @click="emit('close')">✕</button>
        </div>
        <V2Table :rows="rows" :cols="cols" prefix="F" row-key="key" unit="項" :search="false" :max="100" export-name="全部功能" empty="沒有符合的功能" />
      </div>
    </div>
  </Teleport>
</template>

<style scoped>
.ov { position: fixed; inset: 0; background: rgba(0, 0, 0, .35); z-index: 200; display: flex; align-items: flex-start; justify-content: center; padding: 6vh 16px; }
.box { background: var(--card); border: 1px solid var(--border); border-radius: var(--radius); box-shadow: var(--shadow); width: min(1080px, 100%); max-height: 86vh; overflow: auto; padding: 14px 16px; display: flex; flex-direction: column; gap: 10px; }
.hd { display: flex; align-items: center; gap: 10px; }
.in { flex: 1; min-width: 0; font-family: inherit; font-size: 14px; padding: 7px 12px; border: 1px solid var(--border-strong); border-radius: 8px; background: var(--card); color: var(--ink); }
.cnt { color: var(--muted); font-size: 13px; white-space: nowrap; }
.x { border: 0; background: none; font-size: 16px; cursor: pointer; color: var(--ink-aux); padding: 4px 8px; }
</style>
