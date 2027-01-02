<script setup lang="ts">
// 5.3 VM 管理建議（2.089.0，使用者 2026-12-08：「Webit 可以增加對 VM 管理建議，但我們不做變更」）。
// 資料：/api/vm-advice/overview（vm_advice.py；只讀已匯入的 RVTools vPartition／vTools，不連 vCenter、不改設定）。
// 頁籤：內部磁碟快滿｜VMware Tools｜光碟還連著｜疑似孤兒磁碟檔｜長期關機（後三項 2.090.0，只列參考）。數字卡＝表格篩選（網址 ?tab=&view= 可分享）；加總＝下鑽（卡片數＝表格筆數）。
// 舊快照、Datastore 快滿已在 5.2 儲存容量，這頁不重做，只放連結。
definePageMeta({ layout: 'v2' })
const { apiFetch } = useApi()
const { isAdmin } = useAuth()
const route = useRoute()
const router = useRouter()
const va = ref<any>(null)
const err = ref('')
try { va.value = await apiFetch<any>('/api/vm-advice/overview') } catch (e: any) { err.value = `VM 管理建議載入失敗：${e?.data?.detail ?? e?.message ?? '未知錯誤'}` }
const disk = computed(() => va.value?.disk ?? null)
const tools = computed(() => va.value?.tools ?? null)
const cd = computed(() => va.value?.cdrom ?? null)
const zb = computed(() => va.value?.zombie ?? null)
const off = computed(() => va.value?.off ?? null)
const TABS = computed(() => [
  { k: 'disk', label: `內部磁碟快滿 ${disk.value ? disk.value.high + disk.value.handle : ''}` },
  { k: 'tools', label: `VMware Tools ${tools.value ? tools.value.not_installed + tools.value.not_running : ''}` },
  { k: 'cdrom', label: `參考・光碟還連著 ${cd.value?.count ?? ''}` },
  { k: 'zombie', label: `參考・疑似孤兒磁碟檔 ${zb.value?.count ?? ''}` },
  { k: 'off', label: `參考・長期關機 ${off.value?.count ?? ''}` },
])
const TAB_KEYS = ['disk', 'tools', 'cdrom', 'zombie', 'off']
const tab = computed({ get: () => (TAB_KEYS.includes(String(route.query.tab)) ? String(route.query.tab) : 'disk'),
  set: (v: string) => router.replace({ query: { ...route.query, tab: v, view: undefined, ds: undefined } }) })
// 網址帶了不認得的 view（例：從別頁殘留）一律當沒篩選，不顯示假的空表
const DISK_VIEWS = ['high', 'handle']
const TOOL_VIEWS = ['toolsNotInstalled', 'toolsNotRunning', 'toolsOld', 'unknown']
const view = computed(() => { const v = typeof route.query.view === 'string' ? route.query.view : ''; return (tab.value === 'tools' ? TOOL_VIEWS : DISK_VIEWS).includes(v) ? v : '' })
const viewTo = (t: string, v: string) => ({ query: { ...route.query, tab: t, view: v || undefined } })
const hostLink = (r: any) => (r.asset_serial ? `/v2/machine/${encodeURIComponent(r.asset_serial)}` : null)
const mib = (v: number | null | undefined) => (v == null ? '—' : v >= 1024 * 1024 ? `${(v / 1024 / 1024).toFixed(1)} TiB` : v >= 1024 ? `${(v / 1024).toFixed(1)} GiB` : `${Math.round(v)} MiB`)
const noSheet = (x: any, sheet: string, none: string) => (x?.missing ? ((va.value?.api_vcs ?? []).length ? `這項只有 RVTools 有（${sheet}），跳板機 API 收集的 vCenter 沒有這項資料` : `沒有匯入 RVTools 的 ${sheet} 分頁，這頁沒有判斷`) : none)
// U24：跳板機 API 收集、沒有這項資料的 vCenter（RVTools 才有 vPartition／vHealth）
const apiOnly = (sheet: string) => ((va.value?.api_only ?? {})[sheet] ?? []) as string[]
const atText = (r: any) => `${r.collected_at ?? '—'}${r.stale ? '・過期' : ''}`

const cdCols = [
  { k: 'vm', label: 'VM', link: hostLink },
  { k: 'device', label: '裝置', text: (r: any) => r.device || '—' },
  { k: 'power_text', label: '電源' },
  { k: 'apids', label: '業務系統', text: (r: any) => (r.apids ?? []).join('、') || '—' },
  { k: 'os', label: '作業系統', text: (r: any) => r.os || '—' },
  { k: 'cluster', label: 'Cluster', text: (r: any) => r.cluster || '—' },
  { k: 'vcenter', label: 'vCenter', mono: true, text: (r: any) => r.vcenter || '—' },
  { k: 'asset_text', label: '資產', mono: true, text: (r: any) => r.asset_text || '—' },
  { k: 'why', label: '依據', brief: () => 'RVTools 健康檢查' },
  { k: 'collected_at', label: '資料時間', mono: true, text: atText },
]

// 孤兒磁碟檔：先看哪個儲存區最多，點一列只看那個儲存區（網址 ?ds= 可分享）
const ds = computed(() => (typeof route.query.ds === 'string' ? route.query.ds : ''))
const dsVc = computed(() => (typeof route.query.vc === 'string' ? route.query.vc : ''))
const dsKnown = computed(() => (zb.value?.by_datastore ?? []).some((x: any) => x.datastore === ds.value && (x.vcenter ?? '') === dsVc.value))
const zbRows = computed(() => (zb.value?.rows ?? []).filter((r: any) => !dsKnown.value
  || ((r.datastore ?? '（無法判讀）') === ds.value && (r.vcenter ?? '') === dsVc.value)))
const dsCols = [
  { k: 'datastore', label: '儲存區', link: (r: any) => `/v2/vmadvice?tab=zombie&vc=${encodeURIComponent(r.vcenter ?? '')}&ds=${encodeURIComponent(r.datastore)}` },
  { k: 'vcenter', label: 'vCenter', mono: true, text: (r: any) => r.vcenter || '—' },
  { k: 'count', label: '檔案數', mono: true },
]
const zbCols = [
  { k: 'datastore', label: '儲存區', text: (r: any) => r.datastore || '（無法判讀）' },
  { k: 'folder', label: '資料夾', mono: true, text: (r: any) => r.folder || '—' },
  { k: 'file', label: '檔案', mono: true },
  { k: 'vcenter', label: 'vCenter', mono: true, text: (r: any) => r.vcenter || '—' },
  { k: 'why', label: '依據', brief: () => 'RVTools 健康檢查' },
  { k: 'collected_at', label: '資料時間', mono: true, text: atText },
]

const offCols = [
  { k: 'days', label: '天數', mono: true, text: (r: any) => `${r.days} 天` },
  { k: 'vm', label: 'VM', link: hostLink },
  { k: 'last_change', label: '關機依據日', mono: true, text: (r: any) => `${r.last_change}${r.basis === 'first_seen' ? '（系統第一次看到關機）' : '（設定最後異動）'}` },
  { k: 'in_use_mib', label: '佔用空間', mono: true, text: (r: any) => mib(r.in_use_mib) },
  { k: 'provisioned_mib', label: '配置空間', mono: true, text: (r: any) => mib(r.provisioned_mib) },
  { k: 'created', label: '建立日', mono: true, text: (r: any) => r.created || '—' },
  { k: 'annotation', label: '備註', text: (r: any) => r.annotation || '—' },
  { k: 'apids', label: '業務系統', text: (r: any) => (r.apids ?? []).join('、') || '—' },
  { k: 'cluster', label: 'Cluster', text: (r: any) => r.cluster || '—' },
  { k: 'vcenter', label: 'vCenter', mono: true, text: (r: any) => r.vcenter || '—' },
  { k: 'asset_text', label: '資產', mono: true, text: (r: any) => r.asset_text || '—' },
  { k: 'why', label: '依據', brief: () => '最後異動距資料時間' },
  { k: 'collected_at', label: '資料時間', mono: true, text: atText },
]

const diskCards = computed(() => [
  { k: 'high', label: '高（90% 以上）', tone: 'bad', n: disk.value?.high ?? 0 },
  { k: 'handle', label: '處理（80～89.9%）', tone: 'warn', n: disk.value?.handle ?? 0 },
])
const diskRows = computed(() => (disk.value?.rows ?? []).filter((r: any) => !view.value || r.level === view.value))
const diskCols = [
  { k: 'level_text', label: '燈號', tone: (r: any) => (r.level === 'high' ? 'bad' : 'warn') },
  { k: 'used_pct', label: '使用率', mono: true, text: (r: any) => `${r.used_pct}%` },
  { k: 'vm', label: 'VM', link: hostLink },
  { k: 'disk', label: '分割區', mono: true },
  { k: 'capacity_mib', label: '容量', mono: true, text: (r: any) => mib(r.capacity_mib) },
  { k: 'used_mib', label: '已用', mono: true, text: (r: any) => mib(r.used_mib) },
  { k: 'free_mib', label: '剩餘', mono: true, text: (r: any) => mib(r.free_mib) },
  { k: 'apids', label: '業務系統', text: (r: any) => (r.apids ?? []).join('、') || '—' },
  { k: 'os', label: '作業系統', text: (r: any) => r.os || '—' },
  { k: 'cluster', label: 'Cluster', text: (r: any) => r.cluster || '—' },
  { k: 'vcenter', label: 'vCenter', mono: true, text: (r: any) => r.vcenter || '—' },
  { k: 'asset_text', label: '資產', mono: true },
  { k: 'why', label: '依據', brief: () => '使用率門檻' },
  { k: 'exempt_text', label: '已知例外', link: (r: any) => (isAdmin.value && r.exempt_key ? `/v2/storage?tab=exempt&add=${encodeURIComponent(`vmdisk:${r.exempt_key}`)}` : null),
    text: (r: any) => r.exempt_text ?? (isAdmin.value && r.exempt_key ? '設為例外' : '—'), xtext: (r: any) => r.exempt_text ?? '—' },
  { k: 'collected_at', label: '資料時間', mono: true, text: atText },
]

const toolCards = computed(() => [
  { k: 'toolsNotInstalled', label: '沒裝', tone: 'bad', n: tools.value?.not_installed ?? 0 },
  { k: 'toolsNotRunning', label: '沒在跑', tone: 'bad', n: tools.value?.not_running ?? 0 },
  { k: 'toolsOld', label: '版本舊（參考，點了才列）', tone: '', n: tools.value?.old ?? 0 },
  { k: 'unknown', label: '狀態不明（參考）', tone: '', n: tools.value?.unknown ?? 0 },
])
// 預設只列要處理的（沒裝、沒在跑）；點「版本舊」卡才列版本舊
const toolEmpty = computed(() => {
  const v = view.value, by = tools.value?.exempted_by ?? {}
  if (v === 'toolsOld') return '沒有 Tools 版本舊的 VM'
  if (v === 'unknown') return '沒有 Tools 狀態不明的 VM'
  const n = v ? (by[v] ?? 0) : (tools.value?.exempted ?? 0)
  const what = v === 'toolsNotInstalled' ? '沒裝' : v === 'toolsNotRunning' ? '沒在跑' : '沒裝或沒在跑'
  return n ? `沒有 Tools ${what}的 VM（另有 ${n} 台已設已知例外）` : `沒有 Tools ${what}的 VM`
})
const toolRows = computed(() => (tools.value?.rows ?? []).filter((r: any) => (view.value ? r.kind === view.value : r.issue)))
const toolCols = [
  { k: 'kind_text', label: '狀況', tone: (r: any) => (r.issue ? 'bad' : '') },
  { k: 'source', label: '來源', text: (r: any) => (r.source === 'API' ? '跳板機 API' : 'RVTools') },
  { k: 'vm', label: 'VM', link: hostLink },
  { k: 'tools_version', label: 'Tools 版本', mono: true, text: (r: any) => r.tools_version || '—' },
  { k: 'required_version', label: '應有版本', mono: true, text: (r: any) => r.required_version || '—' },
  { k: 'heartbeat', label: '心跳', text: (r: any) => r.heartbeat || '—' },
  { k: 'apids', label: '業務系統', text: (r: any) => (r.apids ?? []).join('、') || '—' },
  { k: 'os', label: '作業系統', text: (r: any) => r.os || '—' },
  { k: 'cluster', label: 'Cluster', text: (r: any) => r.cluster || '—' },
  { k: 'vcenter', label: 'vCenter', mono: true, text: (r: any) => r.vcenter || '—' },
  { k: 'asset_text', label: '資產', mono: true },
  { k: 'why', label: '依據', brief: () => 'RVTools Tools 欄' },
  { k: 'exempt_text', label: '已知例外', link: (r: any) => (isAdmin.value && r.exempt_key ? `/v2/storage?tab=exempt&add=${encodeURIComponent(`vmtools:${r.exempt_key}`)}` : null),
    text: (r: any) => r.exempt_text ?? (isAdmin.value && r.exempt_key ? '設為例外' : '—'), xtext: (r: any) => r.exempt_text ?? '—' },
  { k: 'collected_at', label: '資料時間', mono: true, text: atText },
]

const concl = computed(() => {
  if (!va.value) return ''
  if (!va.value.data_at) return '還沒有匯入 RVTools，沒有資料可判斷'
  const d = disk.value, s = tools.value
  return `資料時間 ${va.value.data_at}${va.value.stale ? '（過期）' : ''}：${d.high + d.handle} 個分割區快滿（${d.vms} 台 VM）、${s.not_installed + s.not_running} 台 Tools 異常`
})
const todos = computed(() => {
  const t: { text: string; label: string; to: any }[] = []
  if (!va.value) return t
  if (!va.value.data_at) { t.push({ text: '還沒有 RVTools 資料', label: '去資料匯入', to: '/v2/settings?st=import' }); return t }
  for (const m of va.value.missing ?? []) t.push({ text: `RVTools 的 ${m} 分頁沒有匯入，這部分沒有判斷`, label: '去資料匯入', to: '/v2/settings?st=import' })
  if (va.value.stale) t.push({ text: `RVTools 資料超過 ${va.value.stale_days} 天沒更新，建議可能已過時`, label: '去資料匯入', to: '/v2/settings?st=import' })
  const d = disk.value, s = tools.value
  if (d.high) t.push({ text: `${d.high} 個 VM 分割區使用率 90% 以上`, label: '只看這些', to: viewTo('disk', 'high') })
  if (d.handle) t.push({ text: `${d.handle} 個 VM 分割區使用率 80～89.9%`, label: '只看這些', to: viewTo('disk', 'handle') })
  if (s.not_installed) t.push({ text: `${s.not_installed} 台開機中的 VM 沒裝 VMware Tools`, label: '只看這些', to: viewTo('tools', 'toolsNotInstalled') })
  if (s.not_running) t.push({ text: `${s.not_running} 台開機中的 VM VMware Tools 沒在跑`, label: '只看這些', to: viewTo('tools', 'toolsNotRunning') })
  return t
})
</script>

<template>
  <V2Page v-model="tab" :tabs="TABS">
    <template #title><h1 class="h1">5.3 VM 管理建議</h1></template>
    <template #conclusion>
      <span data-testid="va-concl">{{ concl }}</span>
      <InfoNote>只讀已匯入的 RVTools 資料（vPartition、vTools、vHealth、vInfo）與跳板機 API（Aria）每週收集的 VM 清單；API 收集的 vCenter 只有 VM 清單與 Tools 狀態，沒有內部磁碟、光碟、孤兒磁碟檔，也沒有設定最後異動（長期關機改用系統第一次看到它關機的日期，是下限），每座 vCenter 只看最近一批，所以每座請匯完整的一份（分叢集分檔匯入，後一份會蓋掉前一份）；不連 vCenter、不改任何設定；建議交 VMware 組處理。只判開機中、不是範本的 VM（關機的分割區與 Tools 狀態是舊值）。每座 vCenter 只用最近一次匯入（更早匯入才有的 VM 視為已刪），同一台 VM 的同一個分割區只算一次。/snap 這類固定滿的唯讀分割區不判。跟 5.2 實體主機磁碟（登入主機收集）是不同來源，同一台兩邊數字可能不同；內部磁碟可設「已知例外（不提醒）」：管理員在「已知例外」欄按「設為例外」，跟 5.2 共用同一份清單與稽核（原因必填、有期限、用量再升就失效）；Tools 沒裝、沒在跑也可以設（例如廠商設備裝不了 Tools），設了就不算進「要你處理」；狀態換了（沒裝→沒在跑、或修好）例外就失效，之後再壞照常提醒；RVTools 沒有 VM UUID 的列不能設例外（欄位顯示「—」）。Tools 狀態空白或不認得列「狀態不明」，不算正常。內部磁碟：使用率＝已用 ÷ 容量，≥80% 處理、≥90% 高，跟主機磁碟同一把尺；容量查不到才用 100 − 剩餘 %。Tools：沒裝、沒在跑會影響備份靜止、正常關機與監控；版本舊只列參考。光碟還連著（RVTools 健康檢查 CDROM）：會擋 vMotion／DRS 搬移、ISO 所在儲存區不能卸載，只列參考。疑似孤兒磁碟檔（健康檢查 Zombie）：儲存區上有 vmdk 但沒有 VM 掛它，RVTools 自己標「可能」，複寫、備份工具、範本留存區會誤判，刪除前一定要 VMware 組逐一確認。長期關機：關機、不是範本、不是 SRM 備援佔位，資料時間減「設定最後異動」≥ 90 天；RVTools 沒有關機多久的欄位，設定最後異動是最接近的依據（是推測，不是精確關機日：關機後改過設定會變短、很久沒改設定才關機會變長）；佔用空間＝實際用掉的儲存。後三個頁籤只列參考，不算在「要你處理」。資料時間超過「儲存容量資料過期天數」標過期。舊快照與 Datastore 快滿在 5.2 儲存容量。</InfoNote>
      <div v-if="va" class="todo" :class="{ ok: !todos.length }" data-testid="va-todo">
        <b v-if="todos.length">要你處理（{{ todos.length }} 件）</b><b v-else>沒有要你處理的事</b>
        <div v-for="(t, i) in todos" :key="i" class="it"><span class="sp">{{ t.text }}</span><NuxtLink class="lnk" :to="t.to">{{ t.label }}</NuxtLink></div>
      </div>
    </template>
    <template #tab>
      <p v-if="err" class="err">{{ err }}</p>
      <template v-else-if="va && tab === 'disk'">
        <div class="cards">
          <NuxtLink v-for="c in diskCards" :key="c.k" class="kc" :class="[c.tone, { on: view === c.k }]" :to="viewTo('disk', view === c.k ? '' : c.k)" :data-testid="`va-k-${c.k}`">
            <b>{{ c.n }} 個</b><span>{{ c.label }}</span></NuxtLink>
        </div>
        <p v-if="disk.exempt_error" class="err">{{ disk.exempt_error }}</p>
        <V2Table :rows="diskRows" :cols="diskCols" prefix="V" unit="個分割區" export-name="VM內部磁碟快滿"
                 :empty="noSheet(disk, 'vPartition', disk.exempted ? `沒有要處理的分割區（另有 ${disk.exempted} 個已設已知例外）` : '沒有使用率 ≥80% 的 VM 分割區')" />
        <p class="meta">判斷 {{ disk.judged }} 個分割區（{{ disk.vms }} 台 VM 有建議）；已知例外不列 {{ disk.exempted }}（<NuxtLink to="/v2/storage?tab=exempt">管理</NuxtLink>）；查不到使用率 {{ disk.uncollected }}、關機或範本不判 {{ disk.skipped_inactive }}、固定滿（/snap）不判 {{ disk.fixed_excluded }}、舊匯入不列 {{ disk.old_rows }}。Tools 沒裝或沒在跑的 VM 不會回報內部磁碟。Datastore 快滿、舊快照見 <NuxtLink to="/v2/storage">5.2 儲存容量</NuxtLink>。<template v-if="apiOnly('vPartition').length">跳板機 API 收集、沒有內部磁碟資料的 vCenter：{{ apiOnly('vPartition').join('、') }}。</template></p>
      </template>
      <template v-else-if="va && tab === 'tools'">
        <div class="cards">
          <NuxtLink v-for="c in toolCards" :key="c.k" class="kc" :class="[c.tone, { on: view === c.k }]" :to="viewTo('tools', view === c.k ? '' : c.k)" :data-testid="`va-k-${c.k}`">
            <b>{{ c.n }} 台</b><span>{{ c.label }}</span></NuxtLink>
        </div>
        <p v-if="tools.exempt_error" class="err">{{ tools.exempt_error }}</p>
        <V2Table :rows="toolRows" :cols="toolCols" prefix="T" unit="台" export-name="VMwareTools異常"
                 :empty="noSheet(tools, 'vTools', toolEmpty)" />
        <p class="meta">判斷 {{ tools.judged }} 台開機中的 VM：正常 {{ tools.ok }}<template v-if="tools.api_rows">（其中 {{ tools.api_rows }} 台用跳板機 API 的狀態）</template>；已知例外不列 {{ tools.exempted ?? 0 }}（<NuxtLink to="/v2/storage?tab=exempt">{{ isAdmin ? '管理' : '檢視' }}</NuxtLink>）；關機或範本不判 {{ tools.skipped_inactive }}、舊匯入不列 {{ tools.old_rows }}。</p>
      </template>
      <template v-else-if="va && tab === 'cdrom'">
        <div class="cards">
          <div class="kc" data-testid="va-k-cdrom"><b>{{ cd.count }} 個</b><span>光碟機還連著（開機中 {{ cd.powered_on }} 台）</span></div>
        </div>
        <V2Table :rows="cd.rows" :cols="cdCols" prefix="C" unit="個" export-name="VM光碟還連著" :empty="noSheet(cd, 'vHealth', '沒有光碟還連著的 VM')" />
        <p class="meta">RVTools 原始 {{ cd.raw }} 筆健康檢查；舊匯入不列 {{ cd.old_rows }}。<template v-if="apiOnly('vHealth').length">跳板機 API 收集、沒有這項資料的 vCenter：{{ apiOnly('vHealth').join('、') }}。</template></p>
      </template>
      <template v-else-if="va && tab === 'zombie'">
        <div class="cards">
          <NuxtLink class="kc" :class="{ on: !dsKnown }" :to="{ query: { ...route.query, tab: 'zombie', ds: undefined, vc: undefined } }" data-testid="va-k-zombie"><b>{{ zb.count }} 個</b><span>疑似孤兒磁碟檔</span></NuxtLink>
          <div class="kc"><b>{{ zb.datastores }} 個</b><span>儲存區</span></div>
        </div>
        <V2Table :rows="zb.by_datastore" :cols="dsCols" prefix="D" unit="個儲存區" export-name="孤兒磁碟檔_依儲存區" :empty="noSheet(zb, 'vHealth', '沒有疑似孤兒磁碟檔')" />
        <h3 class="h3">檔案{{ dsKnown ? `：${ds}` : '' }}</h3>
        <V2Table :rows="zbRows" :cols="zbCols" prefix="Z" unit="個檔案" export-name="疑似孤兒磁碟檔" :empty="noSheet(zb, 'vHealth', '沒有疑似孤兒磁碟檔')" />
        <p class="meta">RVTools 原始 {{ zb.raw }} 筆健康檢查；舊匯入不列 {{ zb.old_rows }}。<template v-if="apiOnly('vHealth').length">跳板機 API 收集、沒有這項資料的 vCenter：{{ apiOnly('vHealth').join('、') }}。</template></p>
      </template>
      <template v-else-if="va && tab === 'off'">
        <div class="cards">
          <div class="kc" data-testid="va-k-off"><b>{{ off.count }} 台</b><span>關機且 {{ off.threshold_days }} 天以上沒異動設定</span></div>
          <div class="kc"><b>{{ mib(off.in_use_mib) }}</b><span>佔用空間合計</span></div>
        </div>
        <V2Table :rows="off.rows" :cols="offCols" prefix="O" unit="台" export-name="長期關機VM" :empty="noSheet(off, 'vInfo', '沒有長期關機的 VM')" />
        <p class="meta">關機 {{ off.off_total }} 台：{{ off.threshold_days }} 天內有異動 {{ off.recent }}<template v-if="off.watching">、觀察中（看到關機未滿 {{ off.threshold_days }} 天）{{ off.watching }}</template>、天數不明 {{ off.unknown_days }}<template v-if="off.unknown_days && off.unknown_examples?.length">（設定最後異動原始值例：{{ off.unknown_examples.join('、') }}）</template>；範本不算，SRM 備援佔位不列 {{ off.srm_excluded }}，暫停中 {{ off.suspended }} 台另計。</p>
      </template>
    </template>
  </V2Page>
</template>

<style scoped>
.h1 { margin: 0; font-size: 22px; font-weight: 700; }
.err { color: var(--bad); }
.cards { display: grid; grid-template-columns: repeat(auto-fit, minmax(140px, 1fr)); gap: 8px; margin: 0 0 10px; }
.kc { display: block; text-decoration: none; color: var(--ink); background: var(--card); border: 1px solid var(--border); border-radius: 12px; padding: 8px 12px; }
.kc b { display: block; font-family: var(--disp); font-size: 20px; } .kc span { font-size: 12px; color: var(--ink-aux); }
.kc.on { border-color: var(--brand); background: var(--mint); } .kc.bad b { color: var(--bad); } .kc.warn b { color: var(--warn-text); }
.todo { background: var(--card); border: 1px solid var(--border); border-left: 4px solid var(--warn); border-radius: 12px; padding: 8px 12px; margin: 10px 0 0; font-size: 14px; }
.todo.ok { border-left-color: var(--good); }
.todo .it { display: flex; gap: 10px; align-items: center; padding: 5px 0; border-top: 1px solid var(--line); }
.todo .sp { flex: 1; } .todo .lnk { color: var(--brand-dark); font-size: 13px; }
.h3 { font-size: 14px; margin: 12px 0 6px; }
.meta { font-size: 12px; color: var(--ink-aux); margin-top: 6px; }
</style>
