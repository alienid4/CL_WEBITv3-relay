// 2.118.0（W-U100）選單項目顯示／隱藏＋指定首頁：前端行為。
// 純函式（子路徑判斷、選單過濾、落地頁）、路由守門 middleware/navhide.global.ts、系統入口 resolveEntry（三種情況不重導）、
// 說明頁兩種身分、全站搜尋與頁內連結藏掉。後端存檔規則見 tests/asset_module/test_v2_nav_visibility.py。
import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { flushPromises, mount } from '@vue/test-utils'
import { computed, onMounted, ref, watch } from 'vue'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { V2_NAV } from '../composables/useNavV2'
import {
  CLOSED_PATH, ENTRY_PATH, LOCKED_ITEMS, filterHiddenGroups, isHiddenPath, navCatalog, navItemFor, resolveLanding, visibleItems,
} from '../utils/navVisibility'
import { disabledTarget, moduleForRoute } from '../utils/featureRoutes'

const FE = resolve(__dirname, '..')
const src = (p: string) => readFileSync(resolve(FE, p), 'utf8')
afterEach(() => vi.unstubAllGlobals())

describe('子路徑攔截：用選單項目的 match 前綴，不是只比入口網址', () => {
  it('2.1 被藏 → 主機履歷、資產頁等子路徑一起算被藏', () => {
    const h = ['/v2/hosts']
    expect(isHiddenPath('/v2/hosts', h)).toBe(true)
    expect(isHiddenPath('/v2/machine/SN1', h)).toBe(true)
    expect(isHiddenPath('/v2/asset/SN1/edit', h)).toBe(true)
    expect(isHiddenPath('/v2/hosts?tab=no_cia', h)).toBe(true)
    expect(isHiddenPath('/v2/systems', h)).toBe(false)
  })
  it('8.2 被藏 → /v2/golive/<序號> 也算；7.2 被藏 → /v2/inventory/matrix 也算；4.1 被藏 → 帶 ?tab= 也算', () => {
    expect(isHiddenPath('/v2/golive/SN9', ['/v2/audit'])).toBe(true)
    expect(isHiddenPath('/v2/inventory/matrix?tab=matrix', ['/v2/inventory/account'])).toBe(true)
    expect(isHiddenPath('/v2/incident?tab=health', ['/v2/incident'])).toBe(true)
    expect(isHiddenPath('/v2/incident/12', ['/v2/incident'])).toBe(true)
  })
  it('1.1（/v2）被藏只算 /v2 本身，不會把每一頁都當成 1.1', () => {
    expect(isHiddenPath('/v2', ['/v2'])).toBe(true)
    expect(isHiddenPath('/v2/', ['/v2'])).toBe(true)
    expect(isHiddenPath('/v2/hosts', ['/v2'])).toBe(false)
  })
  it('系統設定永遠不算被藏；不在選單裡的頁（說明頁、夜間速查）不受管', () => {
    expect(isHiddenPath('/v2/settings?st=nav', ['/v2/settings'])).toBe(false)
    expect(navItemFor(CLOSED_PATH)).toBeNull()
    expect(navItemFor('/v2/night')).toBeNull()
  })
})

describe('側邊選單過濾', () => {
  it('藏掉的項目拿掉，其他項目編號不動；整組都藏，組（標題）也拿掉', () => {
    const g = filterHiddenGroups(V2_NAV, ['/v2/storage', '/v2/vmadvice', '/v2/incident'])
    expect(g.find(x => x.no === '4')).toBeUndefined()                       // 4 事件應變只有一頁 → 整組不見
    const g5 = g.find(x => x.no === '5')!
    expect(g5.items.map(i => `${i.no} ${i.label}`)).toEqual(['5.1 機房平面圖'])   // 5.1 還是 5.1
    expect(g.find(x => x.no === '1')!.items[0].no).toBe('1.1')
  })
  it('系統設定就算被寫進隱藏清單也照樣顯示', () => {
    const g = filterHiddenGroups(V2_NAV, ['/v2/settings', '/v2/manual', '/v2/devkit'])
    expect(g.find(x => x.no === '⚙')!.items.map(i => i.to)).toEqual(['/v2/settings'])
    expect(LOCKED_ITEMS).toContain('/v2/settings')
  })
  it('程式裡沒有寫死要藏的頁：選單定義沒有 hidden 欄位，預設空清單＝全部顯示', () => {
    expect(src('composables/useNavV2.ts')).not.toMatch(/hidden\s*:/)
    expect(filterHiddenGroups(V2_NAV, [])).toBe(V2_NAV)
    expect(navCatalog().length).toBe(V2_NAV.reduce((n, g) => n + g.items.length, 0))
  })
})

describe('落地頁（不會無限重導）', () => {
  const admin = { isAdmin: true }
  const user = { isAdmin: false }
  it('情況一：1.1 被藏、沒指定首頁 → 第一個看得到的頁，不是 /v2', () => {
    const vis = visibleItems(V2_NAV, { hidden: ['/v2'], ...user })
    const t = resolveLanding(vis, null)
    expect(t.path).toBe('/v2/changes')
    expect(isHiddenPath(t.path, ['/v2'])).toBe(false)
  })
  it('情況二：指定首頁 2.1，之後 2.1 被藏 → 退回第一個看得到的頁', () => {
    expect(resolveLanding(visibleItems(V2_NAV, { hidden: ['/v2'], ...user }), '/v2/hosts').path).toBe('/v2/hosts')
    const t = resolveLanding(visibleItems(V2_NAV, { hidden: ['/v2', '/v2/hosts'], ...user }), '/v2/hosts')
    expect(t.path).not.toBe('/v2/hosts')
    expect(isHiddenPath(t.path, ['/v2', '/v2/hosts'])).toBe(false)
  })
  it('情況三：一般使用者只剩管理員頁 → 保底頁（說明頁 none=1），保底頁自己不受守門管', () => {
    const groups = [{ items: [{ to: '/v2/forecast', admin: true }, { to: '/v2/devkit', admin: true }, { to: '/v2', admin: false }] }]
    const vis = visibleItems(groups, { hidden: ['/v2'], ...user })
    expect(vis).toEqual([])
    expect(resolveLanding(vis, '/v2')).toEqual({ path: CLOSED_PATH, query: { none: '1' } })
    expect(visibleItems(groups, { hidden: ['/v2'], ...admin })).toEqual(['/v2/forecast', '/v2/devkit'])
  })
  it('功能模組關著的頁不當一般使用者的落地頁（跟外框選單同一套）', () => {
    const off = (to: string) => moduleForRoute(to) === 'dashboard'
    expect(resolveLanding(visibleItems(V2_NAV, { hidden: [], isAdmin: false, moduleOff: off }), null).path).toBe('/v2/risk')
  })
  it('系統入口 / 不歸任何功能開關；非管理員模組停用送系統入口（不轉圈）', () => {
    expect(ENTRY_PATH).toBe('/')
    expect(moduleForRoute(ENTRY_PATH)).toBeNull()
    expect(disabledTarget('dashboard', false).path).toBe(ENTRY_PATH)
  })
})

// ── 路由守門與系統入口：用替身把 Nuxt 的全域函式換掉 ──
let hidden: string[] = []
let home: string | null = null
let isAdminV = false
let loadFails = false
let previews: string[] = []
let offModules: string[] = []
// R1（審查必修 1）：模擬伺服器端「await 之後拿不到 Nuxt 執行環境」——下面這些 composable 替身只要在
// inCtx() 起的同步階段之外（＝第一個 await 之後）被呼叫就丟錯，跟本專案沒開 asyncContext 的真機一樣。
let ctxOn = true
const need = (name: string) => { if (!ctxOn) throw new Error(`[nuxt] ${name}() 在 await 之後才呼叫：拿不到 Nuxt 執行環境`) }
async function inCtx<T>(fn: () => Promise<T>): Promise<T> {
  ctxOn = true
  const p = fn()             // 同步階段：可以取 composable
  ctxOn = false              // 第一個 await 之後：再取就丟錯
  try { return await p } finally { ctxOn = true }
}
function stubNuxt() {
  const store = new Map<string, any>()
  vi.stubGlobal('useState', (k: string, init: () => any) => { need('useState'); if (!store.has(k)) store.set(k, ref(init())); return store.get(k) })
  vi.stubGlobal('computed', computed)
  vi.stubGlobal('defineNuxtRouteMiddleware', (fn: any) => fn)
  // navigateTo 在伺服器端也要 Nuxt 執行環境：await 之後要包在 nuxtApp.runWithContext 裡（實測不包會 500「[nuxt] instance unavailable」）
  vi.stubGlobal('navigateTo', (to: any) => { need('navigateTo'); return { redirect: to } })
  vi.stubGlobal('useNuxtApp', () => { need('useNuxtApp'); return { runWithContext: (fn: () => any) => { const prev = ctxOn; ctxOn = true; try { return fn() } finally { ctxOn = prev } } } })
  vi.stubGlobal('useAuth', () => { need('useAuth'); return { isAdmin: computed(() => isAdminV) } })
  vi.stubGlobal('useFeatureFlags', () => { need('useFeatureFlags'); return { ensureLoaded: async () => {}, isEnabled: (k: string) => !offModules.includes(k) } })
  vi.stubGlobal('useApi', () => { need('useApi'); return { apiFetch: async (url: string) => {
    if (url === '/api/v2/nav-visibility') { if (loadFails) throw new Error('500'); return { hidden, home } }
    if (url === '/api/v2/nav-layout') return { layout: null, can_edit: false }
    throw new Error(`unexpected ${url}`)
  } } })
}
beforeEach(() => { hidden = []; home = null; isAdminV = false; loadFails = false; previews = []; offModules = []; ctxOn = true })

async function guard(path: string) {
  const { useNavVisibility } = await import('../composables/useNavVisibility')
  vi.stubGlobal('useNavVisibility', () => { const v = useNavVisibility(); v.previews.value = previews; return v })
  const mw = (await import('../middleware/navhide.global')).default as any
  const [p, qs] = path.split('?')
  return inCtx(async () => mw({ path: p, fullPath: path, query: Object.fromEntries(new URLSearchParams(qs || '')) }))
}

describe('R1 必修 1：伺服器端 await 之後拿不到執行環境', () => {
  it('替身本身會抓到「await 之後才取 composable」（反向對照）', async () => {
    stubNuxt()
    await expect(inCtx(async () => { await Promise.resolve(); useApi() })).rejects.toThrow('await 之後')
    await expect(inCtx(async () => { useApi(); await Promise.resolve() })).resolves.toBeUndefined()
  })
  it('三個檔的 await 之後都沒有再呼叫 useXxx()（守門、系統入口、根網址）', () => {
    // 第一個真的 await（程式碼，不是註解裡的字）那一行之後
    const after = (s: string) => { const m = /\bawait [A-Za-z_(!]/.exec(s); return m ? (s.slice(s.indexOf('\n', m.index)).match(/\buse[A-Z]\w*\(/g) ?? []) : [] }
    expect(after(src('middleware/navhide.global.ts'))).toEqual([])
    const idx = src('pages/index.vue'); const mwPart = idx.slice(idx.indexOf('middleware: ['), idx.indexOf('}],'))
    expect(after(mwPart)).toEqual([])
    const comp = src('composables/useNavVisibility.ts')
    for (const fn of ['async function ensureLoaded', 'async function resolveEntry']) {
      const body = comp.slice(comp.indexOf(fn), comp.indexOf('\n  }\n', comp.indexOf(fn)))
      expect(after(body), fn).toEqual([])
    }
    // await 之後的 navigateTo 一律包在 runWithContext 裡
    for (const s of [src('middleware/navhide.global.ts'), mwPart]) {
      expect(s).toContain('useNuxtApp()')
      expect(s.match(/(?<!runWithContext\(\(\) => )navigateTo\(/g) ?? []).toEqual([])
    }
  })
  it('根網址的 middleware：同步取 nuxtApp／composable，await 後 navigateTo 包 runWithContext（照原始碼跑一次）', async () => {
    stubNuxt(); hidden = ['/v2']; home = '/v2/hosts'
    const idx = src('pages/index.vue')
    const body = idx.slice(idx.indexOf('middleware: [') + 'middleware: ['.length, idx.indexOf('}],') + 1)
      .replace(/\(to\)/, '(to: any)')
    const { useNavVisibility } = await import('../composables/useNavVisibility')
    vi.stubGlobal('useNavVisibility', useNavVisibility)
    const ts = await import('typescript')
    const js = ts.transpileModule(`export default ${body}`, { compilerOptions: { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.CommonJS } }).outputText
    const mod: any = { exports: {} }
    new Function('module', 'exports', js)(mod, mod.exports)
    const r = await inCtx(() => mod.exports.default({ query: {} }))
    expect(r).toEqual({ redirect: { path: '/v2/hosts', query: {} } })
  })
})

describe('路由守門 middleware/navhide.global.ts', () => {
  it('被藏的頁與它的子路徑 → 說明頁（帶原網址）；沒被藏、不在選單裡、系統設定 → 放行', async () => {
    stubNuxt(); hidden = ['/v2/hosts']
    expect(await guard('/v2/machine/SN1')).toEqual({ redirect: { path: CLOSED_PATH, query: { from: '/v2/machine/SN1' } } })
    expect(await guard('/v2/hosts')).toEqual({ redirect: { path: CLOSED_PATH, query: { from: '/v2/hosts' } } })
    expect(await guard('/v2/systems')).toBeUndefined()
    expect(await guard('/v2/night')).toBeUndefined()
    expect(await guard('/v2/settings?st=nav')).toBeUndefined()
    expect(await guard(`${CLOSED_PATH}?from=/v2/hosts`)).toBeUndefined()
  })
  it('管理員也先看到說明頁；按過「仍要預覽」才放行', async () => {
    stubNuxt(); hidden = ['/v2/hosts']; isAdminV = true
    expect((await guard('/v2/hosts'))?.redirect?.path).toBe(CLOSED_PATH)
    previews = ['/v2/hosts']
    expect(await guard('/v2/machine/SN1')).toBeUndefined()
    isAdminV = false                                 // 一般使用者就算狀態裡有預覽也不放行
    expect((await guard('/v2/machine/SN1'))?.redirect?.path).toBe(CLOSED_PATH)
  })
  it('設定讀不到 → 說明頁顯示錯誤（err=1），不當成全部顯示', async () => {
    stubNuxt(); loadFails = true
    expect(await guard('/v2/hosts')).toEqual({ redirect: { path: CLOSED_PATH, query: { err: '1', from: '/v2/hosts' } } })
  })
})

describe('系統入口 resolveEntry：三種情況都落在守門會放行的頁（不重導）', () => {
  async function entryThenGuard() {
    const { useNavVisibility } = await import('../composables/useNavVisibility')
    const t = await inCtx(() => useNavVisibility().resolveEntry())     // 跟根網址的 middleware 一樣：同步取、await 後不再取
    const full = t.query ? `${t.path}?${new URLSearchParams(t.query)}` : t.path
    return { t, again: await guard(full) }
  }
  it('首頁（1.1）被藏', async () => {
    stubNuxt(); hidden = ['/v2']
    const { t, again } = await entryThenGuard()
    expect(t.path).toBe('/v2/changes')
    expect(again).toBeUndefined()
  })
  it('指定的首頁後來被藏', async () => {
    stubNuxt(); hidden = ['/v2', '/v2/hosts']; home = '/v2/hosts'
    const { t, again } = await entryThenGuard()
    expect(t.path).not.toBe('/v2/hosts')
    expect(again).toBeUndefined()
  })
  it('指定首頁看得到就去首頁', async () => {
    stubNuxt(); hidden = ['/v2']; home = '/v2/hosts'
    expect((await entryThenGuard()).t.path).toBe('/v2/hosts')
  })
  it('一般使用者除系統設定外都被藏 → 落到系統設定（守門放行），不是被藏的頁', async () => {
    stubNuxt(); hidden = V2_NAV.flatMap(g => g.items.map(i => i.to)).filter(t => t !== '/v2/settings')
    const { t, again } = await entryThenGuard()
    expect(t.path).toBe('/v2/settings')
    expect(again).toBeUndefined()
  })
  it('設定讀不到 → 說明頁錯誤模式（不放出被藏的頁）', async () => {
    stubNuxt(); loadFails = true
    const { t, again } = await entryThenGuard()
    expect(t).toEqual({ path: CLOSED_PATH, query: { err: '1' } })
    expect(again).toBeUndefined()
  })
})

describe('R1 第 4 點：管理員的落地頁也跳過功能模組停用的頁', () => {
  const dashOff = (to: string) => moduleForRoute(to) === 'dashboard'
  it('管理員：1.1／1.2（今日概況模組）關掉 → 不選它們當落地頁', () => {
    const vis = visibleItems(V2_NAV, { hidden: [], isAdmin: true, moduleOff: dashOff })
    expect(vis).not.toContain('/v2')
    expect(resolveLanding(vis, '/v2').path).toBe('/v2/risk')       // 指定首頁剛好模組關著：一樣跳過
  })
  it('管理員：全部都不行（全被藏或模組關著）→ 落在系統設定，不是保底頁', () => {
    expect(visibleItems(V2_NAV, { hidden: [], isAdmin: true, moduleOff: () => true })).toEqual(['/v2/settings'])
    expect(resolveLanding(visibleItems(V2_NAV, { hidden: [], isAdmin: true, moduleOff: () => true }), null).path).toBe('/v2/settings')
  })
  it('系統入口：管理員＋模組關著，一樣落在看得到、沒關的頁（伺服器端環境規則照樣守）', async () => {
    stubNuxt(); isAdminV = true; offModules = ['dashboard']
    const { useNavVisibility } = await import('../composables/useNavVisibility')
    expect((await inCtx(() => useNavVisibility().resolveEntry())).path).toBe('/v2/risk')
  })
})

describe('R1 必修 3a：canSee 在設定沒載入／讀不到時一律 false（實掛元件，連結不出現）', () => {
  async function mkReal(state: 'none' | 'err' | string[]) {
    const store = new Map<string, any>()
    for (const [k, v] of Object.entries({ ref, computed, onMounted, watch })) vi.stubGlobal(k, v)
    vi.stubGlobal('useState', (k: string, init: () => any) => { if (!store.has(k)) store.set(k, ref(init())); return store.get(k) })
    vi.stubGlobal('useAuth', () => ({ isAdmin: computed(() => false) }))
    vi.stubGlobal('useFeatureFlags', () => ({ ensureLoaded: async () => {}, isEnabled: () => true }))
    vi.stubGlobal('useApi', () => ({ apiFetch: async () => ({ conflicts: 2, disagree: 0, rows: [], sources: {}, dates: {} }) }))
    const { useNavVisibility } = await import('../composables/useNavVisibility')
    vi.stubGlobal('useNavVisibility', useNavVisibility)
    if (state === 'err') useNavVisibility().error.value = '選單設定讀不到：500'
    else if (Array.isArray(state)) useNavVisibility().setResp({ hidden: state, home: null })
    const C = (await import('../components/v2/SourceCompare.vue')).default
    const w = mount(C, { props: { mkey: 'k1' }, global: { stubs: { InfoNote: { template: '<i />' }, V2Table: { template: '<div />' }, NuxtLink: { props: ['to'], template: '<a :href="to"><slot /></a>' } } } })
    await flushPromises()
    return { w, vis: useNavVisibility() }
  }
  it('還沒載入 → 連結不出現；載入後（沒藏）自動出現', async () => {
    const { w, vis } = await mkReal('none')
    expect(w.find('a.lnk').exists()).toBe(false)
    vis.setResp({ hidden: [], home: null }); await flushPromises()
    expect(w.find('a.lnk').exists()).toBe(true)
  })
  it('讀不到 → 連結不出現；載入且被藏 → 不出現；載入沒藏 → 出現', async () => {
    expect((await mkReal('err')).w.find('a.lnk').exists()).toBe(false)
    expect((await mkReal(['/v2/ciareg'])).w.find('a.lnk').exists()).toBe(false)
    expect((await mkReal([])).w.find('a.lnk').exists()).toBe(true)
  })
  it('系統設定永遠看得到（沒載入也是）', async () => {
    const { vis } = await mkReal('none')
    expect(vis.canSee('/v2/settings?st=nav')).toBe(true)
    expect(vis.canSee('/v2/hosts')).toBe(false)
  })
})

describe('R1 第 5 點：舊版網址先換算成新版再判斷（我的最愛、追蹤處理共用 canSee 裡同一支）', () => {
  it('/assets/<序號> → 2.1 主機查詢底下；2.1 被藏時舊網址也算看不到', async () => {
    const store = new Map<string, any>()
    vi.stubGlobal('computed', computed)
    vi.stubGlobal('useState', (k: string, init: () => any) => { if (!store.has(k)) store.set(k, ref(init())); return store.get(k) })
    vi.stubGlobal('useAuth', () => ({ isAdmin: computed(() => false) }))
    vi.stubGlobal('useFeatureFlags', () => ({ ensureLoaded: async () => {}, isEnabled: () => true }))
    vi.stubGlobal('useApi', () => ({ apiFetch: async () => ({}) }))
    const { useNavVisibility } = await import('../composables/useNavVisibility')
    const v = useNavVisibility()
    v.setResp({ hidden: ['/v2/hosts'], home: null })
    expect(v.canSee('/assets/SN1')).toBe(false)
    expect(v.canSee('/v2/machine/SN1')).toBe(false)
    v.setResp({ hidden: [], home: null })
    expect(v.canSee('/assets/SN1')).toBe(true)
  })
  it('兩處都只呼叫 canSee，不各自換算', () => {
    expect(src('layouts/default.vue')).not.toContain('v2LegacyTarget')
    expect(src('layouts/default.vue')).toContain('const favShown = (to: string) => canSee(to)')
    expect(src('pages/v2/track.vue')).toContain('canSee(row.link)')
    expect(src('composables/useNavVisibility.ts')).toContain('v2LegacyTarget(')
  })
})

describe('R1 第 6 點：要你處理的目標頁被藏 → 項目照列，按鈕位置改「未開放」小標（不可點）', () => {
  it('1.1 今日概況與 1.4 追蹤處理都有', () => {
    for (const f of ['pages/v2/index.vue', 'pages/v2/track.vue']) {
      const s = src(f)
      const i = s.indexOf('data-testid="todo-closed"')
      expect(i, f).toBeGreaterThan(-1)
      const tag = s.slice(s.lastIndexOf('<', i), s.indexOf('>', i) + 1)
      expect(tag, f).toMatch(/^<span v-else /)                      // 緊接在 canSee 連結後面的 v-else，不是按鈕或連結
      expect(s.slice(i, s.indexOf('</span>', i)), f).toContain('未開放')
    }
  })
})

describe('R1 必修 3b：2.x 外框側邊選單在設定沒載入時不顯示全部（實掛 layouts/v2.vue）', () => {
  async function mkLayout() {
    const store = new Map<string, any>()
    for (const [k, v] of Object.entries({ ref, computed, onMounted, watch })) vi.stubGlobal(k, v)
    vi.stubGlobal('useState', (k: string, init: () => any) => { if (!store.has(k)) store.set(k, ref(init())); return store.get(k) })
    vi.stubGlobal('useRoute', () => ({ path: '/v2/systems', fullPath: '/v2/systems', query: {} }))
    vi.stubGlobal('useToast', () => ({ toasts: ref([]), showToast: () => {} }))
    vi.stubGlobal('useApi', () => ({ apiFetch: async () => { throw new Error('沒有後端') } }))
    vi.stubGlobal('useAuth', () => ({ user: ref('alice'), level: ref('user'), logout: async () => {}, isAdmin: computed(() => false) }))
    vi.stubGlobal('useServerInfo', () => ({ authDisabled: ref(false), ensureLoaded: async () => {} }))
    vi.stubGlobal('useFeatureFlags', () => ({ flags: ref([]), isEnabled: () => true, ensureLoaded: async () => {} }))
    vi.stubGlobal('navigateTo', () => {})
    const resp = ref<any>(null); const error = ref('')
    vi.stubGlobal('useNavVisibility', () => ({
      resp, error, loaded: computed(() => !!resp.value), hidden: computed(() => resp.value?.hidden ?? []),
      ensureLoaded: async () => !!resp.value,
    }))
    const L = (await import('../layouts/v2.vue')).default
    const w = mount(L, { global: { stubs: { NuxtLink: { props: ['to'], template: '<a :href="to"><slot /></a>' }, V2Search: true, V2FeedbackNew: true } } })
    await flushPromises()
    return { w, resp, error }
  }
  const navText = (w: any) => w.find('nav.v2nav').text()
  it('還沒載入：選單一項都不出（不是全部顯示）；載入後才出來、被藏的不出', async () => {
    const { w, resp } = await mkLayout()
    expect(navText(w)).not.toContain('主機查詢')
    expect(navText(w)).not.toContain('系統設定')
    resp.value = { hidden: ['/v2/hosts'], home: null }; await flushPromises()
    expect(navText(w)).toContain('業務系統')
    expect(navText(w)).not.toContain('主機查詢')
  })
  it('讀不到：只留系統設定＋錯誤一行', async () => {
    const { w, error } = await mkLayout()
    error.value = '選單設定讀不到：500'; await flushPromises()
    expect(navText(w)).toContain('系統設定')
    expect(navText(w)).not.toContain('主機查詢')
    expect(w.find('[data-testid="nav-vis-err"]').text()).toContain('讀不到')
  })
})

describe('R1 第 7 點：錯誤頁主文固定中文，原始訊息收進「詳細」', () => {
  async function mkErr(error: any) {
    vi.stubGlobal('computed', computed)
    vi.stubGlobal('clearError', () => {})
    const E = (await import('../error.vue')).default
    return mount(E, { props: { error } })
  }
  it('500：標題「這一頁打不開」＋狀態碼；英文原文只在預設收合的詳細裡', async () => {
    const w = await mkErr({ statusCode: 500, message: 'Cannot read properties of undefined' })
    expect(w.find('[data-testid="error-title"]').text()).toBe('這一頁打不開')
    expect(w.text()).toContain('500')
    const d = w.find('[data-testid="error-detail"]')
    expect(d.element.tagName).toBe('DETAILS')
    expect(d.attributes('open')).toBeUndefined()
    expect(d.text()).toContain('Cannot read properties')
    expect(w.find('h1').text()).not.toMatch(/[A-Za-z]/)
  })
  it('404：一樣中文主文', async () => {
    const w = await mkErr({ statusCode: 404 })
    expect(w.find('[data-testid="error-title"]').text()).toBe('這一頁打不開')
    expect(w.text()).toContain('404')
    expect(w.find('[data-testid="error-detail"]').exists()).toBe(false)
  })
})

describe('說明頁 pages/v2/closed.vue', () => {
  async function mk(query: Record<string, string>, admin: boolean) {
    const allowed: string[] = []
    const navs: any[] = []
    for (const [k, v] of Object.entries({ ref, computed, onMounted, watch })) vi.stubGlobal(k, v)
    vi.stubGlobal('definePageMeta', () => {})
    vi.stubGlobal('useRoute', () => ({ query }))
    vi.stubGlobal('useAuth', () => ({ isAdmin: computed(() => admin) }))
    vi.stubGlobal('navigateTo', (to: any) => { navs.push(to) })
    vi.stubGlobal('useNavVisibility', () => ({ error: ref(''), allowPreview: (t: string) => allowed.push(t), ensureLoaded: async () => true }))
    const C = (await import('../pages/v2/closed.vue')).default
    const w = mount(C, { global: { stubs: { NuxtLink: { props: ['to'], template: '<a :href="to"><slot /></a>' } } } })
    await flushPromises()
    return { w, allowed, navs }
  }
  it('一般使用者：只有說明＋返回首頁，字面不寫「已關閉」', async () => {
    const { w } = await mk({ from: '/v2/machine/SN1' }, false)
    expect(w.text()).toContain('這一頁目前在這台系統沒有開放')
    expect(w.text()).toContain('2.1 主機查詢')
    expect(w.text()).not.toMatch(/已關閉|已停用/)
    expect(w.find('[data-testid="nav-closed-back"]').attributes('href')).toBe(ENTRY_PATH)
    expect(w.find('[data-testid="nav-closed-preview"]').exists()).toBe(false)
    expect(w.find('[data-testid="nav-closed-editor"]').exists()).toBe(false)
  })
  it('管理員：多「仍要預覽（僅管理員）」「到功能開關」；按預覽才記下並回原網址', async () => {
    const { w, allowed, navs } = await mk({ from: '/v2/machine/SN1' }, true)
    expect(w.find('[data-testid="nav-closed-editor"]').attributes('href')).toBe('/v2/settings?st=dev&sub=modules')
    expect(w.find('[data-testid="nav-closed-editor"]').text()).toBe('到功能開關')
    await w.find('[data-testid="nav-closed-preview"]').trigger('click')
    expect(allowed).toEqual(['/v2/hosts'])
    expect(navs).toEqual(['/v2/machine/SN1'])
  })
  it('保底頁（none=1）：只有一句話，沒有任何會再觸發重導的按鈕或連結', async () => {
    const { w } = await mk({ none: '1' }, false)
    expect(w.text()).toContain('目前沒有可使用的頁面，請聯絡管理員')
    expect(w.findAll('a').length + w.findAll('button').length).toBe(0)
  })
  it('外部網址不會被當成回去的地方', async () => {
    const { w } = await mk({ from: '//evil.example/x' }, true)
    expect(w.find('[data-testid="nav-closed-preview"]').exists()).toBe(false)
  })
})

describe('功能開關頁「頁面（只藏入口）」區 components/v2/PageVisibility.vue', () => {
  it('R1 必修 2：設定損壞 → 顯示一行「頁面設定損壞，目前全部顯示…」，照樣可以存（覆蓋修復）', async () => {
    const { w, puts } = await mkPV({ hidden: [], home: null, corrupted: true })
    expect(w.find('[data-testid="nav-vis-corrupted"]').text()).toBe('頁面設定損壞，目前全部顯示，重新設定後存檔即可修復')
    await w.find('[data-testid="vis-/v2/hosts"]').trigger('click'); await flushPromises()
    expect(puts[0].hidden).toEqual(['/v2/hosts'])
    expect(w.find('[data-testid="nav-vis-corrupted"]').exists()).toBe(false)
    expect((await mkPV({ hidden: [], home: null })).w.find('[data-testid="nav-vis-corrupted"]').exists()).toBe(false)
  })
  async function mkPV(state: { hidden: string[]; home: string | null; corrupted?: boolean }) {
    const puts: any[] = []
    for (const [k, v] of Object.entries({ ref, computed, onMounted, watch })) vi.stubGlobal(k, v)
    vi.stubGlobal('useToast', () => ({ showToast: () => {} }))
    vi.stubGlobal('useNavVisibility', () => ({ setResp: () => {} }))
    vi.stubGlobal('useApi', () => ({ apiFetch: async () => ({ ...state, can_edit: true }) }))
    vi.stubGlobal('useGuardedFetch', () => ({ guardedFetch: async (_u: string, o: any) => { puts.push(o.body); return { ...o.body, can_edit: true } } }))
    const C = (await import('../components/v2/PageVisibility.vue')).default
    const w = mount(C, { global: { stubs: { InfoNote: { template: '<i />' } } } })
    await flushPromises()
    return { w, puts }
  }
  it('逐頁列出（編號＋名稱）、警語在標題旁、系統設定固定顯示、沒有「全部顯示」一鍵', async () => {
    const { w } = await mkPV({ hidden: [], home: null })
    expect(w.text()).toContain('頁面（只藏入口）')
    expect(w.find('[data-testid="nav-vis-warn"]').text()).toBe('只藏入口，不是權限控管；要真的停用請用功能開關')
    expect(w.text()).toContain('2.1主機查詢')
    expect(w.find('[data-testid="vis-/v2/settings"]').exists()).toBe(false)
    expect(w.text()).not.toContain('全部顯示')
  })
  it('W-B122-FE(8)：功能開關頁有連到「選單管理」的連結（反方向 NavEditor 已有），只放連結不放說明句', async () => {
    const { w } = await mkPV({ hidden: [], home: null })
    const a = w.find('[data-testid="nav-editor-link"]')
    expect(a.exists()).toBe(true)
    expect(a.attributes('to')).toBe('/v2/settings?st=nav')
    expect(a.text()).toBe('選單管理 ›')
  })
  it('按一頁「隱藏」＝送整份清單＋目前程式的項目清單（給後端檢查）；藏到首頁時首頁改回預設', async () => {
    const { w, puts } = await mkPV({ hidden: [], home: '/v2/hosts' })
    await w.find('[data-testid="vis-/v2/hosts"]').trigger('click'); await flushPromises()
    expect(puts[0].hidden).toEqual(['/v2/hosts'])
    expect(puts[0].home).toBeNull()
    expect(puts[0].catalog.length).toBe(navCatalog().length)
  })
  it('整組開關：整組隱藏不含系統設定；勾選批次放回只放勾的', async () => {
    const { w, puts } = await mkPV({ hidden: [], home: null })
    await w.find('[data-testid="grp-toggle-⚙"]').trigger('click'); await flushPromises()
    expect(puts[0].hidden).toEqual(['/v2/manual', '/v2/devkit'])
    const r = await mkPV({ hidden: ['/v2', '/v2/changes'], home: null })
    await r.w.findAll('[data-testid="nav-hidden-list"] input')[0].setValue(true)
    await r.w.find('[data-testid="nav-restore"]').trigger('click'); await flushPromises()
    expect(r.puts[0].hidden).toEqual(['/v2/changes'])
  })
  it('首頁下拉只列一般使用者看得到的頁（不含被藏的、不含只給管理員的）', async () => {
    const { w } = await mkPV({ hidden: ['/v2'], home: null })
    const opts = w.findAll('[data-testid="nav-home"] option').map(o => o.attributes('value'))
    expect(opts).toContain('/v2/hosts')
    expect(opts).not.toContain('/v2')
    expect(opts).not.toContain('/v2/devkit')
  })
  it('放在功能開關頁上區、模組在下區；選單管理只留連結', () => {
    const m = src('components/v2/Modules.vue')
    expect(m.indexOf('<V2PageVisibility />')).toBeGreaterThan(-1)
    expect(m.indexOf('<V2PageVisibility />')).toBeLessThan(m.indexOf('data-testid="mod-sect"'))
    const ed = src('components/v2/NavEditor.vue')
    expect(ed).toContain('要隱藏頁面 → <NuxtLink to="/v2/settings?st=dev&sub=modules">功能開關</NuxtLink>')
    expect(ed).not.toContain("method: 'PUT', body: { hidden")
  })
})

describe('連到被藏頁的連結藏掉', () => {
  function stubVis(h: string[]) {
    vi.stubGlobal('useNavVisibility', () => ({ canSee: (to: any) => !isHiddenPath(typeof to === 'string' ? to : to?.path ?? '', h) }))
  }
  async function mkSource(h: string[]) {
    for (const [k, v] of Object.entries({ ref, computed, onMounted, watch })) vi.stubGlobal(k, v)
    stubVis(h)
    vi.stubGlobal('useApi', () => ({ apiFetch: async () => ({ conflicts: 2, disagree: 0, rows: [], sources: {}, dates: {} }) }))
    const C = (await import('../components/v2/SourceCompare.vue')).default
    const w = mount(C, { props: { mkey: 'k1' }, global: { stubs: { InfoNote: { template: '<i />' }, V2Table: { template: '<div />' }, NuxtLink: { props: ['to'], template: '<a :href="to"><slot /></a>' } } } })
    await flushPromises()
    return w
  }
  it('9.4 被藏：主機頁「9.4 彙整表比對」連結不出現；沒藏就有', async () => {
    expect((await mkSource([])).find('a.lnk').exists()).toBe(true)
    expect((await mkSource(['/v2/ciareg'])).find('a.lnk').exists()).toBe(false)
  })
  it('全站搜尋的功能清單（選單、頁籤、設定子頁）過濾被藏的頁：搜尋框與「全部功能」面板都走同一支判斷（U103；實際行為見 featureSearchUi.spec／featureIndex.spec）', () => {
    expect(src('components/v2/Search.vue')).toContain('visibleFeatures(featIndex, featCtx.value)')
    expect(src('components/v2/FeaturePanel.vue')).toContain('panelRows(entries, ctx.value')
    expect(src('composables/useFeatureCtx.ts')).toContain('const { canSee } = useNavVisibility()')
    expect(src('utils/featureSearch.ts')).toMatch(/!ctx\.canSee\(e\.to\) \|\| !ctx\.canSee\(e\.follows\)/)
  })
  it('側邊選單、我的最愛、首頁捷徑、追蹤處理都接上同一支判斷', () => {
    expect(src('layouts/v2.vue')).toContain('filterHiddenGroups(gs, navVis.hidden.value)')
    expect(src('layouts/v2.vue')).toContain(':to="ENTRY_PATH"')
    expect(src('layouts/default.vue')).toMatch(/fav\.favorites\.value\.filter\(favShown\)/)
    expect(src('pages/v2/index.vue')).toContain("v-if=\"canSee('/v2/incident')\"")
    expect(src('pages/v2/track.vue')).toContain('canSee(row.link)')
  })
  it('寫死導到 1.1（/v2）的地方全部改走系統入口', () => {
    for (const f of ['middleware/auth.global.ts', 'middleware/authz.global.ts', 'pages/login.vue', 'layouts/v2.vue', 'error.vue']) {
      expect(src(f), f).toContain('ENTRY_PATH')
      expect(src(f), f).not.toMatch(/navigateTo\('\/v2'\)|to="\/v2"/)
    }
    expect(src('pages/index.vue')).not.toContain("redirect: '/v2'")
    expect(src('pages/index.vue')).toContain('resolveEntry()')
    expect(src('pages/v2/track.vue')).not.toContain("origLink || '/v2'")
  })
})
