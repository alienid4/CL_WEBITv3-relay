// U103 功能搜尋：搜尋框與「全部功能」面板的實際畫面行為（實掛元件；Nuxt 自動匯入用替身）。
// 規則本身（比對、同義詞、權限）見 tests/featureIndex.spec.ts。
import { flushPromises, mount } from '@vue/test-utils'
import { computed, nextTick, onMounted, ref, watch } from 'vue'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { isHiddenPath } from '../utils/navVisibility'

interface W { admin?: boolean; hidden?: string[]; user?: string | null; flags?: string[]; search?: any }
const nav: string[] = []
function setup(o: W = {}) {
  for (const [k, v] of Object.entries({ ref, computed, onMounted, watch, nextTick })) vi.stubGlobal(k, v)
  const user = ref<string | null>(o.user === undefined ? 'alice' : o.user)
  const hidden = ref<string[]>(o.hidden ?? [])
  vi.stubGlobal('useAuth', () => ({ user, isAdmin: computed(() => !!o.admin) }))
  vi.stubGlobal('useApi', () => ({ apiFetch: async () => o.search ?? { q: '', top: null, machines: [], systems: [], total: 0, services: [], segments: [] } }))
  vi.stubGlobal('useNavVisibility', () => ({ canSee: (to: any) => !isHiddenPath(typeof to === 'string' ? to : to?.path ?? '', hidden.value), ensureLoaded: async () => true }))
  const flagList = ref((o.flags ?? []).map(k => ({ module_key: k, enabled: 1 })))
  vi.stubGlobal('useFeatureFlags', () => ({ flags: flagList, isEnabled: () => true, ensureLoaded: async () => {} }))
  vi.stubGlobal('navigateTo', (to: any) => { nav.push(typeof to === 'string' ? to : to.path); return Promise.resolve() })
  return { user, hidden }
}
const PANEL = { props: ['open', 'initialQ'], template: '<i class="panel" :data-open="String(open)" :data-q="initialQ" />' }
async function mkSearch(o: W = {}) {
  const ctl = setup(o)
  const C = (await import('../components/v2/Search.vue')).default
  const w = mount(C, { props: { compact: true }, global: { stubs: { V2TypeBadge: true, V2FeaturePanel: PANEL, NuxtLink: { template: '<a><slot /></a>' } } } })
  await flushPromises()
  return { w, ...ctl }
}
const rowsText = (w: any) => w.findAll('button.opt').map((b: any) => b.text())
// 搜尋框輸入後 200ms 才打後端（debounce）；等一下讓主機／系統結果回來
async function type(w: any, v: string) { await w.find('input').setValue(v); await new Promise(r => setTimeout(r, 260)); await flushPromises() }

beforeEach(() => { nav.length = 0; localStorage.clear() })
afterEach(() => vi.unstubAllGlobals())

describe('搜尋框：功能結果', () => {
  it('打「匯入 CIA」→ 第一列功能是「資料匯入」，點了直達設定頁籤', async () => {
    const { w } = await mkSearch({ admin: true })
    await type(w, '匯入 CIA')
    const rows = rowsText(w)
    expect(rows[0]).toContain('資料匯入')
    await w.findAll('button.opt')[0].trigger('click')
    expect(nav).toEqual(['/v2/settings?st=import'])
  })
  it('一般同仁打「密碼」：管理員限定的收集憑證不出現，改顯示「到全部功能找」', async () => {
    const { w } = await mkSearch({ admin: false })
    await type(w, '密碼')
    expect(rowsText(w).join('|')).not.toContain('收集憑證')
    expect(w.find('[data-testid="search-allfeat"]').text()).toContain('到全部功能找')
  })
  it('管理員打「密碼」→ 收集憑證（設定子頁）找得到', async () => {
    const { w } = await mkSearch({ admin: true })
    await type(w, '密碼')
    expect(rowsText(w)[0]).toContain('收集憑證')
    expect(rowsText(w)[0]).toContain('設定子頁')
  })
  it('輸入像 IP：不顯示任何功能（半夜查告警 IP 不被功能插隊）', async () => {
    const { w } = await mkSearch({ admin: true })
    await type(w, '10.99.1.18')
    expect(w.findAll('button.opt').filter((b: any) => !b.attributes('data-testid')).length).toBe(0)     // 只剩最下面「到全部功能找」那一列
    expect(w.findAll('.grp').map((g: any) => g.text())).not.toContain('功能')
  })
  it('主機名稱剛好含功能關鍵字：主機排在功能關鍵字命中的前面', async () => {
    const search = { q: 'cia', top: { kind: 'machine', key: 'k1', hostname: 'cia-web01', badge: { label: 'x' } },
      machines: [{ key: 'k1', hostname: 'cia-web01', ip: '10.99.1.1', system: null, where: '', badge: { label: 'x' }, retired: false }], systems: [], services: [], segments: [], total: 1 }
    const { w } = await mkSearch({ admin: true, search })
    await type(w, 'cia')
    const rows = rowsText(w)
    expect(rows[0]).toContain('cia-web01')
    expect(rows.findIndex((r: string) => r.includes('cia-web01'))).toBeLessThan(rows.findIndex((r: string) => r.includes('CIA 修正包')))
  })
  it('功能最多列 8 筆，超過時最後一列是「看全部 N 項功能」，點了開面板並帶著關鍵字', async () => {
    const { w } = await mkSearch({ admin: true })
    await type(w, '告警')
    const feats = w.findAll('button.opt').filter((b: any) => !b.attributes('data-testid'))
    expect(feats.length).toBeLessThanOrEqual(8)
    const all = w.find('[data-testid="search-allfeat"]')
    expect(all.text()).toMatch(/看全部 \d+ 項功能/)
    await all.trigger('click')
    expect(w.find('.panel').attributes('data-open')).toBe('true')
    expect(w.find('.panel').attributes('data-q')).toBe('告警')
  })
  it('範圍切換：功能 N｜主機 N｜系統 N；點「功能」只剩功能結果', async () => {
    const search = { q: 'db', top: null, machines: [{ key: 'k2', hostname: 'db01', ip: '10.99.1.2', system: null, where: '', badge: { label: 'x' }, retired: false }], systems: [], services: [], segments: [], total: 1 }
    const { w } = await mkSearch({ admin: true, search })
    await type(w, 'db')
    const chips = w.findAll('.scope .chip').map((c: any) => c.text())
    expect(chips[0]).toBe('全部')
    expect(chips[1]).toMatch(/^功能\s*\d+/)
    expect(chips[2]).toMatch(/^主機\s*1$/)
    await w.findAll('.scope .chip')[1].trigger('mousedown')
    expect(rowsText(w).join('|')).not.toContain('db01')
    await w.findAll('.scope .chip')[2].trigger('mousedown')
    expect(rowsText(w).join('|')).toContain('db01')
  })
  it('頁面開關藏起來的頁（含頁籤、設定子頁）不出現在結果', async () => {
    const { w, hidden } = await mkSearch({ admin: true, hidden: ['/v2/dailycheck'] })
    await type(w, '每日檢查')
    expect(rowsText(w).join('|')).not.toContain('每日檢查')
    hidden.value = []                                                 // 管理員改回來 → 下一次輸入就看得到
    await type(w, '每日檢')
    expect(rowsText(w).join('|')).toContain('每日檢查')
  })
  it('頂端有「全部功能」按鈕，點了開面板（沒帶關鍵字）', async () => {
    const { w } = await mkSearch({ admin: false })
    await w.find('[data-testid="feature-panel-open"]').trigger('click')
    expect(w.find('.panel').attributes('data-open')).toBe('true')
    expect(w.find('.panel').attributes('data-q')).toBe('')
  })
})

describe('近期查詢：依帳號分開存、登出清除、顯示前重新過濾', () => {
  it('只讀自己帳號的那一份；舊版不分帳號的那份用掉就丟', async () => {
    localStorage.setItem('webit-v2-recent', JSON.stringify([{ q: 'OLD', label: '舊的' }]))
    localStorage.setItem('webit-v2-recent:alice', JSON.stringify([{ q: 'A1', label: '我查過的' }]))
    localStorage.setItem('webit-v2-recent:bob', JSON.stringify([{ q: 'B1', label: '別人查過的' }]))
    const { w } = await mkSearch({ admin: false, user: 'alice' })
    await w.find('input').trigger('focus')
    await flushPromises()
    const t = w.text()
    expect(t).toContain('我查過的')
    expect(t).not.toContain('別人查過的')
    expect(t).not.toContain('舊的')
    expect(localStorage.getItem('webit-v2-recent')).toBeNull()
  })
  it('登出（user 變空）→ 全部帳號的近期查詢清掉', async () => {
    localStorage.setItem('webit-v2-recent:alice', JSON.stringify([{ q: 'A1', label: '我查過的' }]))
    const { w, user } = await mkSearch({ admin: false, user: 'alice' })
    user.value = null
    await flushPromises()
    expect(localStorage.getItem('webit-v2-recent:alice')).toBeNull()
    await w.find('input').trigger('focus')
    expect(w.text()).not.toContain('我查過的')
  })
  it('2.1 被頁面開關藏起來時，近期查詢（會去開主機履歷）不顯示', async () => {
    localStorage.setItem('webit-v2-recent:alice', JSON.stringify([{ q: 'A1', label: '我查過的' }]))
    const { w } = await mkSearch({ admin: false, user: 'alice', hidden: ['/v2/hosts'] })
    await w.find('input').trigger('focus')
    expect(w.text()).not.toContain('我查過的')
  })
})

describe('「全部功能」面板', () => {
  const TABLE = { props: ['rows', 'cols', 'exportName', 'search', 'prefix', 'unit'], template: '<div class="tbl" />' }
  async function mkPanel(o: W, q = '') {
    const ctl = setup(o)
    vi.stubGlobal('useRoute', () => ({ fullPath: '/v2' }))
    const C = (await import('../components/v2/FeaturePanel.vue')).default
    const w = mount(C, { props: { open: true, initialQ: q }, global: { stubs: { teleport: true, V2Table: TABLE } } })
    await flushPromises()
    const t = w.findComponent(TABLE as any)
    return { w, t, ...ctl }
  }
  it('一般同仁：表的列沒有管理員限定、沒有被藏的；匯出檔名是「全部功能」；欄位有看說明、沒有狀態欄', async () => {
    const { t } = await mkPanel({ admin: false, hidden: ['/v2/track'] })
    const rows = t.props('rows') as any[]
    expect(rows.length).toBeGreaterThan(100)
    expect(rows.some(r => r.key === '/v2/devkit' || r.key === '/v2/settings?st=cred' || r.key.startsWith('/v2/track'))).toBe(false)
    expect(t.props('exportName')).toBe('全部功能')
    expect((t.props('cols') as any[]).map(c => c.label)).toEqual(['編號', '名稱', '種類', '一句用途', '所屬組', '看說明'])
    expect(t.props('search')).toBe(false)
  })
  it('管理員：多一欄「狀態」，被藏的頁標「已隱藏」', async () => {
    const { t } = await mkPanel({ admin: true, hidden: ['/v2/track'] })
    const rows = t.props('rows') as any[]
    expect((t.props('cols') as any[]).map(c => c.label)).toContain('狀態')
    expect(rows.find(r => r.key === '/v2/track').state_t).toBe('已隱藏')
  })
  it('帶著關鍵字開：列只剩比對到的；點面板裡的連結會關面板', async () => {
    const { w, t } = await mkPanel({ admin: false }, '通知')
    const rows = t.props('rows') as any[]
    expect(rows.length).toBeGreaterThan(0)
    expect(rows.length).toBeLessThan(100)
    const a = document.createElement('a')
    w.element.querySelector('.box')!.appendChild(a)
    a.click()
    await flushPromises()
    expect(w.emitted('close')).toBeTruthy()
  })
  it('名稱欄與看說明欄的連結：名稱連到功能網址、有章節才連手冊', async () => {
    const { t } = await mkPanel({ admin: false })
    const cols = t.props('cols') as any[]
    const name = cols.find(c => c.label === '名稱')
    const man = cols.find(c => c.label === '看說明')
    const rows = t.props('rows') as any[]
    const hosts = rows.find(r => r.key === '/v2/hosts')
    expect(name.link(hosts)).toBe('/v2/hosts')
    expect(man.link(hosts)).toBe('/v2/manual?s=find-host')
    expect(man.link(rows.find(r => r.key === '/v2/track'))).toBe('/v2/manual?s=daily')
    expect(man.link(rows.find(r => r.key === '/v2/systems'))).toBeNull()
  })
})
