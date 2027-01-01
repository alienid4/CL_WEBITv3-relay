<script setup lang="ts">
// ⚙ 系統設定 › 資料 › HA 對（2.108.0，U41 G8）：登記業務系統底下哪兩台 AIX 互為 HA／DR。
// 只給 4.1 SAN 影響的業務系統層用（主機中斷、HA 對方沒事＝HA 接手）。新增／修改／刪除＝管理員，後端同交易寫稽核；刪除是軟刪除，稽核留全文。
const { apiFetch } = useApi()
const { guardedFetch } = useGuardedFetch()
const { showToast } = useToast()
const d = ref<any>(null)
const err = ref('')
const view = ref<'list' | 'audit'>('list')
const audit = ref<any[]>([])
const q = ref('')
async function load() {
  try { d.value = await apiFetch<any>('/api/v2/ha-pairs'); err.value = '' } catch (e: any) { err.value = `HA 對載入失敗：${e?.data?.detail ?? e?.message ?? '未知錯誤'}` }
}
async function loadAudit() {
  try { audit.value = (await apiFetch<any>('/api/v2/ha-pairs/audit')).items ?? [] } catch (e: any) { err.value = `異動紀錄載入失敗：${e?.data?.detail ?? e?.message ?? '未知錯誤'}` }
}
onMounted(load)
watch(view, (v) => { if (v === 'audit') loadAudit() })

const systems = computed(() => [...new Set((d.value?.hosts ?? []).flatMap((h: any) => h.api_ids))].sort())
const blank = () => ({ id: 0, api_id: '', key_a: '', key_b: '', role_a: '正式', role_b: 'HA', note: '' })
const form = reactive<any>(blank())
const editing = ref(false)
const busy = ref(false)
const hostsOf = computed(() => (d.value?.hosts ?? []).filter((h: any) => h.api_ids.includes(form.api_id)))
watch(() => form.api_id, () => { if (!hostsOf.value.some((h: any) => h.key === form.key_a)) form.key_a = ''; if (!hostsOf.value.some((h: any) => h.key === form.key_b)) form.key_b = '' })
function startAdd() { Object.assign(form, blank()); editing.value = true }
function startEdit(r: any) { Object.assign(form, { id: r.id, api_id: r.api_id, key_a: r.cur_a || r.key_a, key_b: r.cur_b || r.key_b, role_a: r.role_a, role_b: r.role_b, note: r.note || '' }); editing.value = true }
async function save() {
  busy.value = true
  const body = { api_id: form.api_id, key_a: form.key_a, key_b: form.key_b, role_a: form.role_a, role_b: form.role_b, note: form.note || null }
  try {
    await guardedFetch(form.id ? `/api/v2/ha-pairs/${form.id}` : '/api/v2/ha-pairs', { method: form.id ? 'PUT' : 'POST', body })
    showToast(form.id ? '已修改' : '已新增', 'success')
    editing.value = false
    await load()
  } catch (e: any) { showToast(`沒有存成：${e?.data?.detail ?? e?.message ?? '未知錯誤'}`, 'error') } finally { busy.value = false }
}
async function remove(r: any) {
  if (!window.confirm(`刪除 HA 對「${r.name_a} ↔ ${r.name_b}」（${r.api_id}）？\n刪除後 4.1 模擬時這兩台不再互相接手；異動紀錄留全文，可照紀錄重新新增。`)) return
  try {
    await guardedFetch(`/api/v2/ha-pairs/${r.id}`, { method: 'DELETE' })
    showToast('已刪除', 'success')
    await load()
  } catch (e: any) { showToast(`沒有刪成：${e?.data?.detail ?? e?.message ?? '未知錯誤'}`, 'error') }
}

const rows = computed(() => (d.value?.items ?? []).map((p: any, i: number) => ({ ...p, __no: i + 1,
  a: `${p.name_a}（${p.role_a}）`, b: `${p.name_b}（${p.role_b}）`,
  shared_t: p.shared == null ? '判不出' : p.shared.length ? `共用 ${p.shared.join('、')}` : '—',
  prob: [...(p.problems ?? []), ...(p.drift_a || p.drift_b ? ['主機改名或換 IP，已用序號認回'] : [])].join('；') || '—', when: String(p.updated_at || '').slice(0, 16) }))
  .filter((r: any) => !q.value || `${r.api_id} ${r.a} ${r.b} ${r.note ?? ''}`.toLowerCase().includes(q.value.toLowerCase())))
const sysUrl = (r: any) => `/v2/system/${encodeURIComponent(r.api_id)}`
const cols = [{ k: 'api_id', label: '業務系統', mono: true, link: sysUrl }, { k: 'a', label: '主機 A' }, { k: 'b', label: '主機 B' }, { k: 'kind', label: '類型' },
  { k: 'shared_t', label: '共用' }, { k: 'prob', label: '問題', tone: (r: any) => ((r.problems ?? []).length ? 'bad' : '') },
  { k: 'note', label: '備註' }, { k: 'updated_by', label: '更新人' }, { k: 'when', label: '更新時間', mono: true }, { k: 'act', label: '' }]
const auditRows = computed(() => audit.value.map((a: any, i: number) => ({ ...a, __no: i + 1, before: a.before_json || '—', after: a.after_json || '—' })))
const auditCols = [{ k: 'at', label: '時間', mono: true }, { k: 'actor', label: '誰' }, { k: 'action', label: '動作' }, { k: 'pair_id', label: '對 #', mono: true },
  { k: 'before', label: '改前' }, { k: 'after', label: '改後' }, { k: 'ip', label: '來源 IP', mono: true }]
const nProb = computed(() => (d.value?.items ?? []).filter((p: any) => (p.problems ?? []).length).length)
</script>

<template>
  <div data-testid="ha-pairs">
    <p v-if="err" class="err">{{ err }}</p>
    <div class="bar">
      <button type="button" class="pg" :class="{ on: view === 'list' }" @click="view = 'list'">HA 對 {{ d?.items?.length ?? '' }}</button>
      <button v-if="d?.can_edit" type="button" class="pg" :class="{ on: view === 'audit' }" @click="view = 'audit'">異動紀錄</button>
      <InfoNote>4.1 模擬 SAN 設備壞掉時，業務系統層用它判斷：主機中斷、HA 對方路徑收齊、有 SAN 碟、模擬後「不受影響／降級」＝「HA 接手」（主機仍中斷，要處理）（對方降級寫「對方已無備援」）；對方也倒或沒資料＝維持中斷。
        DR 對要人工切換，照舊算中斷、只加註。主機本身的判定與 1.3 單點不受影響。兩台都要是同一個業務系統底下的現役 AIX。
        「共用」＝兩台的 SAN 碟走同一台儲存或同一個 Fabric，那個壞了兩台一起倒、HA 擋不住（PowerHA 共用磁碟的叢集一定會共用儲存）。主機改名或換 IP 時用序號認回；認不回或序號不符列「問題」，模擬時不採用。登入停用時寫入要輸入管理密碼。</InfoNote>
    </div>
    <template v-if="view === 'list'">
      <p v-if="nProb" class="err" data-testid="ha-prob">{{ nProb }} 組 HA 對的主機已不在該系統、已退役或序號不符，模擬時不採用</p>
      <div class="bar">
        <input v-model="q" type="search" placeholder="搜尋系統、主機、備註" class="inp" aria-label="搜尋 HA 對">
        <button v-if="d?.can_edit && !editing" type="button" class="btn" data-testid="ha-add" @click="startAdd">新增</button>
        <span v-if="d?.shared_err" class="err">{{ d.shared_err }}</span>
      </div>
      <form v-if="editing" class="card" data-testid="ha-form" @submit.prevent="save">
        <div class="ct">{{ form.id ? `修改 #${form.id}` : '新增 HA 對' }}</div>
        <div class="bar">
          <label>業務系統<select v-model="form.api_id" required><option value="" disabled>選系統</option><option v-for="s in systems" :key="s" :value="s">{{ s }}</option></select></label>
          <label>主機 A<select v-model="form.key_a" required :disabled="!form.api_id"><option value="" disabled>選主機</option><option v-for="h in hostsOf" :key="h.key" :value="h.key">{{ h.hostname }}（{{ h.ip }}）</option></select></label>
          <label>角色<select v-model="form.role_a"><option v-for="r in d.roles" :key="r" :value="r">{{ r }}</option></select></label>
          <label>主機 B<select v-model="form.key_b" required :disabled="!form.api_id"><option value="" disabled>選主機</option><option v-for="h in hostsOf" :key="h.key" :value="h.key">{{ h.hostname }}（{{ h.ip }}）</option></select></label>
          <label>角色<select v-model="form.role_b"><option v-for="r in d.roles" :key="r" :value="r">{{ r }}</option></select></label>
          <label>備註<input v-model="form.note" maxlength="300" class="inp"></label>
          <button type="submit" class="btn" :disabled="busy">{{ busy ? '儲存中…' : '儲存' }}</button>
          <button type="button" class="btn2" :disabled="busy" @click="editing = false">取消</button>
        </div>
        <p v-if="form.api_id && hostsOf.length < 2" class="err">這個系統底下現役 AIX 不到 2 台</p>
      </form>
      <V2Table :rows="rows" :cols="cols" prefix="HP" row-key="id" unit="組" export-name="HA 對" empty="還沒有登記 HA 對">
        <template #cell-act="{ row }">
          <template v-if="d?.can_edit"><button type="button" class="btn2" @click="startEdit(row)">改</button> <button type="button" class="btn2" @click="remove(row)">刪除</button></template>
        </template>
      </V2Table>
    </template>
    <V2Table v-else :rows="auditRows" :cols="auditCols" prefix="HL" row-key="id" unit="筆" export-name="HA 對異動紀錄" empty="沒有異動紀錄" />
  </div>
</template>

<style scoped>
.card { border: 1px solid var(--border); border-radius: var(--radius); background: var(--card); padding: 10px 14px; margin: 8px 0 12px; }
.ct { font-size: 13px; font-weight: 700; color: var(--ink-soft); margin-bottom: 6px; }
.bar { display: flex; gap: 10px; align-items: center; flex-wrap: wrap; font-size: 13px; margin-bottom: 8px; }
.bar label { display: flex; gap: 4px; align-items: center; }
.inp, select { font: inherit; padding: 3px 6px; border: 1px solid var(--border-strong); border-radius: 6px; background: var(--card); color: var(--ink); }
.pg { border: 1px solid var(--border); background: var(--card); color: var(--ink-soft); border-radius: 8px; padding: 4px 12px; font: inherit; cursor: pointer; }
.pg.on { border-color: var(--brand); color: var(--brand); background: var(--mint); }
.btn { border: 1px solid var(--brand); background: var(--brand); color: var(--card); border-radius: 8px; padding: 4px 12px; font-size: 13px; font-family: inherit; cursor: pointer; }
.btn2 { border: 1px solid var(--border-strong); background: var(--card); color: var(--ink); border-radius: 8px; padding: 2px 10px; font-size: 13px; font-family: inherit; cursor: pointer; }
.err { color: var(--bad); font-size: 13px; }
</style>
