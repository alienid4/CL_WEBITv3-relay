<script setup lang="ts">
// 系統履歷（2.x 第四批，不在選單；從 3.1 業務系統、主機履歷、搜尋進來）：概要｜主機分布｜上下游｜影響範圍｜營運持續・聯絡（U76）。
// 資料：/api/blast/system-map（舊 4-1 系統主機部署圖同一支，SystemMap 元件的資料來源）、/api/blast/impact（影響範圍，
// 4-2 同一支）、ContactCard（聯絡資訊三層）。主機台數＝3.1 清單同一套（system_map 的 summary.hosts）。
const { canSee } = useNavVisibility()   // 2.118.0（W-U100）：連到被選單管理藏起來的頁就不顯示
definePageMeta({ layout: 'v2' })
const route = useRoute()
const router = useRouter()
const { apiFetch } = useApi()
const errMsg = (e: any) => { const d = e?.data?.detail; return typeof d === 'string' ? d : d?.message ?? e?.message ?? '未知錯誤' }
const id = computed(() => String(route.params.id || ''))
const sm = ref<any>(null)
const err = ref('')
try { sm.value = await apiFetch('/api/blast/system-map', { query: { api_id: id.value } }) } catch (e: any) { err.value = `系統資料載入失敗：${errMsg(e)}` }
// 三層分離 L29（2.084.9）：系統分級在系統履歷改（原本在 10.2 分布統計的表格裡）；限管理員，同一支 PUT /api/systems/class
const { isAdmin } = useAuth()
const { showToast } = useToast()
const clsEdit = ref(false)
const clsVal = ref('')
const clsBusy = ref(false)
async function saveCls() {
  clsBusy.value = true
  try {
    await apiFetch('/api/systems/class', { method: 'PUT', body: { api_id: id.value, sys_class: clsVal.value } })
    showToast(clsVal.value ? `分級已改成「${clsVal.value}」` : '已回到分級表判定', 'success')
    clsEdit.value = false
    sm.value = await apiFetch('/api/blast/system-map', { query: { api_id: id.value } })
  } catch (e: any) { showToast(`分級更新失敗：${errMsg(e)}`, 'error') } finally { clsBusy.value = false }
}
const imp = ref<any>(null)
const impErr = ref('')
// 在「上下游」部署圖點某個節點（ESXi／Cluster／系統）→ 影響頁籤以該節點為中心（?node=<node_id>，舊版 /topology → /blast?q=<node_id> 的契約）；沒有 node＝本業務系統
const NODE_OK = /^[A-Za-z0-9_.:\-]{1,120}$/
const impNode = computed(() => (typeof route.query.node === 'string' && NODE_OK.test(route.query.node) ? route.query.node : ''))      // 格式不對的 ?node= 一律忽略，回本系統中心
const impNodeId = computed(() => impNode.value || `bizsys:${id.value}`)
async function loadImpact() {
  const want = impNodeId.value
  if (imp.value && imp.value.__node === want) return
  imp.value = null
  impErr.value = ''
  try { const r = await apiFetch<any>('/api/blast/impact', { query: { node_id: want } }); if (want === impNodeId.value) imp.value = { ...r, __node: want } } catch (e: any) { if (want === impNodeId.value) impErr.value = `影響範圍載入失敗：${errMsg(e)}` }
}
const impTitle = computed(() => (impNode.value ? (imp.value?.label || impNode.value) : sm.value?.name))
const TABS = computed(() => [{ k: 'summary', label: '概要' }, { k: 'hosts', label: `主機分布${sm.value ? ' ' + sm.value.summary.hosts : ''}` },
  { k: 'deps', label: `上下游${sm.value ? ' ' + (sm.value.depends_on.length + sm.value.depended_by.length) : ''}` }, { k: 'graph', label: '關係圖' }, { k: 'impact', label: '影響範圍' }, { k: 'contacts', label: '營運持續・聯絡' }])   // U76：營運持續併進聯絡頁籤（頁籤上限 6），key 不變舊連結照用
const tab = computed({ get: () => (TABS.value.some(t => t.k === route.query.tab) ? String(route.query.tab) : 'summary'), set: (v: string) => router.replace({ query: { tab: v } }) })
watch([tab, impNodeId], ([t]) => { if (t === 'impact') loadImpact() }, { immediate: true })

const room = computed(() => (typeof route.query.room === 'string' ? route.query.room : ''))
// 項次在機房篩選前編好（找碴 C19）
const hostRows = computed(() => (sm.value?.hosts ?? []).map((h: any, i: number) => ({ ...h, __no: i + 1 })).filter((h: any) => !room.value || h.room === room.value).map((h: any) => ({
  ...h, name: h.hostname || h.asset_serial, ip_text: (h.ips ?? []).join(', ') || h.ip || '', esxi_text: (h.esxi ?? []).join('、'), seen_text: h.seen ? '有偵測' : '僅登記' })))
const roomRows = computed(() => (sm.value?.rooms ?? []).map((r: any) => ({ room: r.room, n: r.host_count, prod: r.env?.['正式'] ?? 0, dr: r.env?.['備援'] ?? 0, test: r.env?.['測試'] ?? 0, other: r.env?.['其他'] ?? 0, seen: r.seen ?? '', reg: r.registered_only ?? '' })))
const outRows = computed(() => (sm.value?.outage ?? []).map((o: any) => ({ room: o.room, here_prod: o.here_prod, here_dr: o.here_dr, else_prod: o.else_prod, else_dr: o.else_dr, verdict: o.verdict })))
const depRows = (lst: any[]) => (lst ?? []).map((d: any) => ({ ...d, src: d.source === 'observed' ? '連線推論' : '人工登記', type: d.dep_type || '—', hub_text: d.hub ? '樞紐系統' : '' }))
// 2026-11-15 畫面重看：一行結論＋要你處理（只登記沒偵測、沒有連線資料、使用單位／保管人未填）
const todo = computed(() => {
  const m = sm.value
  if (!m) return []
  const t: { k: string, text: string, to: any }[] = []
  if (m.summary.registered_only) t.push({ k: 'reg', text: `${m.summary.registered_only} 台只有登記、沒偵測到`, to: { query: { tab: 'hosts' } } })
  const unobs = m.deps_unobserved_hosts?.length ?? 0
  if (unobs && m.deps_state !== 'has') t.push({ k: 'dep', text: `${unobs} 台沒有連線資料，上下游可能不完整`, to: { query: { tab: 'deps' } } })
  const miss = [!m.usage_unit ? '使用單位' : '', !m.custodian ? '保管人' : ''].filter(Boolean)
  if (miss.length) t.push({ k: 'cia', text: `${miss.join('、')}未填`, to: { query: { tab: 'contacts' } } })
  const bad = (ha.value?.items ?? []).filter((p: any) => (p.problems ?? []).length).length
  if (bad) t.push({ k: 'ha', text: `${bad} 組 HA 對的主機已不在這個系統、已退役或序號不符${ha.value?.can_edit ? '' : '（請管理員處理）'}`, to: ha.value?.can_edit ? '/v2/settings?st=hapair' : { query: { tab: 'summary' } } })
  return t
})
// G8 HA 對（2.108.0）：唯讀；改在 ⚙ 系統設定 › 資料 › HA 對
const ha = ref<any>(null)
const haErr = ref('')
watch(id, async (v) => {
  try { ha.value = await apiFetch<any>('/api/v2/ha-pairs', { query: { api_id: v } }); haErr.value = '' } catch (e: any) { haErr.value = `HA 對載入失敗：${errMsg(e)}` }
}, { immediate: true })
const haRows = computed(() => (ha.value?.items ?? []).map((p: any, i: number) => ({ ...p, __no: i + 1, pair: `${p.name_a}（${p.role_a}）↔ ${p.name_b}（${p.role_b}）`,
  shared_t: p.shared == null ? '判不出' : p.shared.length ? `共用 ${p.shared.join('、')}` : '—',
  prob: [...(p.problems ?? []), ...(p.drift_a || p.drift_b ? ['主機改名或換 IP，已用序號認回'] : [])].join('；') || '—',
  who: `${p.updated_by || '—'}・${String(p.updated_at || '').slice(0, 16)}` })))
const sysUrl = (r: any) => `/v2/system/${encodeURIComponent(r.api_id)}`
const hostUrl = (r: any) => `/v2/machine/${encodeURIComponent(r.key)}`
</script>

<template>
  <V2Page v-model="tab" :tabs="TABS" width="wide" :back="{ to: '/v2/systems', label: '業務系統' }">
    <template #title><h1 class="h1">{{ sm ? `${sm.name}` : id }} <span class="muted mono">{{ id }}</span></h1></template>
    <template #conclusion>
      <p v-if="err" class="err">{{ err }}</p>
      <span v-else-if="sm" data-testid="system-concl">主機 <b>{{ sm.summary.hosts }}</b> 台・{{ sm.sys_class || '未分級' }}・重要度{{ sm.severity }}<template v-if="todo.length">・{{ todo.length }} 件要處理</template></span>
    </template>
    <template #tab>
      <template v-if="!sm" />
      <template v-else-if="tab === 'summary'">
        <div class="todo" data-testid="system-todo"><b>要你處理<template v-if="todo.length">（{{ todo.length }} 件）</template></b>
          <div v-for="t in todo" :key="t.k" class="it"><span class="sp">{{ t.text }}</span><NuxtLink class="btn2" :to="t.to">查看</NuxtLink></div>
          <div v-if="!todo.length" class="it muted">沒有要你處理的事</div>
        </div>
        <dl class="kv">
          <dt>系統名稱</dt><dd>{{ sm.name }}</dd>
          <dt>代號</dt><dd class="mono">{{ sm.api_id }}</dd>
          <dt>系統分級</dt><dd data-testid="sys-class">
            <template v-if="clsEdit">
              <select v-model="clsVal" :disabled="clsBusy" aria-label="系統分級"><option value="第一類">第一類</option><option value="第二類">第二類</option><option value="第三類">第三類</option><option value="">回到分級表判定</option></select>
              <button type="button" class="btn2" :disabled="clsBusy" @click="saveCls">確認</button> <button type="button" class="btn2" :disabled="clsBusy" @click="clsEdit = false">取消</button>
            </template>
            <template v-else>{{ sm.sys_class || '未分級' }} <button v-if="isAdmin" type="button" class="btn2" data-test="sys-cls-edit" @click="clsVal = sm.sys_class || ''; clsEdit = true">改</button></template>
          </dd>
          <dt>重要度</dt><dd>{{ sm.severity }}</dd>
          <dt>使用單位</dt><dd>{{ sm.usage_unit || '未填' }}</dd>
          <dt>保管人</dt><dd>{{ sm.custodian || '未填' }}</dd>
          <dt>AP 部門／負責人</dt><dd>{{ sm.ap_department || '—' }}／{{ sm.ap_owner || '—' }}</dd>
          <dt>主機</dt><dd><NuxtLink :to="{ query: { tab: 'hosts' } }">{{ sm.summary.hosts }} 台</NuxtLink><div class="sub">ESXi 上 {{ sm.summary.on_esxi }} 台・登記 {{ sm.summary.records }} 筆</div></dd>
          <dt>上下游</dt><dd><NuxtLink :to="{ query: { tab: 'deps' } }">依賴 {{ sm.depends_on.length }} 個・被依賴 {{ sm.depended_by.length }} 個</NuxtLink></dd>
        </dl>
        <h3 class="h3">機房停機時的備援判定</h3>
        <V2Table :rows="outRows" prefix="O" empty="主機沒有機房資料"
                 :cols="[{ k: 'room', label: '停機機房' }, { k: 'here_prod', label: '該機房正式', mono: true }, { k: 'here_dr', label: '該機房備援', mono: true }, { k: 'else_prod', label: '其他機房正式', mono: true }, { k: 'else_dr', label: '其他機房備援', mono: true }, { k: 'verdict', label: '判定' }]" />
        <InfoNote>依登記的環境別與機房推算，實際切換以 AP 確認為準。</InfoNote>
        <div class="bar"><h3 class="h3">HA 對</h3><NuxtLink v-if="ha?.can_edit" to="/v2/settings?st=hapair">⚙ 設定</NuxtLink>
          <InfoNote>4.1 模擬 SAN 設備壞掉時，業務系統層用它判斷「HA 接手」：主機中斷、HA 對方沒事＝HA 接手；DR 對要人工切換，照舊算中斷。對方要路徑收齊、有 SAN 碟、模擬後沒事才算接手。「共用」＝兩台走同一台儲存或同一個 Fabric，那個壞了兩台一起倒、HA 擋不住。主機本身的判定與 1.3 單點不受影響。</InfoNote></div>
        <p v-if="haErr" class="err">{{ haErr }}</p>
        <V2Table v-else :rows="haRows" prefix="HA" export-name="HA 對" empty="沒有登記 HA 對" data-testid="sys-ha"
                 :cols="[{ k: 'pair', label: '主機（角色）' }, { k: 'kind', label: '類型' }, { k: 'shared_t', label: '共用' }, { k: 'prob', label: '問題', tone: (r: any) => ((r.problems ?? []).length ? 'bad' : '') }, { k: 'note', label: '備註' }, { k: 'who', label: '更新' }]" />
      </template>

      <template v-else-if="tab === 'hosts'">
        <h3 class="h3">依機房</h3>
        <V2Table :rows="roomRows" prefix="R" :cols="[{ k: 'room', label: '機房' }, { k: 'n', label: '主機', mono: true, link: (r: any) => `?tab=hosts&room=${encodeURIComponent(r.room)}` }, { k: 'prod', label: '正式', mono: true }, { k: 'dr', label: '備援', mono: true }, { k: 'test', label: '測試', mono: true }, { k: 'other', label: '其他', mono: true }]" />
        <div class="bar"><h3 class="h3">主機{{ room ? `（${room}）` : '' }} {{ hostRows.length }} 台</h3><NuxtLink v-if="room" :to="{ query: { tab: 'hosts' } }">看全部</NuxtLink>
          <NuxtLink :to="`/v2/datacenter`">機房平面圖</NuxtLink></div>
        <V2Table :rows="hostRows" prefix="H" :max="3000"
                 :cols="[{ k: 'name', label: '主機名稱', link: hostUrl }, { k: 'ip_text', label: 'IP', mono: true }, { k: 'os', label: '作業系統' }, { k: 'environment', label: '環境' }, { k: 'room', label: '機房' }, { k: 'seen_text', label: '偵測' }, { k: 'exist_label', label: '依據' }]"
                 :export-cols="[{ k: 'esxi_text', label: '所在 ESXi' }]" />
        <p class="muted small">ESXi {{ sm.summary.esxi }} 台・Cluster {{ sm.summary.clusters }} 個・Datastore {{ sm.summary.datastores }} 個・<NuxtLink to="/v2/arch">架構圖</NuxtLink></p>
      </template>

      <template v-else-if="tab === 'deps'">
        <p class="muted">上下游：<b>{{ sm.deps_state_label }}</b><template v-if="sm.summary.hosts - sm.deps_observed_hosts > 0">・{{ sm.summary.hosts - sm.deps_observed_hosts }} 台還沒有連線資料</template><InfoNote>來源是人工登記與主機連線；有人工登記就只用人工登記。查不到不代表沒有。</InfoNote></p>
        <template v-if="sm.deps_unobserved_hosts?.length && sm.deps_state !== 'has'">
          <h3 class="h3">沒有連線資料的主機 {{ sm.deps_unobserved_hosts.length }}</h3>
          <V2Table :rows="sm.deps_unobserved_hosts" prefix="N" empty="無" :cols="[{ k: 'hostname', label: '主機名稱', link: (r: any) => `/v2/machine/${encodeURIComponent(r.key)}` }, { k: 'ip', label: 'IP', mono: true }, { k: 'asset_serial', label: '序號', mono: true }]" />
        </template>
        <h3 class="h3">本系統依賴（下游）{{ sm.depends_on.length }}</h3>
        <V2Table :rows="depRows(sm.depends_on)" prefix="D" empty="無" :cols="[{ k: 'api_id', label: '代號', mono: true, link: sysUrl }, { k: 'name', label: '系統名稱', link: sysUrl }, { k: 'type', label: '關係' }, { k: 'src', label: '來源' }, { k: 'hub_text', label: '備註' }]" />
        <h3 class="h3">依賴本系統（上游）{{ sm.depended_by.length }}</h3>
        <V2Table :rows="depRows(sm.depended_by)" prefix="U" empty="無" :cols="[{ k: 'api_id', label: '代號', mono: true, link: sysUrl }, { k: 'name', label: '系統名稱', link: sysUrl }, { k: 'type', label: '關係' }, { k: 'src', label: '來源' }, { k: 'hub_text', label: '備註' }]" />
      </template>

      <!-- L9（三層分離）：關係圖自己一個頁籤，不夾在上下游表格下面 -->
      <template v-else-if="tab === 'graph'">
        <V2SystemMap :api-id="id" @update:api-id="(v: string | null) => v && v !== id && navigateTo(`/v2/system/${encodeURIComponent(v)}?tab=graph`)" @impact="(n: string) => router.replace({ query: { tab: 'impact', node: n || undefined } })" />
      </template>
      <template v-else-if="tab === 'impact'">
        <ClientOnly><V2RelationGraph :key="impNodeId" :node-id="impNodeId" :height="420" /></ClientOnly>
        <p v-if="impErr" class="err">{{ impErr }}</p>
        <p v-else-if="!imp" class="muted">載入中…</p>
        <template v-else>
          <div v-if="impNode" class="bar"><b>以「{{ impTitle }}」為中心</b><NuxtLink :to="{ query: { tab: 'impact' } }">回本系統的影響範圍</NuxtLink></div>
          <div class="bar"><span>若{{ impNode ? '「' + impTitle + '」' : '本系統' }}停止：受影響業務系統 <b>{{ imp.summary.by_biz_system.length }}</b> 個、需通知 {{ imp.summary.notify.length }} 人</span>
            <NuxtLink v-if="canSee('/v2/incident')" class="btn2" :to="`/v2/incident?new=1&title=${encodeURIComponent(impTitle + ' 停機')}`">建立事件</NuxtLink>
            <InfoNote>沿上下游與主機關係推算；上下游沒資料時結果會偏少。</InfoNote></div>
          <p v-if="!imp.deps_available" class="muted">上下游無資料，影響範圍只含本系統主機本身。</p>
          <V2Table :rows="imp.summary.by_biz_system" prefix="B" empty="沒有其他受影響的業務系統" :cols="[{ k: 'api_id', label: '代號', mono: true, link: sysUrl }, { k: 'name', label: '系統名稱', link: sysUrl }, { k: 'severity', label: '重要度' }, { k: 'depth', label: '距離', mono: true, text: (r: any) => `${r.depth} 層` }]" />
          <h3 class="h3">依位置</h3>
          <V2Table :rows="imp.summary.by_location" prefix="L" empty="無" :cols="[{ k: 'location', label: '位置' }, { k: 'count', label: '受影響', mono: true }]" />
        </template>
      </template>

      <template v-else-if="tab === 'contacts'">
        <ClientOnly><V2SystemBcp :api-id="id" /></ClientOnly>
        <h3 class="h3">聯絡資訊</h3>
        <ClientOnly><ContactCard :api-id="id" /></ClientOnly>
      </template>
    </template>
  </V2Page>
</template>

<style scoped>
.h1 { margin: 0; font-size: 22px; font-weight: 700; }
.h3 { margin: 16px 0 6px; font-size: 15px; }
.bar { display: flex; gap: 10px; align-items: center; flex-wrap: wrap; font-size: 13px; margin-bottom: 8px; }
/* 2026-12-05 使用者核定 B7：基本資料兩組並排（寬畫面），備援判定表上移到第一屏；窄畫面退回一欄 */
.kv { display: grid; grid-template-columns: 120px minmax(0, 1fr) 120px minmax(0, 1fr); gap: 6px 16px; margin: 0 0 8px; font-size: 14px; }
.kv dt:nth-of-type(2n) { padding-left: 24px; }   /* 兩組之間拉開，不會看串行 */
@media (max-width: 1200px) { .kv { grid-template-columns: 120px minmax(0, 1fr); } .kv dt:nth-of-type(2n) { padding-left: 0; } }
.kv dt { color: var(--ink-aux); } .kv dd { margin: 0; overflow-wrap: anywhere; }
.btn2 { border: 1px solid var(--border-strong); background: var(--card); color: var(--ink); border-radius: 8px; padding: 4px 12px; font-size: 13px; text-decoration: none; }
.muted { color: var(--muted); font-size: 13px; } .small { font-size: 12px; } .mono { font-family: var(--disp); }
.err { color: var(--bad); }
.sub { font-size: 12px; color: var(--ink-aux); }
.todo { background: var(--card); border: 1px solid var(--border); border-left: 4px solid var(--warn); border-radius: 12px; padding: 8px 12px; margin: 0 0 12px; font-size: 14px; }
.todo .it { display: flex; gap: 10px; align-items: center; padding: 5px 0; border-top: 1px solid var(--line); }
.todo .sp { flex: 1; }
</style>
