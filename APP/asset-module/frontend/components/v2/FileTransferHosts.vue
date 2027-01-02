<script setup lang="ts">
// ① 主機：勾選要傳檔／下指令的主機（只列已納管、現役、平台明確的；VMware 設備不會出現）。
// 勾選結果在父元件，切到別的頁籤也還在；一次只對一個箱子（Windows 或 Linux 含 AIX）動作。
import type { FtHost } from '~/types/fileTransfer'
import { levelOrder } from '~/utils/adoptCollect'
const props = defineProps<{ hosts: FtHost[]; box: 'windows' | 'linux'; excluded: Record<string, number>; picked: Record<string, boolean> }>()
const emit = defineEmits<{ 'update:picked': [v: Record<string, boolean>] }>()
const os = ref('')
const env = ref('')
const room = ref('')
const kw = ref('')
const ver = ref('')
const lvl = ref('')
const osOptions = computed(() => [...new Set(props.hosts.map(h => h.os_label))].sort())
const envOptions = computed(() => [...new Set(props.hosts.map(h => h.env))].sort())
watch(os, () => { if (ver.value && !verOptions.value.includes(ver.value)) ver.value = '' })
const verOptions = computed(() => [...new Set(props.hosts.filter(h => !os.value || h.os_label === os.value).map(h => h.os_ver))].sort())
const lvlOptions = computed(() => levelOrder(props.hosts.map(h => h.biz_level)))
const roomOptions = computed(() => [...new Set(props.hosts.map(h => h.room))].sort())
const matched = computed(() => props.hosts.filter(h =>
  (!os.value || h.os_label === os.value) && (!ver.value || h.os_ver === ver.value) && (!lvl.value || h.biz_level === lvl.value) && (!env.value || h.env === env.value) && (!room.value || h.room === room.value)
  && (!kw.value.trim() || h.ip.startsWith(kw.value.trim()) || h.hostname.toLowerCase().includes(kw.value.trim().toLowerCase()) || h.biz.toLowerCase().includes(kw.value.trim().toLowerCase()))))
// 這張是「名單式」清單（先挑進名單、到 ②④ 才動手）：換篩選不取消勾選、可累加；名單裡有什麼在這裡明講。
// 只看已勾＝清單改列這個箱子所有已勾的（不管篩選條件），也就是 ②④ 實際會送的那幾台
const onlyPicked = ref(false)
const picks = computed(() => props.hosts.filter(h => props.picked[h.ip]))
const shown = computed(() => (onlyPicked.value ? picks.value : matched.value))
const outside = computed(() => { const m = new Set(matched.value.map(h => h.ip)); return picks.value.filter(h => !m.has(h.ip)).length })
// 表格只管得到這個箱子的勾選；另一個箱子的原樣保留（傳檔／指令一次只送一個箱子）
const model = computed({
  get: () => Object.fromEntries(props.hosts.filter(h => props.picked[h.ip]).map(h => [h.ip, true])),
  set: (v) => {
    const here = new Set(props.hosts.map(h => h.ip))
    emit('update:picked', { ...Object.fromEntries(Object.entries(props.picked).filter(([ip]) => !here.has(ip))), ...v })
  },
})
function pickAll(v: boolean, list = matched.value) {
  const n = { ...props.picked }
  for (const h of list) n[h.ip] = v
  emit('update:picked', n)
}
const cols = [
  { k: 'hostname', label: '主機名' }, { k: 'ip', label: 'IP', mono: true }, { k: 'os_label', label: '系統' }, { k: 'os_ver', label: 'OS 版本' }, { k: 'biz', label: '業務系統' }, { k: 'biz_level', label: '等級' },
  { k: 'env', label: '環境' }, { k: 'room', label: '機房' },
]
</script>

<template>
  <div class="card">
    <div class="row">
      <b>勾選主機</b>
      <InfoNote>VMware 設備（ESXi、vCenter）不會出現在這裡，也不能被選。表格可排序（點欄位標題）。傳檔與指令都對這裡勾選的主機執行；一次只能對一個箱子動作。已排除：VMware {{ excluded.vmware ?? 0 }} 台、平台不明 {{ excluded.platform_unknown ?? 0 }} 台、Windows 未勾選納管 {{ excluded.not_opted_in ?? 0 }} 台。</InfoNote>
    </div>
    <div class="filters">
      <select v-model="os"><option value="">系統：全部</option><option v-for="o in osOptions" :key="o" :value="o">{{ o }}</option></select>
      <select v-model="ver"><option value="">OS 版本：全部</option><option v-for="o in verOptions" :key="o" :value="o">{{ o }}</option></select>
      <select v-model="lvl"><option value="">等級：全部</option><option v-for="o in lvlOptions" :key="o" :value="o">{{ o }}</option></select>
      <select v-model="env"><option value="">環境：全部</option><option v-for="o in envOptions" :key="o" :value="o">{{ o }}</option></select>
      <select v-model="room"><option value="">機房：全部</option><option v-for="o in roomOptions" :key="o" :value="o">{{ o }}</option></select>
      <input v-model="kw" type="text" placeholder="IP 開頭／主機名／業務系統" aria-label="搜尋主機">
      <button type="button" class="btn ghost" @click="pickAll(true)">勾選目前篩選的 {{ matched.length }} 台</button>
      <button type="button" class="btn ghost" @click="pickAll(false)">取消這些</button>
      <button type="button" class="btn ghost" data-test="pick-clear" :disabled="!picks.length" @click="pickAll(false, hosts)">全部取消</button>
      <label class="only"><input v-model="onlyPicked" type="checkbox" data-test="pick-only"> 只看已勾</label>
      <span class="muted">已勾選 {{ picks.length }} 台（共 {{ hosts.length }} 台，符合篩選 {{ matched.length }} 台）</span>
      <span v-if="outside" class="warn" data-test="pick-outside">已勾 {{ picks.length }} 台，其中 {{ outside }} 台不在目前篩選內</span>
    </div>
    <V2Table v-model:selected="model" :rows="shown" :cols="cols" row-key="ip" selectable :search="false" prefix="H" :empty="onlyPicked ? '沒有已勾的主機' : '這個箱子沒有可選的主機'" unit="台" />
  </div>
</template>

<style scoped>
.card { background: var(--card); border: 1px solid var(--border); border-radius: var(--radius); box-shadow: var(--shadow); padding: 14px 16px; }
.row { display: flex; gap: 10px; align-items: center; flex-wrap: wrap; margin-bottom: 8px; }
.filters { display: flex; gap: 8px; flex-wrap: wrap; align-items: center; margin-bottom: 8px; }
.muted { color: var(--muted); font-size: 13px; }
select, input[type=text] { font: inherit; font-size: 13px; padding: 4px 8px; border: 1px solid var(--border-strong); border-radius: 6px; background: var(--card); color: var(--ink); }
.btn { border: 1px solid var(--brand); background: var(--brand); color: var(--type-on); border-radius: 8px; padding: 5px 12px; font: inherit; font-size: 13px; cursor: pointer; }
.btn.ghost { background: var(--card); color: var(--brand-dark); }
.btn:disabled { opacity: .45; cursor: default; }
.only { font-size: 13px; }
.warn { color: var(--warn-text); font-size: 13px; }
</style>
