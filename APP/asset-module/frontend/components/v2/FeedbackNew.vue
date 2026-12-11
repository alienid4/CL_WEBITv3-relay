<script setup lang="ts">
// 意見回饋：新增回報（2.088.0）。任何頁面右上角「回報問題／許願」都開這個，系統自動帶入當下頁面、版本、瀏覽器。
// 說明、希望怎麼做兩個框都可以直接 Ctrl+V 貼截圖，也可拖放或選檔（合計最多 5 張）。
import { FB_KINDS, fbCheckImage, FB_MAX_IMAGES } from '~/utils/feedback'
const open = useState<boolean>('fb-new-open', () => false)
const fromPage = useState<string>('fb-new-page', () => '')
const changed = useState<number>('fb-changed', () => 0)
const { apiFetch } = useApi()
const { showToast } = useToast()
const form = reactive({ kind: 'bug', title: '', body: '', suggestion: '', confidential: false })
interface Pic { section: 'body' | 'suggestion'; filename: string; data: string }
const pics = ref<Pic[]>([])
const err = ref('')
const busy = ref(false)
watch(open, (v) => { if (v) { Object.assign(form, { kind: 'bug', title: '', body: '', suggestion: '', confidential: false }); pics.value = []; err.value = '' } })
watch(() => form.kind, (k) => { if (k === 'bug') pics.value = pics.value.filter(p => p.section === 'body') })
function addFiles(section: Pic['section'], files: File[]) {
  for (const f of files) {
    const bad = fbCheckImage(f, pics.value.length)
    if (bad) { err.value = bad; if (pics.value.length >= FB_MAX_IMAGES) break; continue }
    const ext = f.type === 'image/png' ? '.png' : '.jpg'
    const name = /\.(png|jpe?g)$/i.test(f.name || '') ? f.name : `截圖${pics.value.length + 1}${ext}`
    const entry: Pic = { section, filename: name, data: '' }
    pics.value.push(entry)
    const r = new FileReader()
    r.onload = () => { entry.data = String(r.result || ''); pics.value = [...pics.value] }
    r.onerror = () => { pics.value = pics.value.filter(p => p !== entry); err.value = `「${name}」讀不出來，已移除` }
    r.readAsDataURL(f)
  }
}
function onPaste(section: Pic['section'], e: ClipboardEvent) {
  const files = [...(e.clipboardData?.items || [])].filter(i => i.kind === 'file').map(i => i.getAsFile()).filter(Boolean) as File[]
  if (!files.length) return
  e.preventDefault(); err.value = ''; addFiles(section, files)
}
function onDrop(section: Pic['section'], e: DragEvent) { err.value = ''; addFiles(section, [...(e.dataTransfer?.files || [])]) }
function onPick(section: Pic['section'], e: Event) { const el = e.target as HTMLInputElement; err.value = ''; addFiles(section, [...(el.files || [])]); el.value = '' }
const version = useState<string>('fb-app-version', () => '')
onMounted(async () => { if (!version.value) { try { version.value = (await apiFetch<{ version: string }>('/api/version')).version } catch { /* 讀不到版本：送出時版本欄空白，不擋回報 */ } } })
async function submit() {
  if (busy.value) return
  if (!form.title.trim()) { err.value = '請填標題'; return }
  if (pics.value.some(p => !p.data)) { err.value = '截圖還在讀取，請稍等一下再送出'; return }
  busy.value = true; err.value = ''
  try {
    const r = await apiFetch<any>('/api/v2/feedback', { method: 'POST', body: {
      kind: form.kind, title: form.title, body: form.body, suggestion: form.kind === 'wish' ? form.suggestion : '',
      confidential: form.confidential, page: fromPage.value.slice(0, 300), app_version: version.value.slice(0, 40),
      browser: navigator.userAgent.slice(0, 300), images: pics.value.map(p => ({ section: p.section, filename: p.filename, data: p.data })),
    } })
    showToast(`已送出 ${r.code}，管理員會處理；結果會在「意見回饋」通知你`, 'success')
    open.value = false; changed.value++
  } catch (e: any) { err.value = `送出失敗：${typeof e?.data?.detail === 'string' ? e.data.detail : e?.message ?? '未知錯誤'}` } finally { busy.value = false }
}
// 點外面不關（檢核 M13：寫一半誤點就沒了）；按關閉時有內容要確認
function tryClose() {
  if (busy.value) return
  if ((form.title.trim() || form.body.trim() || form.suggestion.trim() || pics.value.length) && !confirm('寫的內容和截圖會清掉，確定關閉？')) return
  open.value = false
}
const inSection = (s: Pic['section']) => pics.value.map((p, i) => ({ ...p, i })).filter(p => p.section === s)
</script>

<template>
  <div v-if="open" class="fbmask" data-testid="fb-new">
    <div class="fbdlg" role="dialog" aria-label="回報問題／許願">
      <div class="hd"><b>回報問題／許願</b><span class="sp" /><button type="button" class="lb" :disabled="busy" @click="tryClose">關閉</button></div>
      <label>類型<select v-model="form.kind" data-testid="fb-kind"><option v-for="k in FB_KINDS" :key="k.k" :value="k.k">{{ k.label }}</option></select></label>
      <label>標題<input v-model="form.title" maxlength="200" placeholder="一句話講是什麼" data-testid="fb-title"></label>
      <label>{{ form.kind === 'bug' ? '發生什麼事' : '說明' }}<textarea v-model="form.body" rows="4" maxlength="5000" :placeholder="form.kind === 'bug' ? '在哪一頁、做了什麼、看到什麼；可以直接 Ctrl+V 貼截圖' : '想解決什麼問題；可以直接 Ctrl+V 貼截圖'" @paste="onPaste('body', $event)" @dragover.prevent @drop.prevent="onDrop('body', $event)" /></label>
      <div class="pics"><span v-for="p in inSection('body')" :key="p.i" class="th"><img v-if="p.data" :src="p.data" :alt="p.filename"><button type="button" aria-label="移除這張截圖" @click="pics.splice(p.i, 1)">×</button></span>
        <label class="pick">＋ 選檔<input type="file" accept="image/png,image/jpeg" multiple @change="onPick('body', $event)"></label></div>
      <template v-if="form.kind === 'wish'">
        <label>希望怎麼做（選填）<textarea v-model="form.suggestion" rows="3" maxlength="5000" placeholder="想要的做法；可以貼截圖" @paste="onPaste('suggestion', $event)" @dragover.prevent @drop.prevent="onDrop('suggestion', $event)" /></label>
        <div class="pics"><span v-for="p in inSection('suggestion')" :key="p.i" class="th"><img v-if="p.data" :src="p.data" :alt="p.filename"><button type="button" aria-label="移除這張截圖" @click="pics.splice(p.i, 1)">×</button></span>
          <label class="pick">＋ 選檔<input type="file" accept="image/png,image/jpeg" multiple @change="onPick('suggestion', $event)"></label></div>
      </template>
      <label class="ck"><input v-model="form.confidential" type="checkbox"> 含機密畫面<InfoNote>勾了之後，這一筆和截圖只有你與管理員看得到；設了就不能改回公開。</InfoNote></label>
      <p class="muted">截圖 {{ pics.length }}／{{ FB_MAX_IMAGES }} 張・自動帶入：所在頁面 {{ fromPage || '—' }}、版本 {{ version || '—' }}、瀏覽器</p>
      <p v-if="err" class="err" data-testid="fb-err">{{ err }}</p>
      <div class="ft"><button type="button" class="btn" :disabled="busy" data-testid="fb-submit" @click="submit">{{ busy ? '送出中…' : '送出' }}</button></div>
    </div>
  </div>
</template>

<style scoped>
.fbmask { position: fixed; inset: 0; background: rgba(0, 0, 0, .35); z-index: 200; display: flex; align-items: flex-start; justify-content: center; padding: 6vh 12px; overflow: auto; }
.fbdlg { width: min(640px, 100%); background: var(--card); border-radius: var(--radius); box-shadow: var(--shadow); padding: 16px 18px; display: flex; flex-direction: column; gap: 10px; font-size: 14px; }
.hd { display: flex; align-items: center; }
.sp { flex: 1; }
label { display: flex; flex-direction: column; gap: 4px; color: var(--ink-soft); }
label.ck { flex-direction: row; align-items: center; gap: 6px; }
input, select, textarea { border: 1px solid var(--border); border-radius: 8px; padding: 6px 10px; font: inherit; color: var(--ink); background: var(--card); }
.pics { display: flex; flex-wrap: wrap; gap: 8px; align-items: center; }
.th { position: relative; }
.th img { width: 96px; height: 64px; object-fit: cover; border: 1px solid var(--border); border-radius: 6px; }
.th button { position: absolute; top: -6px; right: -6px; border: 0; border-radius: 50%; width: 20px; height: 20px; background: var(--bad); color: #fff; cursor: pointer; }
.pick { flex-direction: row; font-size: 13px; color: var(--link); cursor: pointer; }
.pick input { display: none; }
.muted { color: var(--muted); font-size: 12px; margin: 0; }
.err { color: var(--bad); margin: 0; }
.ft { display: flex; justify-content: flex-end; }
.btn { font-family: inherit; font-size: 14px; padding: 5px 16px; border-radius: 8px; border: 1px solid var(--brand); background: var(--brand); color: var(--type-on); cursor: pointer; }
.lb { background: none; border: 0; color: var(--link); cursor: pointer; font: inherit; font-size: 13px; }
</style>
