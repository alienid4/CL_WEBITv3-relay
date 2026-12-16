<script setup lang="ts">
// G7 壞一台會倒什麼（2.102.0）：4.1 事件應變 › 影響範圍查詢 › 「SAN 設備」。選 SAN 交換器／VIOS／儲存節點／整台儲存（可加到多台＝同時壞），
// 列每台已盤點 AIX 會中斷／降級／資料不足／不受影響，與業務系統。判定在後端 san_impact（跟主機頁 SAN 路徑卡同一份路徑）。
// 網址帶 ?dev=（可多個）可分享；數字卡點了篩選（?v=）。只讀，不連任何設備。
const { apiFetch } = useApi()
const route = useRoute()
const router = useRouter()
const devs = ref<any>(null)
const err = ref('')
try { devs.value = await apiFetch<any>('/api/v2/san-impact/devices') } catch (e: any) { err.value = `SAN 設備清單載入失敗：${e?.data?.detail ?? e?.message ?? '未知錯誤'}` }
const picked = computed<string[]>(() => ([] as string[]).concat((route.query.dev as any) ?? []).filter(Boolean))
const add = ref('')
function setDev(list: string[]) { router.replace({ query: { ...route.query, dev: list.length ? list : undefined, v: undefined } }) }
watch(add, (k) => { if (k && !picked.value.includes(k)) setDev([...picked.value, k]); add.value = '' })
const groups = computed(() => {
  const g: Record<string, any[]> = {}
  for (const d of devs.value?.devices ?? []) (g[d.kind] ||= []).push(d)
  return g
})
const nameOf = (k: string) => (devs.value?.devices ?? []).find((d: any) => d.key === k)?.name ?? res.value?.down_names?.[k] ?? k.split(':').slice(1).join(':')
const kindOf = (k: string) => (devs.value?.devices ?? []).find((d: any) => d.key === k)?.kind ?? ''
const res = ref<any>(null)
const busy = ref(false)
// 只在選的設備真的變了才重算（點數字卡只改 ?v=，不重算整庫；審查第 9 點）
watch(() => picked.value.join('|'), async () => {
  const p = picked.value
  res.value = null
  if (!p.length) return
  busy.value = true
  try { res.value = await apiFetch<any>('/api/v2/san-impact', { query: { device: p } }); err.value = '' } catch (e: any) { err.value = `模擬失敗：${e?.data?.detail ?? e?.message ?? '未知錯誤'}` } finally { busy.value = false }
}, { immediate: true })
const V = ['中斷', '降級', '資料不足', '不受影響']
const TONE: Record<string, string> = { 中斷: 'bad', 'HA 接手': 'ha', 降級: 'warn', 資料不足: 'gray', 不受影響: '' }
const view = computed(() => (typeof route.query.v === 'string' && V.includes(route.query.v) ? route.query.v : ''))
const vTo = (v: string) => ({ query: { ...route.query, v: view.value === v ? undefined : v } })
const concl = computed(() => {
  const c = res.value?.count
  if (!c) return ''
  const sy = res.value.systems ?? []
  const nd = sy.filter((s: any) => s.verdict === '中斷').length, nh = sy.filter((s: any) => s.verdict === 'HA 接手').length
  return `中斷 ${c['中斷']} 台、降級 ${c['降級']} 台${c['資料不足'] ? `、另 ${c['資料不足']} 台沒資料` : ''}（共 ${res.value.total} 台 AIX）；業務系統中斷 ${nd} 套${nh ? `、靠 HA 接手 ${nh} 套（主機仍中斷，要處理）` : ''}`
})
// 項次在篩選前編好（篩選後同一台號碼不變；審查第 8 點）
const allRows = computed(() => (res.value?.hosts ?? []).slice()
  .sort((a: any, b: any) => V.indexOf(a.verdict) - V.indexOf(b.verdict) || String(a.hostname).localeCompare(String(b.hostname)))
  .map((r: any, i: number) => ({ ...r, __no: i + 1, sys: (r.api_ids ?? []).join('、') || '—',
    disk: r.worst_disk ? `${r.worst_disk}（${r.disks_hit}/${r.disks_total}）` : '—',
    now: (r.now_down ?? []).length ? `現在就斷：${r.now_down.join('、')}` : '' })))
const rows = computed(() => allRows.value.filter((r: any) => !view.value || r.verdict === view.value))
// 匯出檔名帶範圍，附變更單時看得到只算 AIX（審查第 10 點）
const expName = computed(() => `SAN設備壞掉的影響_${(picked.value.map(nameOf).join('+') || '').replace(/[\\/:*?"<>|（）() ]+/g, '_')}_只含已盤點AIX`)
const host = (r: any) => `/v2/machine/${encodeURIComponent(r.serial || r.ip || r.hostname)}?tab=hw&sec=san_path`
const { isAdmin } = useAuth()
const haProb = computed(() => (res.value?.ha_problems ?? []).length)
const sysRows = computed(() => (res.value?.systems ?? []).filter((s: any) => s.verdict !== '不受影響')
  .map((s: any, i: number) => ({ ...s, __no: i + 1, n: s.hosts.length, hostsTx: s.hosts.join('、') })))
const cols = [{ k: 'hostname', label: '主機', link: host }, { k: 'sys', label: '業務系統' }, { k: 'severity', label: '重要度' },
  { k: 'verdict', label: '判定' }, { k: 'why', label: '依據' }, { k: 'disk', label: '最差的碟（有狀況／全部）' }, { k: 'now', label: '現況異常' },
  { k: 'collected_at', label: '路徑收集時間', mono: true }]
const sysCols = [{ k: 'api_id', label: '代號', mono: true, link: (r: any) => `/v2/system/${encodeURIComponent(r.api_id)}` },
  { k: 'severity', label: '重要度' }, { k: 'verdict', label: '最差判定' }, { k: 'down_hosts', label: '主機中斷（台）', mono: true },
  { k: 'ha_note', label: 'HA' }, { k: 'n', label: '主機（台）', mono: true }, { k: 'hostsTx', label: '主機' }]
</script>

<template>
  <div class="si" data-testid="san-impact">
    <p v-if="err" class="err">{{ err }}</p>
    <template v-else-if="devs">
      <div class="pick">
        <b>SAN 設備</b>
        <span v-for="k in picked" :key="k" class="pchip">{{ kindOf(k) }} {{ nameOf(k) }}
          <button type="button" class="x" :aria-label="`移除 ${nameOf(k)}`" @click="setDev(picked.filter(x => x !== k))">×</button></span>
        <select v-model="add" class="sel" data-testid="san-impact-pick" :aria-label="picked.length ? '再加一台（同時壞）' : '選一台設備'">
          <option value="">{{ picked.length ? '＋ 再加一台（同時壞）' : '選一台設備…' }}</option>
          <optgroup v-for="(list, g) in groups" :key="g" :label="String(g)">
            <option v-for="d in list" :key="d.key" :value="d.key" :disabled="picked.includes(d.key)">{{ d.name }}（{{ d.hosts }} 台 AIX）</option>
          </optgroup>
        </select>
        <InfoNote>{{ devs.scope_note }}。判定看每顆 SAN 碟現在活著、且各段沒有異常的路徑：全斷＝中斷；還有路但交換器／VIOS／HBA／儲存節點只剩一個＝降級；
          剩下的路無法確認經不經過它＝資料不足。業務系統取底下主機最差的；主機中斷但登記的 HA 對方沒事＝「HA 接手」（對方降級寫「對方已無備援」），DR 要人工切換照舊算中斷，HA 對在 ⚙ 系統設定 › 資料 › HA 對。</InfoNote>
      </div>
      <p v-if="!devs.devices.length" class="muted">還沒有任何 AIX 的 SAN 路徑資料（共 {{ devs.aix_total }} 台 AIX）</p>
      <p v-else-if="!picked.length" class="muted">選一台設備，看它壞了會倒誰</p>
      <p v-else-if="busy" class="muted">計算中…</p>
      <template v-else-if="res">
        <p class="concl" data-testid="san-impact-concl">{{ concl }}<span class="scope">只算已盤點的 AIX</span></p>
        <div class="cards">
          <NuxtLink v-for="v in V" :key="v" class="kc" :class="[TONE[v], { on: view === v }]" :to="vTo(v)"><b>{{ res.count[v] }} 台</b><span>{{ v }}</span></NuxtLink>
        </div>
        <V2Table :rows="rows" :cols="cols" prefix="SI" row-key="machine_key" unit="台" :export-name="expName" empty="沒有符合的主機">
          <template #cell-verdict="{ row }"><span class="tg" :class="TONE[row.verdict]">{{ row.verdict }}</span></template>
        </V2Table>
        <h3 class="sub">受影響的業務系統 {{ sysRows.length }}</h3>
        <p v-if="haProb" class="err" data-testid="san-impact-ha-prob">{{ haProb }} 組 HA 對的主機已不在該系統或已退役，沒有採用<template v-if="isAdmin">（<NuxtLink to="/v2/settings?st=hapair">看 HA 對</NuxtLink>）</template><template v-else>（請管理員處理）</template></p>
        <V2Table :rows="sysRows" :cols="sysCols" prefix="SY" row-key="api_id" unit="套" :export-name="`${expName}_業務系統`" empty="沒有受影響的業務系統">
          <template #cell-verdict="{ row }"><span class="tg" :class="TONE[row.verdict]">{{ row.verdict }}</span></template>
        </V2Table>
      </template>
    </template>
  </div>
</template>

<style scoped>
.si { margin-top: 14px; display: flex; flex-direction: column; gap: 10px; }
.pick { display: flex; flex-wrap: wrap; gap: 8px; align-items: center; font-size: 13.5px; }
.sel { font-family: inherit; font-size: 13px; padding: 4px 8px; border: 1px solid var(--border-strong); border-radius: 8px; background: var(--card); color: var(--ink); max-width: 100%; }
.pchip { display: inline-flex; align-items: center; gap: 4px; background: var(--mint); border: 1px solid var(--brand); color: var(--brand-dark); border-radius: 999px; padding: 2px 4px 2px 10px; font-size: 13px; }
.x { border: none; background: none; cursor: pointer; color: var(--brand-dark); font-size: 15px; line-height: 1; padding: 0 4px; }
.concl { margin: 0; font-size: 15px; font-weight: 600; }
.scope { margin-left: 8px; font-size: 12px; font-weight: 400; padding: 1px 8px; border-radius: 10px; background: var(--sub); color: var(--ink-aux); }
.cards { display: flex; gap: 10px; flex-wrap: wrap; }
.kc { display: flex; flex-direction: column; min-width: 120px; padding: 10px 14px; border: 1px solid var(--border); border-radius: 12px; background: var(--card); color: var(--ink); text-decoration: none; }
.kc b { font-family: var(--disp); font-size: 20px; }
.kc span { font-size: 12.5px; color: var(--ink-aux); }
.kc.on { border-color: var(--brand); background: var(--mint); }
.kc.bad b { color: var(--bad); } .kc.warn b { color: var(--warn-text); } .kc.gray b { color: var(--muted); }
.tg { padding: 1px 8px; border-radius: 10px; font-size: 12px; background: var(--good-soft); color: var(--good); }
.tg.bad { background: var(--bad-soft); color: var(--bad); } .tg.ha { background: var(--bad-soft); color: var(--warn-text); border: 1px dashed var(--bad); } .tg.warn { background: var(--warn-soft); color: var(--warn-text); } .tg.gray { background: var(--sub); color: var(--muted); }
.sub { margin: 8px 0 0; font-size: 15px; }
.muted { color: var(--muted); font-size: 13px; margin: 0; }
.err { color: var(--bad); }
</style>
