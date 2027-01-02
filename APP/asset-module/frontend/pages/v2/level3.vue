<script setup lang="ts">
// 6.3 Level 3 首批（2.078.0）：2026-12-04 長官同意先申請 Level 3 非核心主機的防火牆，申請期間（約 1～2 週）先備妥：
//   防火牆申請（逐台逐 IP＋網段，可匯出當附件）｜開通後驗收（四關）｜負責人待補（可派工）。
// 資料：/api/reports/level3/{hosts,acceptance,owner-gaps}、/api/reports/scan-gaps（段，篩 level3_machines>0）。
// 全部唯讀；卡片數字＝點下去那批列（同一份後端旗標）。
definePageMeta({ layout: 'v2' })
const route = useRoute()
const router = useRouter()
const { apiFetch } = useApi()
const errMsg = (e: any) => { const d = e?.data?.detail; return typeof d === 'string' ? d : e?.message ?? '未知錯誤' }
const q = (k: string) => (typeof route.query[k] === 'string' ? String(route.query[k]) : '')
const tab = computed({
  get: () => (['fw', 'accept', 'owner'].includes(q('tab')) ? q('tab') : 'fw'),
  set: (v: string) => router.replace({ query: { tab: v } }),
})
const f = computed(() => q('f'))
function pick(v: string) { router.replace({ query: { ...route.query, f: f.value === v ? undefined : v } }) }

const hosts = ref<any>(null); const acc = ref<any>(null); const own = ref<any>(null); const segs = ref<any>(null)
const err = reactive<Record<string, string>>({})
async function load(k: string) {
  try {
    if (k === 'fw') { if (!hosts.value) hosts.value = await apiFetch('/api/reports/level3/hosts'); if (!segs.value) segs.value = await apiFetch('/api/reports/scan-gaps', { query: { only_in_scope: false } }) }
    if (k === 'accept' && !acc.value) acc.value = await apiFetch('/api/reports/level3/acceptance')
    if (k === 'owner' && !own.value) own.value = await apiFetch('/api/reports/level3/owner-gaps')
    err[k] = ''
  } catch (e: any) { err[k] = `載入失敗：${errMsg(e)}` }
}
// 先載目前頁籤，其他頁籤依序在背景載（不同時打三支重查詢；Antigravity 檢核 9）
onMounted(async () => { await load(tab.value); for (const k of ['fw', 'accept', 'owner']) if (k !== tab.value) await load(k) })

const TABS = computed(() => [
  { k: 'fw', label: `防火牆申請${hosts.value ? ' ' + hosts.value.summary.need_ips : ''}` },
  { k: 'accept', label: `開通後驗收${acc.value ? ' ' + acc.value.summary.overall.pass + '/' + acc.value.summary.machines : ''}` },
  { k: 'owner', label: `負責人待補${own.value ? ' ' + own.value.summary.total : ''}` },
])
const n = (v: any) => (v === null || v === undefined ? '—' : String(v))
const concl = computed(() => `Level 3 共 ${n(hosts.value?.summary.machines)} 台・要申請防火牆 ${n(hosts.value?.summary.need_ips)} 個 IP・驗收通過 ${n(acc.value?.summary.overall.pass)} 台・負責人待補 ${n(own.value?.summary.total)} 台`)
const todo = computed(() => {
  const out: { k: string; text: string; to: any }[] = []
  if (hosts.value?.summary.need_ips) out.push({ k: 'fw', text: `${hosts.value.summary.need_ips} 個 IP（${hosts.value.summary.need_machines} 台、${hosts.value.summary.need_segments} 段）要申請防火牆`, to: { query: { tab: 'fw', f: 'need' } } })
  if (own.value?.summary.total) out.push({ k: 'own', text: `${own.value.summary.total} 台沒有通知得到的負責人`, to: { query: { tab: 'owner' } } })
  return out
})
const mlink = (r: any) => (r.serial ? `/v2/machine/${encodeURIComponent(r.serial)}` : r.ip ? `/v2/machine/${encodeURIComponent(String(r.ip).split('、')[0])}` : null)

// ===== 防火牆申請 =====
const fwRows = computed(() => (hosts.value?.rows ?? []).filter((r: any) => (f.value === 'need' ? r.need : f.value === 'ok' ? r.has_ip && !r.need : f.value === 'noip' ? !r.has_ip : true)))
const fwCols = [
  { k: 'hostname', label: '主機', link: mlink }, { k: 'ip', label: '目的 IP', mono: true }, { k: 'port', label: '目的埠' },
  { k: 'platform', label: '平台' }, { k: 'environment', label: '環境' },
  { k: 'asset_name', label: '系統名稱' }, { k: 'segment', label: '網段', mono: true }, { k: 'segment_kind', label: '網段掃描狀態' },
  { k: 'state', label: '納管狀態' }, { k: 'need', label: '要申請', text: (r: any) => (!r.has_ip ? '—' : r.need ? '要' : '不用'), tone: (r: any) => (!r.has_ip ? 'none' : r.need ? 'test' : 'prod') },
  { k: 'reach_why', label: '依據', brief: (r: any) => String(r.reach_why).slice(0, 24) },
]
// 來源 IP 只在匯出（防火牆申請附件）帶出，畫面不顯示本機位址（2026-12-05 驗收 B4：對外展示會露出是哪一台）
const fwExportCols = [{ k: 'source', label: '來源（戰情室）', mono: true }]
const segRows = computed(() => (segs.value?.rows ?? []).filter((r: any) => r.level3_machines > 0).map((r: any, i: number) => ({ ...r, __no: i + 1 })))
const segCols = [
  { k: 'cidr', label: '網段', mono: true }, { k: 'location', label: '機房' }, { k: 'environment', label: '環境' },
  { k: 'level3_machines', label: 'Level 3 台數', mono: true }, { k: 'registered_machines', label: '登記台數', mono: true },
  { k: 'kind', label: '掃描狀態' }, { k: 'last_ok_scan', label: '最後掃通', mono: true },
]

// ===== 開通後驗收 =====
const TONE: Record<string, string> = { pass: 'prod', fail: 'test', unknown: 'none', na: 'dr' }
const accRows = computed(() => (acc.value?.rows ?? []).filter((r: any) => {
  if (!f.value) return true
  const [k, v] = f.value.split(':')
  return k === 'all' ? r.overall === v : r[k] === v
}))
const accCols = [
  { k: 'hostname', label: '主機', link: mlink }, { k: 'ip', label: 'IP', mono: true }, { k: 'platform', label: '平台' },
  { k: 'overall_label', label: '驗收', tone: (r: any) => TONE[r.overall] },
  ...(['net', 'account', 'key', 'data'] as const).map(k => ({ k: `${k}_label`, label: ({ net: '網路連得到', account: '收集帳號', key: '金鑰登入', data: '收得到資料' } as any)[k], tone: (r: any) => TONE[r[k]] })),
  { k: 'why', label: '依據', text: (r: any) => [`網路：${r.net_why}`, `帳號：${r.account_why}`, `金鑰：${r.key_why}`, `資料：${r.data_why}`].join('；'), brief: (r: any) => r[r.overall === 'pass' ? 'data_why' : (['net', 'account', 'key', 'data'].find(k => r[k] === 'fail') ?? 'net') + '_why'] },
]

// ===== 負責人待補 =====
const ownRows = computed(() => (own.value?.rows ?? []).filter((r: any) => (f.value === 'disk' ? r.disk_pct != null && r.disk_pct >= 80 : f.value === 'alert' ? r.alerts >= (own.value?.alert_min ?? 5) : f.value === 'onboard' ? r.to_onboard : true)))
const ownCols = [
  { k: 'hostname', label: '主機', link: mlink }, { k: 'ip', label: 'IP', mono: true }, { k: 'environment', label: '環境' },
  { k: 'asset_name', label: '系統名稱' }, { k: 'why', label: '列入原因' }, { k: 'owner', label: 'CIA 擁有者' }, { k: 'custodian', label: '保管者' },
  { k: 'user_name', label: '使用者' }, { k: 'gap', label: '缺什麼', brief: (r: any) => String(r.gap).split('；')[0] }, { k: 'suggest', label: '建議派給' },
]

</script>

<template>
  <V2Page v-model="tab" :tabs="TABS" width="wide">
    <template #title><h1 class="h1">6.3 Level 3 首批</h1></template>
    <template #conclusion>
      <span data-testid="l3-concl">{{ concl }}</span>
      <InfoNote>Level 3＝CIA 資產群組「H3-第三類系統設備」（同一台任一筆現役登記是 H3 就算，退役不算）。VMware 平台本身（ESXi／vCenter）依規定不納管，不列進要申請與驗收。本頁全部唯讀：只讀本機資料，不連任何主機、不寄任何通知。221 沒有 WhatsUp 資料，磁碟與告警條件在 221 一定是 0。</InfoNote>
    </template>
    <template #tab>
      <div class="todo" data-testid="l3-todo"><b>要你處理<template v-if="todo.length">（{{ todo.length }} 件）</template></b>
        <div v-for="t in todo" :key="t.k" class="it"><span class="sp">{{ t.text }}</span><NuxtLink class="pbtn" :to="t.to">查看</NuxtLink></div>
        <div v-if="!todo.length" class="it muted">沒有要你處理的事</div></div>
      <p v-if="err[tab]" class="err">{{ err[tab] }}</p>

      <template v-if="tab === 'fw' && hosts">
        <div class="cards">
          <button type="button" class="kc" :class="{ on: !f }" data-testid="fw-all" @click="pick('')"><b>{{ hosts.rows.length }}</b><span>全部・{{ hosts.summary.machines }} 台</span></button>
          <button type="button" class="kc" :class="{ on: f === 'need' }" data-testid="fw-need" @click="pick('need')"><b>{{ hosts.summary.need_ips }}</b><span>要申請的 IP・{{ hosts.summary.need_machines }} 台・{{ hosts.summary.need_segments }} 段</span></button>
          <button type="button" class="kc" :class="{ on: f === 'ok' }" data-testid="fw-ok" @click="pick('ok')"><b>{{ hosts.summary.ok_ips }}</b><span>已連得到的 IP</span></button>
          <button type="button" class="kc" :class="{ on: f === 'noip' }" data-testid="fw-noip" @click="pick('noip')"><b>{{ hosts.summary.no_ip }}</b><span>沒有 IP 的主機</span></button><InfoNote>沒有 IP 的主機要先在 CIA 補 IP，才能判斷要不要申請防火牆。</InfoNote>
        </div>
        <p class="muted">來源 IP<InfoNote>來源（戰情室）：{{ hosts.source_ips.join('、') || '待確認' }}（匯出時帶在「來源」欄）。「要申請」＝逐 IP 看最近 {{ hosts.evid_days }} 天內最新一筆收集／納管紀錄，不是「連得到」（成功，或登入被拒＝埠是通的）就要申請；掃描看得到不算（掃描用的埠不一定是 22／5985）。Linux／AIX 申請 22/TCP（SSH），Windows 申請 5985/TCP（WinRM）。匯出＝目前篩選結果，可直接當申請附件。</InfoNote></p>
        <V2Table :rows="fwRows" :cols="fwCols" :export-cols="fwExportCols" prefix="F" empty="沒有 Level 3 主機" export-name="Level3防火牆申請_主機" />
        <h3 class="h3">Level 3 所在網段 {{ segRows.length }}</h3>
        <V2Table :rows="segRows" :cols="segCols" prefix="N" empty="沒有 Level 3 網段" export-name="Level3防火牆申請_網段" />
      </template>

      <template v-else-if="tab === 'accept' && acc">
        <div class="cards">
          <button type="button" class="kc" :class="{ on: !f }" @click="pick('')"><b>{{ acc.summary.machines }}</b><span>要驗收的主機</span></button>
          <button type="button" class="kc" :class="{ on: f === 'all:pass' }" data-testid="acc-pass" @click="pick('all:pass')"><b>{{ acc.summary.overall.pass }}</b><span>驗收通過</span></button>
          <button type="button" class="kc" :class="{ on: f === 'all:fail' }" data-testid="acc-fail" @click="pick('all:fail')"><b>{{ acc.summary.overall.fail }}</b><span>有關卡不通</span></button>
          <button type="button" class="kc" :class="{ on: f === 'all:unknown' }" @click="pick('all:unknown')"><b>{{ acc.summary.overall.unknown }}</b><span>還沒驗</span></button>
          <button v-for="c in acc.checks" :key="c.k" type="button" class="kc" :class="{ on: f === c.k + ':fail' }" :data-testid="'acc-' + c.k" @click="pick(c.k + ':fail')"><b>{{ acc.summary[c.k].fail }}</b><span>{{ c.label }}不通</span></button>
        </div>
        <p class="muted">判定時間 {{ acc.at }}<InfoNote>一律看最新一筆納管與收集紀錄（較新的失敗蓋過較舊的成功），不另外連主機；超過 {{ acc.evid_days }} 天的紀錄算「未驗」。網路：成功或登入被拒＝通過；逾時、拒絕連線＝不通。帳號：納管或收集登入成功＝通過；登入被拒、納管腳本沒跑完＝不通。金鑰：Linux／AIX 用金鑰收集成功；被拒＝不通；Windows 不適用。資料：最近 {{ acc.fresh_days }} 天內收集成功。防火牆開通後，到「6.1 納管作業」跑納管與收集，回來這頁看結果。</InfoNote></p>
        <V2Table :rows="accRows" :cols="accCols" prefix="A" empty="沒有符合的主機" export-name="Level3開通後驗收" />
      </template>

      <template v-else-if="tab === 'owner' && own">
        <div class="cards">
          <button type="button" class="kc" :class="{ on: !f }" @click="pick('')"><b>{{ own.summary.total }}</b><span>待補負責人的主機</span></button>
          <button type="button" class="kc" :class="{ on: f === 'disk' }" data-testid="own-disk" @click="pick('disk')"><b>{{ own.summary.disk }}</b><span>磁碟偏高</span></button>
          <button type="button" class="kc" :class="{ on: f === 'alert' }" data-testid="own-alert" @click="pick('alert')"><b>{{ own.summary.alert }}</b><span>近 {{ own.alert_days }} 天告警 ≥{{ own.alert_min }} 次</span></button>
          <button type="button" class="kc" :class="{ on: f === 'onboard' }" data-testid="own-onboard" @click="pick('onboard')"><b>{{ own.summary.to_onboard }}</b><span>這次要納管</span></button>
        </div>
        <p class="muted">磁碟資料日 {{ own.disk_day || '無資料' }}<InfoNote>列入條件：Level 3、而且「磁碟偏高（≥80%）」「近 {{ own.alert_days }} 天 WhatsUp 告警 ≥{{ own.alert_min }} 次（降噪後，跟 1.4 經常出事主機同一套算法）」「這次要納管」任一，再加上通知不到人——CIA 擁有者、保管者都對不到有信箱的人（跟硬碟通知同一套對應）。「建議派給」＝CIA 使用單位，沒有就擁有者。補登一律回 CIA，戰情室不直接改。</InfoNote></p>
        <V2Table :rows="ownRows" :cols="ownCols" prefix="P" empty="沒有待補負責人的主機" export-name="Level3負責人待補" />
      </template>

      <p v-else-if="!err[tab]" class="muted">載入中…</p>
    </template>
  </V2Page>
</template>

<style scoped>
.h1 { margin: 0; font-size: 22px; font-weight: 700; }
.h3 { display: flex; gap: 10px; align-items: center; margin: 18px 0 8px; font-size: 15px; }
.muted { color: var(--muted); font-size: 13px; }
.err { color: var(--bad); font-size: 13px; }
.lk { margin-left: 8px; color: var(--brand-dark); }
.todo { background: var(--card); border: 1px solid var(--border); border-left: 4px solid var(--warn); border-radius: 12px; padding: 8px 12px; margin: 0 0 10px; font-size: 14px; }
.todo .it { display: flex; gap: 10px; align-items: center; padding: 5px 0; border-top: 1px solid var(--line); }
.todo .sp { flex: 1; }
.pbtn { font-size: 13px; padding: 3px 12px; border-radius: 8px; border: 1px solid var(--border-strong); background: var(--card); color: var(--ink); text-decoration: none; }
.cards { display: flex; gap: 10px; flex-wrap: wrap; margin: 8px 0; }
.kc { font-family: inherit; display: flex; flex-direction: column; gap: 2px; min-width: 130px; padding: 8px 12px; border: 1px solid var(--border); border-radius: 10px; background: var(--card); color: var(--ink); cursor: pointer; text-align: left; }
.kc b { font-family: var(--disp); font-size: 20px; }
.kc span { font-size: 12px; color: var(--ink-aux); }
.kc.on { border-color: var(--brand); background: var(--mint); }

</style>
