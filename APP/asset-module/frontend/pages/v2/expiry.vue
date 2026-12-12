<script setup lang="ts">
// 1.6 到期預警（戰情室預防中心第 4 線，2026-12-04）：EOS（作業系統／硬體）、憑證、保固／維護合約三種到期合成一張表，依剩餘天數排。
// 資料：/api/expiry（expiry_watch.py，重用 8.3 EOS、7.5 憑證、1.3 保固合約的同一份計算；只讀）。
// 三層：① 這頁只放結論、要你處理、可點的數字卡、主表、點一列看依據；② 門檻在 ⚙ 系統設定 › 通知設定 › 到期預警；
// ③ 沒有診斷內容。數字卡＝主表同一份 rows 過濾（加總＝下鑽）；項次以剩餘天數排序固定（後端編 __no）。
// 本頁不寄任何通知（新通知預設關閉＝沒有寄送功能）。
definePageMeta({ layout: 'v2' })
const route = useRoute()
const router = useRouter()
const { apiFetch } = useApi()
const errMsg = (e: any) => { const d = e?.data?.detail; return typeof d === 'string' ? d : d?.message ?? e?.message ?? '未知錯誤' }
const TABS = computed(() => [
  { k: 'list', label: `到期清單${data.value ? ` ${data.value.tiles.total}` : ''}` },
  { k: 'missing', label: `缺到期日${data.value ? ` ${data.value.tiles.missing}` : ''}` },
])
const tab = computed({
  get: () => (route.query.tab === 'missing' ? 'missing' : 'list'),
  set: (v: string) => router.replace({ query: { ...route.query, tab: v, sel: undefined } }),
})
const data = ref<any>(null)
const err = ref('')
async function load() {
  try { data.value = await apiFetch<any>('/api/expiry'); err.value = '' } catch (e: any) { err.value = `讀取失敗：${errMsg(e)}` }
}
onMounted(load)

// 篩選（網址可分享）：kind＝eos|cert|contract、light＝expired|red|yellow、owner=none＝沒有負責人
const fKind = computed(() => String(route.query.kind || ''))
const fLight = computed(() => String(route.query.light || ''))
const fOwner = computed(() => String(route.query.owner || ''))
function setF(k: string, v: string) { router.replace({ query: { ...route.query, tab: 'list', [k]: route.query[k] === v ? undefined : v, sel: undefined } }) }
const rows = computed<any[]>(() => (data.value?.rows ?? []).filter((r: any) =>
  (!fKind.value || r.kind === fKind.value) && (!fLight.value || r.light === fLight.value) && (fOwner.value !== 'none' || !r.owner)))
const missRows = computed<any[]>(() => (data.value?.missing ?? []).filter((r: any) => !fKind.value || r.kind === fKind.value))

const t = computed(() => data.value?.tiles)
const concl = computed(() => {
  const x = t.value
  if (!x) return ''
  return `已過期 ${x.by_light.expired}・紅燈 ${x.by_light.red}・黃燈 ${x.by_light.yellow}（EOS ${x.by_kind.eos}、憑證 ${x.by_kind.cert}、保固合約 ${x.by_kind.contract}）`
})
const todo = computed(() => {
  const x = t.value
  if (!x) return []
  const out: { k: string; text: string; to: any }[] = []
  if (x.by_light.expired) out.push({ k: 'exp', text: `${x.by_light.expired} 筆已過期`, to: { query: { tab: 'list', light: 'expired' } } })
  if (x.by_light.red) out.push({ k: 'red', text: `${x.by_light.red} 筆紅燈`, to: { query: { tab: 'list', light: 'red' } } })
  if (x.no_owner) out.push({ k: 'own', text: `${x.no_owner} 筆沒有負責人`, to: { query: { tab: 'list', owner: 'none' } } })
  if (x.missing) out.push({ k: 'miss', text: `${x.missing} 筆缺到期日`, to: { query: { tab: 'missing' } } })
  return out
})
const LIGHT_CARDS = [{ k: 'expired', label: '已過期', tone: 'bad' }, { k: 'red', label: '紅燈', tone: 'bad' }, { k: 'yellow', label: '黃燈', tone: 'warn' }]
const KIND_CARDS = [{ k: 'eos', label: '停止支援（EOS）' }, { k: 'cert', label: '憑證到期' }, { k: 'contract', label: '保固／維護合約' }]

const toneOf = (r: any) => (r.light === 'yellow' ? 'none' : 'bad')
const daysText = (r: any) => (r.days_left < 0 ? `過期 ${-r.days_left} 天` : `${r.days_left} 天`)
const cols = [
  { k: 'light_label', label: '燈號', tone: toneOf },
  { k: 'days_left', label: '剩餘', mono: true, text: daysText },
  { k: 'due', label: '到期日', mono: true },
  { k: 'kind_label', label: '類別' },
  { k: 'item', label: '項目' },
  { k: 'target', label: '對象', link: (r: any) => r.link },
  { k: 'owner', label: '負責人', text: (r: any) => r.owner || '未登記' },
]
const exportCols = [
  { k: 'stage', label: '階段' }, { k: 'sub', label: '細類' }, { k: 'ip', label: 'IP' }, { k: 'systems', label: '業務系統／申請單位' },
  { k: 'owner_source', label: '負責人來源' }, { k: 'basis', label: '依據' },
]
const missCols = [
  { k: 'kind_label', label: '類別' },
  { k: 'target', label: '對象', link: (r: any) => r.link },
  { k: 'item', label: '項目' },
  { k: 'why', label: '缺什麼' },
  { k: 'owner', label: '負責人', text: (r: any) => r.owner || '未登記' },
]
// 點一列看依據：用網址 ?sel=<key>，可分享
const sel = computed(() => (data.value?.rows ?? []).find((r: any) => r.key === route.query.sel) || null)
function pick(r: any) { router.replace({ query: { ...route.query, sel: r.key } }) }
const fixTo = (kind: string) => (kind === 'cert' ? '/v2/certs' : '/v2/settings?st=contacts&tab=import')
</script>

<template>
  <V2Page v-model="tab" :tabs="TABS" width="wide">
    <template #title><h1 class="h1">1.6 到期預警</h1></template>
    <template #conclusion>
      <span v-if="data" data-testid="expiry-concl">{{ concl }}</span>
      <span v-else-if="!err" class="muted">載入中…</span>
      <InfoNote>
        EOS 只算官方公告且已確認的日期（同 8.3）；憑證只算啟用中的（同 7.5）；保固合約只算帳內現役實體機（同 1.3，VM 看所在的實體機）。
        燈號門檻：EOS {{ data?.settings?.eos?.yellow }}／{{ data?.settings?.eos?.red }} 天；憑證提醒 {{ data?.settings?.cert?.remind?.join('、') }} 天、{{ data?.settings?.cert?.red }} 天內紅燈；
        保固合約 {{ data?.settings?.contract?.yellow }}／{{ data?.settings?.contract?.red }} 天。
      </InfoNote>
    </template>
    <template #actions>
      <NuxtLink class="pbtn" to="/v2/settings?st=notify&sub=expiry">⚙ 設定</NuxtLink>
    </template>
    <template #tab>
      <p v-if="err" class="err">{{ err }} <button type="button" class="pbtn" @click="load">重試</button></p>
      <p v-for="w in data?.warnings ?? []" :key="w" class="err">{{ w }}</p>
      <template v-if="data">
        <div class="todo" data-testid="expiry-todo"><b>要你處理<template v-if="todo.length">（{{ todo.length }} 件）</template></b>
          <div v-for="x in todo" :key="x.k" class="it"><span class="sp">{{ x.text }}</span><NuxtLink class="pbtn" :to="x.to">查看</NuxtLink></div>
          <div v-if="!todo.length" class="it muted">沒有要你處理的事</div>
        </div>
        <div class="cards" data-testid="expiry-cards">
          <button v-for="c in LIGHT_CARDS" :key="c.k" type="button" class="kc" :class="[c.tone, { on: fLight === c.k }]" @click="setF('light', c.k)">
            <b>{{ t.by_light[c.k] }}</b><span>{{ c.label }}</span></button>
          <button v-for="c in KIND_CARDS" :key="c.k" type="button" class="kc" :class="{ on: fKind === c.k }" @click="setF('kind', c.k)">
            <b>{{ t.by_kind[c.k] }}</b><span>{{ c.label }}</span></button>
        </div>
        <template v-if="tab === 'list'">
          <p v-if="fKind || fLight || fOwner" class="muted">已篩選 {{ rows.length }} 筆 <NuxtLink :to="{ query: { tab: 'list' } }">清除篩選</NuxtLink></p>
          <V2Table :rows="rows" :cols="cols" :export-cols="exportCols" prefix="E" row-key="key" unit="筆"
                   empty="門檻內沒有要到期的項目" data-testid="expiry-table">
            <template #cell-item="{ row }"><a href="#" class="lk" @click.prevent="pick(row)">{{ row.item || '—' }}</a></template>
          </V2Table>
          <div v-if="sel" class="pv" data-testid="expiry-basis">
            <div class="bar"><b class="sp">E{{ sel.__no }}　{{ sel.kind_label }}・{{ sel.item }}</b>
              <NuxtLink class="pbtn" :to="{ query: { ...route.query, sel: undefined } }">關閉</NuxtLink></div>
            <dl class="kv">
              <dt>對象</dt><dd><NuxtLink v-if="sel.link" :to="sel.link">{{ sel.target }}</NuxtLink><template v-else>{{ sel.target }}</template>
                <template v-if="sel.ip">（{{ sel.ip }}）</template></dd>
              <dt>到期</dt><dd>{{ sel.due }}・{{ daysText(sel) }}・{{ sel.light_label }}（{{ sel.stage }}）</dd>
              <dt>依據</dt><dd>{{ sel.basis }} <NuxtLink v-if="sel.basis_link" :to="sel.basis_link">看證據</NuxtLink></dd>
              <dt>負責人</dt><dd>{{ sel.owner || '未登記' }}（{{ sel.owner_source }}）</dd>
              <dt v-if="sel.systems">系統／單位</dt><dd v-if="sel.systems">{{ sel.systems }}</dd>
            </dl>
          </div>
        </template>
        <template v-else>
          <V2Table :rows="missRows" :cols="missCols" prefix="M" row-key="key" unit="筆" empty="沒有缺到期日的項目" data-testid="expiry-missing">
            <template #cell-why="{ row }">{{ row.why }} <NuxtLink class="lk" :to="fixTo(row.kind)">去補</NuxtLink></template>
          </V2Table>
        </template>
      </template>
    </template>
  </V2Page>
</template>

<style scoped>
.h1 { margin: 0; font-size: 22px; font-weight: 700; }
.muted { color: var(--muted); font-size: 13px; }
.err { color: var(--bad); font-size: 13px; }
.todo { background: var(--card); border: 1px solid var(--border); border-left: 4px solid var(--warn); border-radius: 12px; padding: 8px 12px; margin: 0 0 10px; font-size: 14px; }
.todo .it { display: flex; gap: 10px; align-items: center; padding: 5px 0; border-top: 1px solid var(--line); }
.todo .sp, .bar .sp { flex: 1; }
.pbtn { font-size: 13px; padding: 3px 12px; border-radius: 8px; border: 1px solid var(--border-strong); background: var(--card); color: var(--ink); text-decoration: none; font-family: inherit; cursor: pointer; }
.cards { display: grid; grid-template-columns: repeat(auto-fit, minmax(120px, 1fr)); gap: 8px; margin: 0 0 10px; }
.kc { display: block; text-align: left; font-family: inherit; cursor: pointer; color: var(--ink); background: var(--card); border: 1px solid var(--border); border-radius: 12px; padding: 8px 12px; }
.kc b { display: block; font-size: 20px; } .kc span { font-size: 12px; color: var(--ink-aux); }
.kc.on { border-color: var(--brand); background: var(--mint); } .kc.bad b { color: var(--bad); } .kc.warn b { color: var(--warn-text); }
.lk { color: var(--link); }
.pv { margin-top: 10px; padding: 10px 12px; border: 1px solid var(--brand); border-radius: 12px; background: var(--card); }
.pv .bar { display: flex; gap: 10px; align-items: center; margin-bottom: 6px; }
.kv { display: grid; grid-template-columns: 90px minmax(0, 1fr); gap: 4px 12px; margin: 0; font-size: 13.5px; } .kv dt { color: var(--ink-aux); } .kv dd { margin: 0; }
</style>
