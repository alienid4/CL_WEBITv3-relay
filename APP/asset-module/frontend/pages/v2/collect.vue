<script setup lang="ts">
// 6.2 設備收集（2.x 第三批）：SAN 交換器｜IBM FlashSystem（G1，2026-12-10）｜HMC。收集動作（帳密當場輸入、只跑唯讀指令）屬送到目標設備執行的範圍，
// 同一組 API，不改任何收集邏輯。
definePageMeta({ layout: 'v2' })
// HMC（V35）：2.048.8 起 V2 原生（V2Hmc）；SAN（V52）：2.048.12 起 V2 原生（V2San）。都不再嵌入舊頁
// 2.066 畫面重看：頁籤只留名稱，台數移到頁首一行結論＋「要你處理」（未收集台數，點「查看」切到該頁籤）
const { apiFetch } = useApi()
const { isAdmin } = useAuth()
const route = useRoute()
const router = useRouter()
const n = reactive<{ san: any; fab: any; flash: any; hmc: any; vios: any }>({ san: null, fab: null, flash: null, hmc: null, vios: null })
async function loadN() {
  try { n.san = await apiFetch('/api/san/switches') } catch { n.san = null /* 結論讀不到時不顯示該段，內容區會自己顯示錯誤 */ }
  try { n.flash = await apiFetch('/api/flash/systems') } catch { n.flash = null /* 同上 */ }
  try { n.hmc = await apiFetch('/api/hmc/consoles') } catch { n.hmc = null /* 同上 */ }
  try { n.vios = await apiFetch('/api/vios/hosts') } catch { n.vios = null /* 同上（G3 線 B VIOS） */ }
  try { n.fab = await apiFetch('/api/san/fabrics') } catch { n.fab = null /* 同上（G6 SAN Fabric） */ }
}
await loadN()
// 人工確認寫入後（任一頁籤），頁首結論與「要你處理」跟著重算（例如取消了對不到機器的確認，那一件就該消失）
const onScopeChanged = () => { loadN() }
onMounted(() => window.addEventListener('webit3:device-scope-changed', onScopeChanged))
onBeforeUnmount(() => window.removeEventListener('webit3:device-scope-changed', onScopeChanged))
const TABS = computed(() => [
  { k: 'san', label: `SAN 交換器` },
  { k: 'fabric', label: `SAN Fabric` },
  { k: 'flash', label: `IBM FlashSystem` },
  { k: 'hmc', label: `HMC` },
  { k: 'vios', label: `VIOS` }])
const TAB_KEYS = ['san', 'fabric', 'flash', 'hmc', 'vios']
const tab = computed({ get: () => (TAB_KEYS.includes(String(route.query.tab)) ? String(route.query.tab) : 'san'), set: (v: string) => router.replace({ query: { tab: v } }) })
// U139：後端開了「6.2 分三層顯示」（回 layers）時，分母只算待處理（在用＋待確認），疑似沒在用不進未收集、不進要你處理；開關關＝跟改前一樣
const lay = (x: any) => (x?.layers && x.header ? x.header : null)
const failN = (x: any) => (x?.items ?? []).filter((i: any) => i.status === '失敗' && (!x.layers || (i.layer && i.layer !== 'suspect' && !i.retired))).length
const left = (x: any) => (x ? Math.max(0, (x.total ?? 0) - (x.collected ?? 0)) : 0)
const leftOf = (x: any) => (lay(x) ? Number(lay(x).uncollected ?? 0) : left(x))
const workLine = (name: string, x: any) => `${name} 已收集 ${lay(x).work_collected}／待處理 ${lay(x).work} 台`
const concl = computed(() => [
  n.san ? (lay(n.san) ? workLine('SAN', n.san) : `SAN 已收集 ${n.san.collected}／${n.san.total} 台`) : '',
  n.flash ? (lay(n.flash) ? workLine('FlashSystem', n.flash) : `FlashSystem 已收集 ${n.flash.collected}／${n.flash.total} 台`) : '',
  n.hmc ? (lay(n.hmc) ? workLine('HMC', n.hmc) : `HMC 已收集 ${n.hmc.collected}／${n.hmc.total} 台`) : '',
  n.vios ? (lay(n.vios) ? workLine('VIOS', n.vios) : `VIOS 已收集 ${n.vios.collected}／${n.vios.total} 台`) : ''].filter(Boolean).join('・'))
// A2：人工確認過、但資產庫裡已對不到機器的筆數（頁首 orphan_marks）——要人看一眼、取消或重新確認；點「查看」直接打開那份清單
const orphanN = (x: any) => Number(lay(x)?.orphan_marks ?? 0)
const conflictN = (x: any) => Number(lay(x)?.mark_conflicts ?? 0)
const retiredAliveN = (x: any) => Number(lay(x)?.retired_alive ?? 0)
// X13：「N 台未收集」的查看帶 un=1，頁籤套同一把尺（utils/deviceScope.ts isUncollected）只列那 N 台
const todo = computed(() => [
  { k: 'san', n: leftOf(n.san), text: `SAN 交換器 ${leftOf(n.san)} 台未收集`, un: '1' },
  { k: 'fabric', n: Number(n.fab?.partial ?? 0), text: `SAN 交換器 ${Number(n.fab?.partial ?? 0)} 台只收到一半` },
  { k: 'flash', n: leftOf(n.flash), text: `IBM FlashSystem ${leftOf(n.flash)} 台未收集`, un: '1' },
  { k: 'flash', n: failN(n.flash), text: `IBM FlashSystem ${failN(n.flash)} 台上次收集失敗` },
  { k: 'hmc', n: leftOf(n.hmc), text: `HMC ${leftOf(n.hmc)} 台未收集`, un: '1' },
  { k: 'vios', n: leftOf(n.vios), text: `VIOS ${leftOf(n.vios)} 台未收集`, un: '1' },
  { k: 'san', n: orphanN(n.san), text: `SAN 交換器 ${orphanN(n.san)} 筆人工確認對不到機器`, od: 'orphan_marks' },
  { k: 'flash', n: orphanN(n.flash), text: `IBM FlashSystem ${orphanN(n.flash)} 筆人工確認對不到機器`, od: 'orphan_marks' },
  { k: 'hmc', n: orphanN(n.hmc), text: `HMC ${orphanN(n.hmc)} 筆人工確認對不到機器`, od: 'orphan_marks' },
  { k: 'vios', n: orphanN(n.vios), text: `VIOS ${orphanN(n.vios)} 筆人工確認對不到機器`, od: 'orphan_marks' },
  { k: 'san', n: conflictN(n.san), text: `SAN 交換器 ${conflictN(n.san)} 筆人工確認跟現況衝突`, od: 'mark_conflicts' },
  { k: 'flash', n: conflictN(n.flash), text: `IBM FlashSystem ${conflictN(n.flash)} 筆人工確認跟現況衝突`, od: 'mark_conflicts' },
  { k: 'hmc', n: conflictN(n.hmc), text: `HMC ${conflictN(n.hmc)} 筆人工確認跟現況衝突`, od: 'mark_conflicts' },
  { k: 'vios', n: conflictN(n.vios), text: `VIOS ${conflictN(n.vios)} 筆人工確認跟現況衝突`, od: 'mark_conflicts' },
  { k: 'san', n: retiredAliveN(n.san), text: `SAN 交換器退役但最近收得到（${retiredAliveN(n.san)}）`, od: 'retired_alive' },
  { k: 'flash', n: retiredAliveN(n.flash), text: `IBM FlashSystem 退役但最近收得到（${retiredAliveN(n.flash)}）`, od: 'retired_alive' },
  { k: 'hmc', n: retiredAliveN(n.hmc), text: `HMC 退役但最近收得到（${retiredAliveN(n.hmc)}）`, od: 'retired_alive' },
  { k: 'vios', n: retiredAliveN(n.vios), text: `VIOS 退役但最近收得到（${retiredAliveN(n.vios)}）`, od: 'retired_alive' }].filter(t => t.n > 0))
</script>

<template>
  <V2Page v-model="tab" :tabs="TABS" width="wide">
    <template #title><h1 class="h1">6.2 設備收集</h1></template>
    <template #conclusion>
      <span v-if="concl" data-testid="collect-concl">{{ concl }}</span>
      <NuxtLink v-if="isAdmin" class="gear" :to="{ path: '/v2/settings', query: { st: 'identity', sub: 'devicescope', from: tab } }" data-testid="collect-scope-settings">⚙ 設備範圍設定</NuxtLink>
      <InfoNote>SAN 交換器（Brocade）、IBM FlashSystem 與 HMC（IBM Power）WEBIT3 不建帳號、不納管：用設備上既有的唯讀帳號（FlashSystem 是 Monitor 群組），帳號密碼當場輸入、只在記憶體、收完即清（或選收集憑證），只跑唯讀查詢指令，不改設備設定。VIOS 用 padmin 建的唯讀（view 群組）帳號，進不去的改到資料匯入頁上傳離線檔。</InfoNote>
    </template>
    <template #tab>
      <div class="todo" data-testid="collect-todo"><b>要你處理<template v-if="todo.length">（{{ todo.length }} 件）</template></b>
        <div v-for="t in todo" :key="t.text" class="it" data-testid="collect-todo-item"><span class="sp">{{ t.text }}</span><NuxtLink class="pbtn" :to="{ query: { tab: t.k, ...(t.od ? { od: t.od } : {}), ...(t.un ? { un: t.un } : {}) } }">查看</NuxtLink></div>
        <div v-if="!todo.length" class="it muted">沒有要你處理的事</div></div>
      <ClientOnly>
        <V2San v-if="tab === 'san'" />
        <V2SanFabric v-else-if="tab === 'fabric'" />
        <V2Flash v-else-if="tab === 'flash'" />
        <V2Vios v-else-if="tab === 'vios'" />
        <V2Hmc v-else />
        <template #fallback><p class="muted">載入中…</p></template>
      </ClientOnly>
    </template>
  </V2Page>
</template>

<style scoped>
.h1 { margin: 0; font-size: 22px; font-weight: 700; }
.muted { color: var(--muted); font-size: 13px; }
.gear { margin-left: 10px; font-size: 12px; color: var(--link); text-decoration: none; }
.todo { display: flex; flex-wrap: wrap; align-items: center; gap: 4px 18px; background: var(--card); border: 1px solid var(--border); border-left: 4px solid var(--warn); border-radius: 12px; padding: 6px 12px; margin: 0 0 8px; font-size: 14px; }
.todo .it { display: inline-flex; gap: 8px; align-items: center; padding: 2px 0; }
.todo .sp { white-space: nowrap; }
.pbtn { font-size: 13px; padding: 4px 12px; border-radius: 8px; border: 1px solid var(--border-strong); background: var(--card); color: var(--link); text-decoration: none; display: inline-block; }
</style>
