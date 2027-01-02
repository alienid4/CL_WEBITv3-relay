<script setup lang="ts">
// 7.2 帳號盤點（2.x 第二批）：共用盤點流程（V2InventoryFlow，任務＝凍結當下已收集的主機帳號＋與上一次比較）
// ＋「特權帳號」頁籤（2.007.52，舊版特權帳號清單翻新：sudo／UID 0／標準管理帳號，跟帳號儀表板「特權帳號」卡同一個條件）
// ＋「稽核發現」頁籤（帳號規則檢核結果，依規則彙總；逐筆處理仍在舊版帳號稽核頁）。
// 收集身分與排除清單日後移到 ⚙ 系統設定，目前連到現行位置。
definePageMeta({ layout: 'v2' })
import { emptyProps, collectEntry, type CovStatus, type EmptyOpts } from '~/utils/coverageGate'
// W-U102C：涵蓋台數（已收 N 台／應收 M 台）由 InventoryFlow 放在每個頁籤主表上方；空表分「沒收到／沒有符合／已收 N 台，沒有…／讀取失敗」
const { canSee } = useNavVisibility()
const ep = (cov: CovStatus | null | undefined, o: EmptyOpts) => emptyProps(cov, { ...o, to: collectEntry(canSee) })
const { isViewer, canWrite } = useAuth()    // Q91：只能看的帳號不顯示寫入按鈕（後端另外擋，這裡只是別讓人白按）
const { apiFetch } = useApi()
const apiBase = ((useRuntimeConfig().public as any).apiBase || '') as string
// 驗收 C2：頁籤最多 6 個——合規矩陣收進「紀錄與報告」、收集身分（設定／診斷類）收進頁籤列下方的「更多」；網址 ?tab=matrix／?tab=identity 照舊
const EXTRA = [{ k: 'priv', label: '特權帳號' }, { k: 'findings', label: '稽核發現' }]
const RECORDS = [{ k: 'matrix', label: '合規矩陣' }]
const MORE = [{ k: 'identity', label: '收集身分' }]
// 收集身分設定（2.007.59 起；V14 2.048.14 改 V2 原生 V2AccountOps：收集身分、排除清單、診斷、立即收集；功能與 API 不變）
const fd = ref<any>(null)
const fdErr = ref('')
async function loadFindings() {
  if (fd.value) return
  try { fd.value = await apiFetch<any>('/api/accounts/findings') } catch (e: any) { fdErr.value = `稽核發現載入失敗：${e?.data?.detail ?? e?.message ?? '未知錯誤'}` }
}
// 頁首「收集狀態」（H8）：上次收集有幾台收不到資料、幾台只收到一半，每天該知道的事，不再埋在「收集身分」頁籤。
// 用詞（W-U140-1，同一頁同一個詞只對一個數字）：「收集失敗」只留給下面涵蓋台數那一排（每台機器目前的狀態，V2Coverage／data_coverage）；
// 這裡數的是「上次收集那一輪」（account_collect_runs 最後一筆成功跑完的）的結果，所以寫「上次收集…收不到資料」，不寫「收集失敗」；
// 單位也不同：收集那一輪的目標是「已納管、試連成功的不重複位址」（account_inventory._targets，同一個 IP 只收一次；一個位址可能對到多台資產登記），涵蓋台數是「台」，所以這裡寫「個位址」；
// 「盤點」只用在盤點任務（凍結快照），收集作業一律寫「收集」。
// 同一支 GET /api/accounts/findings 的 summary（跟收集身分頁籤同一份數字）；點了下鑽到收集身分頁籤的說明。
// 0 台＝真的收集正常；讀不到／沒盤點過／沒權限各自講清楚，不當成 0 或「沒事」。
// 驗收 A3：這些資料只在瀏覽器抓。伺服器端也抓的話，若剛好在輸出前抓完，伺服器畫出「收集失敗 N 台」、瀏覽器 hydration 時還是「載入中」→ mismatch
onMounted(() => watch(canWrite, (v) => { if (v) { loadFindings(); loadOff() } }, { immediate: true }))
const sm = computed(() => fd.value?.summary ?? null)
const collectState = computed(() => {
  if (!canWrite.value) return { k: 'viewer', text: '收集狀態限一般帳號以上' }
  if (fdErr.value) return { k: 'err', text: '收集狀態未取得' }
  if (!fd.value) return { k: 'load', text: '收集狀態載入中…' }
  if (!sm.value || sm.value.has_data === false) return { k: 'none', text: '尚未完成過盤點' }
  return { k: 'ok', text: '' }
})
// API 只給台數、沒有逐台清單，所以下鑽＝收集身分頁籤裡的原因與補齊方式
const failedN = computed(() => Number(sm.value?.failed_count) || 0)
const halfN = computed(() => Number(sm.value?.hosts_needing_root) || 0)
// U204 連不到：試連失敗但以前收成功過，稽核數字繼續用上一次的結果；卡片數＝下鑽清單列數（後端同一份）。網址 ?unreach=1 展開清單
const unreachN = computed(() => Number(sm.value?.unreachable_machines) || 0)
const unreachOpen = computed(() => route.query.unreach === '1')
const unreachRows = computed(() => (fd.value?.unreachable ?? []).map((x: any, i: number) => ({ ...x, __no: i + 1 })))
// 「已離職但主機還有帳號」（H17）：AD 名單停用、主機上還有帳號的稽核發現。原本只在資料匯入／AD 頁看得到，搬到這裡當「要你處理」。
// 同一支 GET /api/ad/disabled-with-account（資料匯入頁的「離職仍有帳號」也讀它）；讀不到不當 0。
const off = ref<any[] | null>(null)
const offErr = ref('')
async function loadOff() {
  if (off.value || offErr.value) return
  try { off.value = ((await apiFetch<any>('/api/ad/disabled-with-account')).items ?? []).map((a: any, i: number) => ({ ...a, __no: i + 1 })) }
  catch (e: any) { offErr.value = `離職帳號清單載入失敗：${e?.data?.detail ?? e?.message ?? '未知錯誤'}` }
}
const offOpen = computed(() => route.query.off === '1')
const byRule = computed(() => {
  const m: Record<string, any> = {}
  for (const x of fd.value?.items ?? []) {
    const r = (m[x.rule_id] ||= { rule_id: x.rule_id, label: x.label, severity: x.severity, total: 0, open: 0, hosts: new Set() })
    r.total++
    if (x.status === 'open') r.open++
    r.hosts.add(x.ip)
  }
  return Object.values(m).map((r: any) => ({ ...r, hosts: r.hosts.size })).sort((a: any, b: any) => String(a.rule_id).localeCompare(String(b.rule_id)))
})
const route = useRoute()
const pv = ref<any>(null)
const pvErr = ref('')
async function loadPriv() {
  if (pv.value) return
  try { pv.value = await apiFetch<any>('/api/accounts', { query: { privileged: true } }) } catch (e: any) { pvErr.value = `特權帳號載入失敗：${e?.data?.detail ?? e?.message ?? '未知錯誤'}` }
}
const YN = (v: any) => (v ? '是' : '否')
const pvRows = computed(() => (pv.value?.items ?? []).map((a: any, i: number) => ({ ...a, __no: i + 1, sudo: a.is_sudoer ? (a.sudo_nopasswd ? '是 免密碼' : '是') : '否', login: YN(a.can_login),
  lastlog: (a.last_login || '').replace(/\s+/g, ' ').slice(0, 60), seen: String(a.last_seen || '').slice(0, 16) })))
const pvHosts = computed(() => new Set((pv.value?.items ?? []).map((a: any) => a.ip)).size)
// 合規矩陣（2.011.x）：有自己的儀表板／合規表／稽核發現／帳號清單分頁（用 ?tab=），所以獨立一頁 /v2/inventory/matrix，這個頁籤只是入口
onMounted(() => watch(() => route.query.tab, t => { if (t === 'findings') { loadFindings(); loadOff() } if (t === 'priv') loadPriv(); if (t === 'matrix') navigateTo({ path: '/v2/inventory/matrix', query: { tab: 'matrix' } }, { replace: true }) }, { immediate: true }))
// 要你處理（驗收 D1）：收集失敗／只收到一半／已離職仍有帳號／稽核發現待處理，每件一顆按鈕直達；讀不到的不列（不當成 0）
const openN = computed(() => (fd.value?.items ?? []).filter((x: any) => x.status === 'open').length)
const todos = computed(() => {
  const t: { text: string; label: string; to: any }[] = []
  if (collectState.value.k === 'ok') {
    if (failedN.value) t.push({ text: `上次收集有 ${failedN.value} 個位址收不到資料`, label: '看原因', to: { query: { tab: 'identity', st: 'failed' } } })
    if (unreachN.value) t.push({ text: `連不到 ${unreachN.value} 台`, label: '看清單', to: { query: { tab: 'findings', unreach: '1' } } })
    if (halfN.value) t.push({ text: `上次收集有 ${halfN.value} 個位址權限不足、只收到一半`, label: '看原因', to: { query: { tab: 'identity', st: 'half' } } })
    if (openN.value) t.push({ text: `稽核發現待處理 ${openN.value} 筆`, label: '去處理', to: { query: { tab: 'findings' } } })
  }
  if (off.value?.length) t.push({ text: `已離職（AD 停用）但主機還有帳號 ${off.value.length} 個`, label: '看清單', to: { query: { tab: 'findings', off: '1' } } })
  return t
})
// ===== 逐筆處理（2.007.54，舊版帳號稽核頁「逐筆處理」翻新）：點規則的筆數看明細，勾選後一次設處置（待處理／已確認／核准例外／已修復）=====
const { guardedFetch } = useGuardedFetch()
const { showToast } = useToast()
const DISP: Record<string, string> = { open: '待處理', ack: '已確認', exception: '核准例外', fixed: '已修復' }
const rule = computed(() => String(route.query.rule || ''))
const onlyOpen = computed(() => route.query.st === 'open')
const detail = computed(() => (fd.value?.items ?? []).filter((x: any) => x.rule_id === rule.value && (!onlyOpen.value || x.status === 'open'))
  .map((x: any, i: number) => ({ ...x, __no: i + 1, rk: `${x.ip}|${x.username}|${x.rule_id}`, host: x.hostname || x.ip, st: x.exempt_expired ? '待處理・例外已過期' : (DISP[x.status] ?? x.status), until: x.exempt_until || '' })))
const picked = ref<Record<string, boolean>>({})
const pickedItems = computed(() => detail.value.filter((r: any) => picked.value[r.rk]))
const dStatus = ref('ack')
const dNote = ref('')
const dUntil = ref('')
const dFixedAt = ref('')
const dVerifiedAt = ref('')
const dVerifyDue = ref('')
const dRefUrl = ref('')
const dBusy = ref(false)
watch(rule, () => { picked.value = {} })
// 沒輸入的欄位就不送（後端「沒帶＝保留原值」）：批次改狀態不會把既有的修復時間／來源連結洗掉
function extraDisp() {
  const o: Record<string, string> = {}
  if (dStatus.value === 'fixed') {
    if (dFixedAt.value) o.fixed_at = dFixedAt.value
    if (dVerifiedAt.value) o.verified_at = dVerifiedAt.value
    if (dVerifyDue.value) o.verify_due = dVerifyDue.value
  }
  if (dRefUrl.value.trim()) o.ref_url = dRefUrl.value.trim()
  return o
}
async function applyDisp() {
  const items = pickedItems.value
  if (!items.length) { showToast('請先勾選要處置的發現', 'warn'); return }
  if (dStatus.value === 'exception' && (!dNote.value.trim() || !dUntil.value)) { showToast('核准例外要寫理由並選到期日', 'warn'); return }
  if (dRefUrl.value.trim() && !/^https?:\/\/\S+$/i.test(dRefUrl.value.trim())) { showToast('來源連結只接受 http:// 或 https:// 開頭的網址', 'warn'); return }
  if (!window.confirm(`把勾選的 ${items.length} 筆設為「${DISP[dStatus.value]}」？`)) return
  dBusy.value = true
  let ok = 0
  const bad: string[] = []
  for (const r of items) {
    try {
      await guardedFetch('/api/accounts/findings/disposition', { method: 'PUT', body: { ip: r.ip, username: r.username, rule_id: r.rule_id, status: dStatus.value, note: dNote.value.trim() || null, exempt_until: dStatus.value === 'exception' ? dUntil.value : null, ...extraDisp() } })
      ok++
    } catch (e: any) { bad.push(`${r.ip} ${r.username}：${e?.data?.detail ?? e?.message ?? '失敗'}`) }
  }
  showToast(bad.length ? `完成 ${ok} 筆、失敗 ${bad.length} 筆（${bad[0]}）` : `已處置 ${ok} 筆`, bad.length ? 'warn' : 'success')
  picked.value = {}
  fd.value = null
  await loadFindings()
  dBusy.value = false
}
</script>

<template>
  <V2InventoryFlow kind="account" no="7.2" title="帳號盤點" item-label="帳號" :extra-tabs="EXTRA" :record-tabs="RECORDS" :more-tabs="MORE" :todos="todos">
    <template #aside>
      <span class="cs" data-testid="collect-state">
        <template v-if="collectState.k === 'ok'">
          <span class="sm" data-testid="cs-run">涵蓋 {{ sm.covered_machines }}／{{ sm.target_machines }} 台・最舊 {{ String(sm.covered_from || '').slice(0, 10) || '—' }}</span>
          <span v-if="unreachN" class="sm">・</span>
          <NuxtLink v-if="unreachN" class="cc bad" :to="{ query: { tab: 'findings', unreach: '1' } }" data-testid="cs-unreach">連不到 <b>{{ unreachN }}</b> 台</NuxtLink>
          <span class="sm" data-testid="cs-last">｜上次收集：</span>
          <NuxtLink class="cc" :class="failedN ? 'bad' : 'good'" :to="{ query: { tab: 'identity', st: 'failed' } }" data-testid="cs-failed">收不到資料 <b>{{ failedN }}</b> 個位址</NuxtLink>
          <NuxtLink class="cc" :class="halfN ? 'warn' : 'good'" :to="{ query: { tab: 'identity', st: 'half' } }" data-testid="cs-half">權限不足只收到一半 <b>{{ halfN }}</b> 個位址</NuxtLink>
        </template>
        <span v-else class="sm" data-testid="cs-text">{{ collectState.text }}</span>
      </span>
    </template>
    <template #extra="{ tab, cov }">
      <template v-if="tab === 'priv'">
        <p v-if="pvErr" class="err">{{ pvErr }}</p>
        <p v-else-if="!pv" class="muted">載入中…</p>
        <template v-else>
          <div class="bar"><span class="muted">特權帳號 <template v-if="cov?.k === 'none'"><b>沒收到</b></template><template v-else><b>{{ pv.items.length.toLocaleString() }}</b> 個・{{ pvHosts }} 台主機有帳號資料</template></span>
            <InfoNote>特權＝有 sudo 權限、UID 0 或標準管理帳號。這裡數的是「收集過帳號資料」的主機，含資料已過期、或最近一次沒收到而留著舊資料的；跟上方「已收」（只算資料在門檻內的）是兩個口徑，每列最右的「資料時間」是那筆帳號最後一次收到的時間。點主機看那台主機。</InfoNote></div>
          <V2Table :rows="pvRows" prefix="P" :max="200" v-bind="ep(cov, { what: '特權帳號' })"
                   :cols="[{ k: 'ip', label: '主機', mono: true }, { k: 'username', label: '帳號' }, { k: 'sudo', label: 'sudo' }, { k: 'priv_groups', label: '特權群組' }, { k: 'login', label: '可登入' }, { k: 'pw_status', label: '密碼狀態' }, { k: 'lastlog', label: '最後登入' }, { k: 'seen', label: '資料時間', mono: true }]"
                   :export-cols="[{ k: 'uid', label: 'UID' }, { k: 'pw_last_change', label: '密碼最後變更' }, { k: 'os_family', label: '作業系統' }]">
            <template #cell-ip="{ row }"><NuxtLink v-if="row.asset_serial" :to="`/v2/machine/${encodeURIComponent(row.asset_serial)}`"><b>{{ row.ip }}</b></NuxtLink><b v-else>{{ row.ip }}</b><div v-if="row.os_family" class="sm">{{ row.os_family }}</div></template>
            <template #cell-username="{ row }"><b>{{ row.username }}</b><div class="sm">UID {{ row.uid ?? '—' }}</div></template>
            <template #cell-sudo="{ row }">{{ row.is_sudoer ? '是' : '否' }}<span v-if="row.is_sudoer && row.sudo_nopasswd" class="tg bad">免密碼</span></template>
            <template #cell-pw_status="{ row }">{{ row.pw_status || '—' }}<div v-if="row.pw_last_change" class="sm">{{ row.pw_last_change }} 改過</div></template>
          </V2Table>
        </template>
      </template>
      <ClientOnly v-else-if="tab === 'identity'"><V2AccountOps /></ClientOnly>
      <p v-else-if="tab === 'matrix'" class="muted">開啟中… <NuxtLink to="/v2/inventory/matrix?tab=matrix">帳號合規矩陣</NuxtLink></p>
      <template v-else-if="tab === 'findings'">
        <p v-if="fdErr" class="err">{{ fdErr }}</p>
        <p v-else-if="!fd" class="muted">載入中…</p>
        <template v-else>
          <div class="bar">
            <span class="muted">{{ cov?.k === 'none' ? '發現 沒收到' : `共 ${fd.items.length} 筆發現、${byRule.length} 條規則` }}</span>
            <a class="btn2" :href="`${apiBase}/api/accounts/findings/export`">匯出稽核發現</a>
            <a class="btn2" :href="`${apiBase}/api/accounts/export?fmt=standard`">匯出帳號盤點表</a>
            <InfoNote>匯出稽核發現含處置狀態與覆核紀錄；帳號盤點表為公司現行 18 欄格式。</InfoNote>
          </div>
          <div v-if="!rule" class="todo" data-testid="off-todo"><b>要你處理</b>
            <div class="it">
              <span v-if="offErr" class="err sp">{{ offErr }}</span>
              <span v-else-if="!off" class="muted sp">離職帳號清單載入中…</span>
              <template v-else>
                <span class="sp">已離職（AD 停用）但主機還有帳號 <b :class="{ bad: off.length }">{{ off.length }}</b> 個
                  <InfoNote>AD 人員名單已停用的人，在主機上還留著帳號；這是稽核發現。名單來源在 ⚙ 資料匯入 → AD 人員名單。</InfoNote></span>
                <NuxtLink v-if="off.length" class="btn2" :to="{ query: { tab: 'findings', off: offOpen ? undefined : '1' } }">{{ offOpen ? '收起' : '看清單' }}</NuxtLink>
              </template>
            </div>
            <V2Table v-if="offOpen && off?.length" :rows="off" prefix="L" unit="個帳號" export-name="已離職但主機還有帳號"
                     :cols="[{ k: 'ip', label: 'IP', mono: true }, { k: 'username', label: '帳號' }, { k: 'employee_id', label: '員編', mono: true }, { k: 'display_name', label: '姓名' }, { k: 'dept_name', label: '部門' }]" />
          </div>
          <div v-if="!rule && unreachOpen" data-testid="unreach-list">
            <div class="bar"><b>連不到 {{ unreachN }} 台</b><NuxtLink :to="{ query: { tab: 'findings' } }">收起</NuxtLink>
              <InfoNote>狀態：連不到。最近一次收不到（含連得上但收不到資料的主機）、以前成功收過帳號的主機：稽核數字繼續用上一次成功的結果。人工排除、退役、VMware、取消納管的主機不算。</InfoNote></div>
            <V2Table :rows="unreachRows" prefix="N" row-key="key" unit="台" export-name="帳號盤點_連不到" empty="沒有連不到的主機"
                     :cols="[{ k: 'hostname', label: '主機', link: (r: any) => (r.asset_serial ? `/v2/machine/${encodeURIComponent(r.asset_serial)}` : null), text: (r: any) => r.hostname || r.ip }, { k: 'ips', label: 'IP', mono: true }, { k: 'state', label: '狀態' }, { k: 'findings_high', label: '高風險不合規', mono: true }, { k: 'findings', label: '稽核發現', mono: true }, { k: 'last_ok_at', label: '最後成功收集', mono: true }, { k: 'last_fail_at', label: '最後失敗時間', mono: true }, { k: 'reason', label: '依據' }]" />
          </div>
          <template v-if="rule">
            <div class="bar"><NuxtLink :to="{ query: { tab: 'findings' } }">‹ 回規則清單</NuxtLink><b>{{ rule }}　{{ detail[0]?.label || '' }}</b><span class="muted">{{ detail.length }} 筆{{ onlyOpen ? '・只看待處理' : '' }}</span></div>
            <form v-if="!isViewer" class="disp" @submit.prevent="applyDisp">
              <span>勾選 <b>{{ pickedItems.length }}</b> 筆，設為</span>
              <select v-model="dStatus" aria-label="處置狀態"><option v-for="(l, k) in DISP" :key="k" :value="k">{{ l }}</option></select>
              <input v-model="dNote" class="dnote" placeholder="備註／理由（核准例外必填）" aria-label="備註">
              <input v-if="dStatus === 'exception'" v-model="dUntil" type="date" aria-label="例外到期日">
              <template v-if="dStatus === 'fixed'">
                <label class="dl">實際修復 <input v-model="dFixedAt" type="datetime-local" aria-label="實際修復時間"></label>
                <label class="dl">複驗成功 <input v-model="dVerifiedAt" type="datetime-local" aria-label="複驗成功時間"></label>
                <label class="dl">複驗期限 <input v-model="dVerifyDue" type="date" aria-label="複驗期限"></label>
              </template>
              <input v-model="dRefUrl" class="dnote" maxlength="500" placeholder="來源連結（工單／變更單，選填）" aria-label="來源連結">
              <button type="submit" class="btn2 on" :disabled="dBusy || !pickedItems.length">{{ dBusy ? '處置中…' : '套用' }}</button>
              <InfoNote>處置狀態跨次盤點保留，並記錄是誰、何時決定的。核准例外要有理由與到期日，到期後會回到待處理。「已修復」可另填實際修復時間、複驗成功時間、複驗期限（都可留空，系統不會自動設期限；複驗期限由你自己定）。來源連結只收 http／https，系統不會去開它，表格以純文字顯示；留空＝不動原有的修復時間與連結（備註仍會覆蓋）。改成「待處理／已確認／核准例外」時，該筆原有的實際修復、複驗成功、複驗期限會清掉（它已不是已修復）；來源連結保留。「已確認」＝知道了、之後處理；「已修復」＝這筆已經處理掉。</InfoNote>
            </form>
            <V2Table v-model:selected="picked" :rows="detail" prefix="F" row-key="rk" selectable :max="200" v-bind="ep(cov, { what: '發現', hasBase: fd.items.length > 0, queried: true })"
                     :cols="[{ k: 'host', label: '主機', link: (r: any) => (r.asset_serial ? `/v2/machine/${encodeURIComponent(r.asset_serial)}` : null) }, { k: 'ip', label: 'IP', mono: true }, { k: 'username', label: '帳號' }, { k: 'severity', label: '嚴重度' }, { k: 'detail', label: '細節' }, { k: 'st', label: '處置' }, { k: 'collect_state', label: '收集狀態' }, { k: 'until', label: '例外到期', mono: true }, { k: 'fixed_at', label: '實際修復', mono: true }, { k: 'verified_at', label: '複驗成功', mono: true }, { k: 'verify_due', label: '複驗期限', mono: true }, { k: 'ref_url', label: '來源連結' }, { k: 'disp_note', label: '備註' }, { k: 'decided_by', label: '決定人' }]" />
          </template>
          <V2Table v-else :rows="byRule" prefix="R" v-bind="ep(cov, { what: '稽核發現' })"
                   :cols="[{ k: 'rule_id', label: '規則', mono: true }, { k: 'label', label: '說明' }, { k: 'severity', label: '嚴重度' }, { k: 'total', label: '發現', mono: true, link: (r: any) => `/v2/inventory/account?tab=findings&rule=${encodeURIComponent(r.rule_id)}` }, { k: 'open', label: '待處理', mono: true, link: (r: any) => (r.open ? `/v2/inventory/account?tab=findings&rule=${encodeURIComponent(r.rule_id)}&st=open` : null) }, { k: 'hosts', label: '主機數', mono: true }]" />
        </template>
      </template>
    </template>
  </V2InventoryFlow>
</template>

<style scoped>
.cs { display: inline-flex; gap: 8px; align-items: center; flex-wrap: wrap; margin-left: 8px; }
.cc { font-size: 13px; padding: 2px 12px; border-radius: 14px; border: 1px solid var(--border-strong); background: var(--card); color: var(--ink); text-decoration: none; }
.cc b { font-family: var(--disp); }
.cc.bad { background: var(--bad-soft); border-color: var(--bad); color: var(--bad); }
.cc.warn { background: var(--warn-soft); border-color: var(--warn); color: var(--warn-text); }
.cc.good { color: var(--ink-aux); }
.todo { background: var(--card); border: 1px solid var(--border); border-left: 4px solid var(--warn); border-radius: 12px; padding: 8px 12px; margin: 0 0 10px; font-size: 14px; }
.todo .it { display: flex; gap: 10px; align-items: center; padding: 5px 0; }
.todo .sp { flex: 1; }
b.bad { color: var(--bad); }
.dl { display: inline-flex; gap: 4px; align-items: center; }
.disp { display: flex; gap: 8px; align-items: center; flex-wrap: wrap; margin-bottom: 8px; font-size: 13px; padding: 8px 10px; border: 1px solid var(--border); border-radius: 8px; background: var(--sub); }
.dnote { font-family: inherit; font-size: 13px; padding: 4px 8px; border: 1px solid var(--border-strong); border-radius: 6px; width: 260px; }
.btn2.on { background: var(--brand); border-color: var(--brand); color: var(--type-on); }
.muted { color: var(--muted); font-size: 13px; }
.sm { color: var(--ink-aux); font-size: 12px; }
.tg { display: inline-block; margin-left: 6px; padding: 0 8px; border-radius: 10px; font-size: 12px; }
.tg.bad { background: var(--bad-soft); color: var(--bad); }
.err { color: var(--bad); }
.bar { display: flex; gap: 8px; align-items: center; flex-wrap: wrap; margin-bottom: 8px; font-size: 13px; }
.btn2 { border: 1px solid var(--border-strong); background: var(--card); color: var(--ink); border-radius: 8px; padding: 4px 12px; font-size: 13px; text-decoration: none; }
</style>
