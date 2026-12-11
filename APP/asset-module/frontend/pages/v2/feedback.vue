<script setup lang="ts">
// 意見回饋（2.088.0，使用者 12-07：「Project App 有許願池及 BUG 回報，本系統也要有」）。
// 頁籤：全部／我提的／系統 BUG／許願池（照我也要多→少）／待處理／已處理；卡片點了就切到那一頁籤（加總＝下鑽同一份 items）。
// 點標題看明細：內容（含截圖）／留言／處理紀錄；管理員在內容頁改狀態（不能跳步，不處理類要理由）。
// 任何頁面右上角「回報問題／許願」都能直接提（帶入當下頁面）。項次＝F 編號，固定不變。
import { FB_TABS, fbSorted, fbTabRows } from '~/utils/feedback'
definePageMeta({ layout: 'v2' })
const { apiFetch } = useApi()
const { showToast } = useToast()
const route = useRoute()
const router = useRouter()
const data = ref<any>(null)
const err = ref('')
const changed = useState<number>('fb-changed', () => 0)
const newOpen = useState<boolean>('fb-new-open', () => false)
const newPage = useState<string>('fb-new-page', () => '')
async function load() {
  try { data.value = await apiFetch('/api/v2/feedback'); err.value = '' } catch (e: any) { err.value = `意見回饋載入失敗：${msg(e)}` }
}
const msg = (e: any) => (typeof e?.data?.detail === 'string' ? e.data.detail : e?.message ?? '未知錯誤')
onMounted(load)
watch(changed, load)
const tab = computed({
  get: () => (FB_TABS.some(t => t.k === route.query.tab) ? String(route.query.tab) : 'all'),
  set: (v: string) => router.replace({ query: { ...route.query, tab: v === 'all' ? undefined : v } }),
})
const tabs = computed(() => FB_TABS.filter(t => t.k !== 'pending' || data.value?.handler)
  .map(t => ({ k: t.k, label: `${t.label} ${data.value ? fbTabRows(data.value.items, t.k, data.value.me).length : ''}`.trim() })))
const rows = computed(() => (data.value ? fbSorted(fbTabRows(data.value.items, tab.value, data.value.me), tab.value) : [])
  .map((r: any) => ({ ...r, __no: r.id, tag: [r.popular ? '多人同意' : '', r.confidential ? '機密' : '', r.result_unseen ? '新結果' : ''].filter(Boolean).join('・') })))
const COLS = [
  { k: 'kind_text', label: '類型' }, { k: 'title', label: '標題' },
  { k: 'reporter', label: '提出人' }, { k: 'status_text', label: '狀態' }, { k: 'votes', label: '我也要', num: true },
  { k: 'updated_at', label: '最後更新' },
]
const EXPORT_COLS = [{ k: 'created_at', label: '提出時間' }, { k: 'comments', label: '留言數' }, { k: 'images', label: '截圖數' }, { k: 'resolution', label: '理由／處理說明' }]
function report() { newPage.value = route.fullPath; newOpen.value = true }

// ---- 明細 ----
const cur = ref<any>(null)
const dtab = ref<'content' | 'comments' | 'history'>('content')
const busy = ref(false)
const imgUrls = ref<Record<number, string>>({})
let openSeq = 0          // 檢核 H6：快速切換時，晚回來的舊截圖不能貼到新那一筆
const safePage = (p: string) => !!p && p.startsWith('/') && !p.startsWith('//') && !p.startsWith('/\\')
function freeImgs() { for (const u of Object.values(imgUrls.value)) URL.revokeObjectURL(u); imgUrls.value = {} }
onBeforeUnmount(freeImgs)
async function openItem(id: number) {
  const seq = ++openSeq
  try {
    const d: any = await apiFetch(`/api/v2/feedback/${id}`)
    if (seq !== openSeq) return
    cur.value = d; dtab.value = 'content'; resetForm(); comment.value = ''
    freeImgs()
    for (const im of d.image_list) {
      apiFetch<Blob>(`/api/v2/feedback/${id}/images/${im.position}`, { responseType: 'blob' })
        .then((b) => {
          const u = URL.createObjectURL(b)
          if (seq !== openSeq || cur.value?.id !== id) { URL.revokeObjectURL(u); return }
          imgUrls.value = { ...imgUrls.value, [im.position]: u }
        })
        .catch(() => { /* 一張圖讀不到：那一格顯示「讀不到」，其他照常（圖下方有檔名可對） */ })
    }
    if (d.result_unseen) { await apiFetch(`/api/v2/feedback/${id}/seen`, { method: 'POST' }); changed.value++ }
  } catch (e: any) { showToast(`打不開：${msg(e)}`, 'error') }
}
// 網址帶 ?id= 可直接分享那一筆
watch(() => route.query.id, (v) => { if (v) openItem(Number(v)) }, { immediate: true })
function close() { openSeq++; cur.value = null; freeImgs(); if (route.query.id) router.replace({ query: { ...route.query, id: undefined } }) }
// 成功才回 true；失敗時輸入的內容不清掉（檢核 M9）
async function act(fn: () => Promise<any>, ok: string): Promise<boolean> {
  if (busy.value) return false
  busy.value = true
  try { cur.value = await fn(); showToast(ok, 'success'); changed.value++; return true } catch (e: any) { showToast(msg(e), 'error'); return false } finally { busy.value = false }
}
const comment = ref('')
const hForm = reactive({ status: '', reason: '', review_on: '', planned_version: '', fixed_version: '' })
function resetForm() { Object.assign(hForm, { status: '', reason: '', review_on: '', planned_version: '', fixed_version: '' }) }
const nextSel = computed(() => cur.value?.next.find((n: any) => n.status === hForm.status))
function vote(v: boolean) { act(() => apiFetch(`/api/v2/feedback/${cur.value.id}/vote`, { method: 'POST', body: { vote: v } }), v ? '已加入我也要' : '已收回') }
function sendComment() { act(() => apiFetch(`/api/v2/feedback/${cur.value.id}/comments`, { method: 'POST', body: { body: comment.value } }), '已留言').then((ok) => { if (ok) comment.value = '' }) }
function secret() {
  if (!confirm('設為含機密畫面後，這一筆只有提出人與管理員看得到，而且不能改回公開。確定？')) return
  act(() => apiFetch(`/api/v2/feedback/${cur.value.id}/confidential`, { method: 'POST' }), '已設為含機密畫面')
}
function handle() {
  const b: any = { status: hForm.status || null, reason: hForm.reason }
  if (hForm.status === 'deferred') b.review_on = hForm.review_on
  if (hForm.status === 'planned') b.planned_version = hForm.planned_version
  if (['fixed', 'released'].includes(hForm.status)) b.fixed_version = hForm.fixed_version
  act(() => apiFetch(`/api/v2/feedback/${cur.value.id}`, { method: 'PUT', body: b }), '已儲存').then((ok) => { if (ok) resetForm() })
}
const HCOLS = [{ k: 'no', label: '項次', mono: true }, { k: 'at', label: '時間' }, { k: 'actor', label: '誰' }, { k: 'action', label: '做了什麼' }, { k: 'reason', label: '理由／內容' }]
const CCOLS = [{ k: 'no', label: '項次', mono: true }, { k: 'author', label: '留言者' }, { k: 'at', label: '時間' }, { k: 'body', label: '內容' }]
</script>

<template>
  <V2Page v-model="tab" :tabs="tabs">
    <template #title><h1 class="h1">意見回饋</h1></template>
    <template #conclusion>
      <span v-if="data" data-testid="fb-conclusion"><b>{{ data.new.total ? `新回報 ${data.new.total} 件` : '沒有新回報' }}</b>
        <span class="aside">共 {{ data.items.length }} 件<template v-if="data.handler && data.pending">・待處理 {{ data.pending }} 件</template></span>
        <InfoNote>系統 BUG：管理員直接處理（處理中 → 已修好／不處理／重複）。系統許願：管理員先評估，結果可能採納、不採納或暫緩，不一定都會做；採納後排入版本、上線時標版本號。不處理、重複、不採納、暫緩一定寫理由，提出人看得到。「我也要」每人一票，提出人自己算 1 票；達 {{ data.popular_votes }} 票標「多人同意」。</InfoNote>
      </span>
    </template>
    <template #actions><button type="button" class="btn" data-testid="fb-new-btn" @click="report">回報問題／許願</button></template>
    <p v-if="err" class="err">{{ err }}</p>
    <template #tab>
      <template v-if="data">
        <div v-if="data.my_results || (data.handler && data.pending)" class="todo" data-testid="fb-todo">
          <b>要你看（{{ (data.my_results || 0) + (data.handler ? data.pending || 0 : 0) }} 件）</b>
          <div v-if="data.my_results" class="it"><span>你提的有新結果 {{ data.my_results }} 件</span><span class="sp" /><button type="button" class="btn" @click="tab = 'mine'">看我提的</button></div>
          <div v-if="data.handler && data.pending" class="it"><span>待處理 {{ data.pending }} 件（新回報、評估中、處理中、已採納或排入版本還沒上線、暫緩到了重新評估日）</span><span class="sp" /><button type="button" class="btn" @click="tab = 'pending'">看待處理</button></div>
        </div>
        <div class="cards">
          <!-- 卡片數字＝點進去那一頁籤的筆數（加總＝下鑽，檢核 M12）；新的幾件寫在小字 -->
          <button type="button" class="card" :class="{ on: tab === 'bug' }" @click="tab = 'bug'"><span class="cl">系統 BUG</span><b class="cn">{{ fbTabRows(data.items, 'bug', data.me).length }}</b><span class="cs">新 {{ data.new.bug }}</span></button>
          <button type="button" class="card" :class="{ on: tab === 'wish' }" @click="tab = 'wish'"><span class="cl">許願池</span><b class="cn">{{ fbTabRows(data.items, 'wish', data.me).length }}</b><span class="cs">新 {{ data.new.wish }}</span></button>
          <button type="button" class="card" :class="{ on: tab === 'mine' }" @click="tab = 'mine'"><span class="cl">我提的</span><b class="cn">{{ fbTabRows(data.items, 'mine', data.me).length }}</b></button>
          <button type="button" class="card" :class="{ on: tab === 'done' }" @click="tab = 'done'"><span class="cl">已處理</span><b class="cn">{{ fbTabRows(data.items, 'done', data.me).length }}</b></button>
        </div>
        <V2Table :rows="rows" prefix="F" :max="50" :cols="COLS" :export-cols="EXPORT_COLS" :empty="tab === 'mine' ? '你還沒有提過；右上角「回報問題／許願」可以提' : '這一頁沒有項目'">
          <template #cell-title="{ row }"><button type="button" class="tg" data-testid="fb-open" @click="openItem(row.id)">{{ row.title }}</button>
            <span v-if="row.tag" class="tag">{{ row.tag }}</span><span v-if="row.images" class="sub">截圖 {{ row.images }}</span></template>
          <template #cell-votes="{ row }">{{ row.votes }}<span v-if="row.voted" class="sub">含你</span></template>
          <template #cell-updated_at="{ row }">{{ String(row.updated_at).slice(5, 16) }}</template>
        </V2Table>
      </template>
    </template>
  </V2Page>
  <div v-if="cur" class="fbmask" data-testid="fb-detail" @click.self="close">
    <div class="fbdlg">
      <div class="hd"><b>{{ cur.code }} {{ cur.title }}</b><span class="sp" /><button type="button" class="lb" @click="close">關閉</button></div>
      <p class="muted">{{ cur.kind_text }}・{{ cur.reporter }}（{{ cur.created_at.slice(0, 16) }}）<template v-if="cur.confidential">・<span class="tag">機密</span></template></p>
      <p><b>狀態：{{ cur.status_text }}</b><template v-if="cur.resolution"><br><span class="muted">理由／處理說明：</span>{{ cur.resolution }}</template></p>
      <p>
        <button v-if="!cur.voted" type="button" class="btn2" :disabled="busy" data-testid="fb-vote" @click="vote(true)">我也要</button>
        <button v-else type="button" class="btn2" :disabled="busy || cur.reporter === data?.me" :title="cur.reporter === data?.me ? '提出人自己算 1 票，不能收回' : ''" @click="vote(false)">✔ 我也要（點了收回）</button>
        <span class="muted">共 {{ cur.votes }} 人<template v-if="cur.voters">：{{ cur.voters.join('、') }}</template><template v-else>（機密：不列名單）</template></span>
      </p>
      <div class="dt"><button v-for="t in [['content', '內容'], ['comments', `留言 ${cur.comment_list.length}`], ['history', `處理紀錄 ${cur.history.length}`]]" :key="t[0]" type="button" :class="{ on: dtab === t[0] }" @click="dtab = t[0] as any">{{ t[1] }}</button></div>
      <template v-if="dtab === 'content'">
        <h3>{{ cur.kind === 'bug' ? '發生什麼事' : '說明' }}</h3><p class="txt">{{ cur.body || '（沒寫）' }}</p>
        <div class="pics"><template v-for="im in cur.image_list.filter((i: any) => i.section === 'body')" :key="im.position"><a v-if="imgUrls[im.position]" :href="imgUrls[im.position]" target="_blank" rel="noopener"><img :src="imgUrls[im.position]" :alt="im.filename"></a><span v-else class="muted">{{ im.filename }}（讀取中或讀不到）</span></template></div>
        <template v-if="cur.kind === 'wish'"><h3>希望怎麼做</h3><p class="txt">{{ cur.suggestion || '（沒寫）' }}</p>
          <div class="pics"><template v-for="im in cur.image_list.filter((i: any) => i.section === 'suggestion')" :key="im.position"><a v-if="imgUrls[im.position]" :href="imgUrls[im.position]" target="_blank" rel="noopener"><img :src="imgUrls[im.position]" :alt="im.filename"></a><span v-else class="muted">{{ im.filename }}（讀取中或讀不到）</span></template></div></template>
        <p class="muted">提出時所在頁面：<NuxtLink v-if="safePage(cur.page)" :to="cur.page">{{ cur.page }}</NuxtLink><template v-else>{{ cur.page || '—' }}</template>・版本 {{ cur.app_version || '—' }}<InfoNote>瀏覽器：{{ cur.browser || '—' }}</InfoNote></p>
        <div v-if="data?.handler" class="hf" data-testid="fb-handle">
          <b>{{ cur.kind === 'bug' ? '處理' : '評估／進度' }}</b>
          <select v-if="cur.next.length" v-model="hForm.status" aria-label="改成"><option value="">改成…</option><option v-for="n in cur.next" :key="n.status" :value="n.status">{{ n.text }}</option></select>
          <input v-if="hForm.status === 'deferred'" v-model="hForm.review_on" type="date" aria-label="重新評估日">
          <input v-if="hForm.status === 'planned'" v-model="hForm.planned_version" maxlength="20" placeholder="預計版本（選填），例 2.090.0" aria-label="預計版本">
          <input v-if="['fixed', 'released'].includes(hForm.status)" v-model="hForm.fixed_version" maxlength="20" :placeholder="hForm.status === 'released' ? '上線版本（必填）' : '修好的版本（選填）'" aria-label="版本">
          <input v-model="hForm.reason" maxlength="2000" :placeholder="nextSel?.needs_reason ? '理由（必填，提出人看得到）' : '處理說明（選填）'" aria-label="理由" class="grow">
          <button type="button" class="btn" :disabled="busy || (!hForm.status && !hForm.reason)" @click="handle">儲存</button>
        </div>
        <p v-if="cur.can_mark_confidential"><button type="button" class="lb" @click="secret">設為含機密畫面</button></p>
      </template>
      <template v-else-if="dtab === 'comments'">
        <V2Table :rows="cur.comment_list" :cols="CCOLS" empty="還沒有留言" />
        <div class="hf"><input v-model="comment" maxlength="2000" placeholder="留言" aria-label="留言" class="grow"><button type="button" class="btn" :disabled="busy || !comment.trim()" @click="sendComment">送出留言</button></div>
      </template>
      <V2Table v-else :rows="cur.history" :cols="HCOLS" empty="沒有紀錄" />
    </div>
  </div>
</template>

<style scoped>
.h1 { margin: 0; font-size: 22px; font-weight: 700; }
.err { color: var(--bad); }
.aside { margin-left: 12px; font-size: 13px; color: var(--ink-aux); }
.todo { display: flex; flex-direction: column; gap: 4px; padding: 10px 14px; background: var(--card); border: 1px solid var(--border); border-left: 5px solid var(--warn); border-radius: var(--radius); font-size: 13.5px; }
.todo .it { display: flex; gap: 10px; align-items: center; padding: 4px 0; border-top: 1px solid var(--line); }
.sp { flex: 1; }
.cards { display: grid; grid-template-columns: repeat(auto-fill, minmax(150px, 1fr)); gap: 10px; }
.card { text-align: left; background: var(--card); border: 1px solid var(--border); border-radius: var(--radius); padding: 10px 14px; display: flex; flex-direction: column; gap: 2px; cursor: pointer; font-family: inherit; color: var(--ink); }
.card.on { border-color: var(--brand); background: var(--mint); }
.cl { font-size: 13px; color: var(--ink-soft); }
.cn { font-family: var(--disp); font-size: 24px; }
.cs { font-size: 12px; color: var(--ink-aux); }
.btn { font-family: inherit; font-size: 13px; padding: 3px 12px; border-radius: 8px; border: 1px solid var(--brand); background: var(--brand); color: var(--type-on); cursor: pointer; }
.btn2 { font-family: inherit; font-size: 13px; padding: 3px 12px; border-radius: 8px; border: 1px solid var(--brand); background: var(--card); color: var(--brand); cursor: pointer; }
.lb { background: none; border: 0; color: var(--link); cursor: pointer; font: inherit; font-size: 13px; padding: 0; }
.tg { background: none; border: 0; padding: 0; color: var(--link); font: inherit; font-weight: 600; cursor: pointer; text-align: left; }
.tag { display: inline-block; margin-left: 6px; font-size: 11px; padding: 0 7px; border-radius: 10px; background: var(--warn-soft); color: var(--warn-text); white-space: nowrap; }
.sub { display: block; font-size: 12px; color: var(--muted); }
.mono { font-family: var(--disp); }
.muted { color: var(--muted); font-size: 13px; }
.fbmask { position: fixed; inset: 0; background: rgba(0, 0, 0, .35); z-index: 200; display: flex; align-items: flex-start; justify-content: center; padding: 5vh 12px; overflow: auto; }
.fbdlg { width: min(820px, 100%); background: var(--card); border-radius: var(--radius); box-shadow: var(--shadow); padding: 16px 18px; display: flex; flex-direction: column; gap: 8px; font-size: 14px; }
.hd { display: flex; align-items: center; gap: 8px; }
.dt { display: flex; gap: 4px; border-bottom: 1px solid var(--line); }
.dt button { border: 0; background: none; padding: 6px 10px; font: inherit; color: var(--ink-soft); cursor: pointer; border-bottom: 3px solid transparent; }
.dt button.on { color: var(--brand); border-bottom-color: var(--brand); font-weight: 700; }
h3 { margin: 6px 0 0; font-size: 14px; }
.txt { white-space: pre-wrap; margin: 0; }
.pics { display: flex; flex-wrap: wrap; gap: 8px; }
.pics img { max-width: 240px; max-height: 160px; border: 1px solid var(--border); border-radius: 6px; }
.hf { display: flex; flex-wrap: wrap; gap: 8px; align-items: center; padding: 10px; background: var(--sub); border-radius: 10px; }
.hf select, .hf input { border: 1px solid var(--border); border-radius: 8px; padding: 5px 8px; font: inherit; background: var(--card); color: var(--ink); }
.hf .grow { flex: 1; min-width: 200px; }
</style>
