// U103 功能搜尋：索引的守門測試（防死連結、防漂移、防洩漏）＋比對規則。
// 設計與檢核：AI/設計_U103_功能搜尋_2026-12-16.md。這份測試不連網、不起 Nuxt，只讀原始碼與資料檔。
import { existsSync, readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { describe, expect, it } from 'vitest'
import { V2_NAV, V2_PINNED } from '../composables/useNavV2'
import { MANUAL_SECTIONS } from '../content/manual'
import { isHiddenPath } from '../utils/navVisibility'
import FEATURE_INDEX from '../content/featureIndex.json'
import FEATURE_SYNONYMS from '../content/featureSynonyms.json'
import {
  GENERIC_WORDS, buildFeatureIndex, buildSynonymMap, featureState, looksLikeIp, norm, panelRows, searchFeatureEntries, splitFeatureHits, visibleFeatures,
  type FeatureCtx, type FeatureEntry,
} from '../utils/featureSearch'

const FE = resolve(__dirname, '..')
const src = (p: string) => readFileSync(resolve(FE, p), 'utf8')
const ALL = buildFeatureIndex()
const RAW: any = FEATURE_INDEX
const pageFile = (path: string): string | null => {
  const base = path === '/v2' ? 'pages/v2/index.vue' : `pages${path}.vue`
  if (existsSync(resolve(FE, base))) return base
  const idx = `pages${path}/index.vue`
  return existsSync(resolve(FE, idx)) ? idx : null
}
/** 頁籤定義不在頁面檔本身（頁面只是把元件掛起來）的頁 */
const EXTRA_SRC: Record<string, string[]> = { '/v2/inventory/matrix': ['components/v2/AccountMatrix.vue'] }
const qOf = (to: string) => new URLSearchParams(to.split('?')[1] ?? '')

/** 一個「看得到」的使用者：預設全部看得到；hidden 是被頁面開關藏起來的選單項目、off 是停用的功能模組、flags 是明確開著的模組 */
function ctxOf(o: { admin?: boolean; hidden?: string[]; off?: string[]; flags?: string[] } = {}): FeatureCtx {
  return {
    isAdmin: !!o.admin,
    canSee: to => !isHiddenPath(to, o.hidden ?? []),
    moduleOn: k => !(o.off ?? []).includes(k),
    flagOn: k => (o.flags ?? []).includes(k),
  }
}
const top = (q: string, ctx = ctxOf({ admin: true, flags: ['file_transfer', 'vrops_api', 'whatsup_api', 'ad_ldap', 'ocp_api', 'storage_api'] })) =>
  searchFeatureEntries(q, visibleFeatures(ALL, ctx))
const names = (q: string, n = 5, ctx?: FeatureCtx) => top(q, ctx).slice(0, n).map(h => h.e.label)

describe('防死連結：索引每一條都對得到頁面檔', () => {
  it('選單每一項（含釘住的夜間速查）都在索引裡，而且對得到 pages/ 底下的頁面檔', () => {
    const navTos = [V2_PINNED.to, ...V2_NAV.flatMap(g => g.items.map(it => it.to))]
    const pages = ALL.filter(e => e.kind === 'page')
    expect(pages.map(e => e.to).sort()).toEqual([...navTos].sort())
    for (const to of navTos) expect(pageFile(to), `選單項目 ${to} 找不到頁面檔`).not.toBeNull()
  })
  it('索引檔登記的每一條頁籤／設定子頁：路徑對得到頁面檔、所屬頁是選單項目', () => {
    const tos = new Set([V2_PINNED.to, ...V2_NAV.flatMap(g => g.items.map(it => it.to))])
    for (const r of RAW.entries) {
      expect(pageFile(r.p), `${r.p}?${r.q} 找不到頁面檔`).not.toBeNull()
    }
    for (const e of ALL.filter(x => x.kind !== 'page')) {
      expect(tos.has(e.parent), `${e.id} 的所屬頁 ${e.parent} 不在選單裡（下架的功能留下幽靈條目？）`).toBe(true)
      expect(tos.has(e.follows), `${e.id} 的 fo ${e.follows} 不在選單裡`).toBe(true)
    }
  })
  it('pages 補充資料的每個路徑都是現行選單項目（下架的頁不留殘影）', () => {
    const tos = new Set([V2_PINNED.to, ...V2_NAV.flatMap(g => g.items.map(it => it.to))])
    for (const to of Object.keys(RAW.pages)) expect(tos.has(to), `${to} 已不在選單`).toBe(true)
  })
  it('頁籤值反向檢查：索引裡每個頁籤指向的值，必須在該頁原始碼裡找得到', () => {
    for (const r of RAW.entries) {
      const f = pageFile(r.p)!
      const s = [f, ...(EXTRA_SRC[r.p] ?? [])].map(src).join('\n')
      for (const [k, v] of new URLSearchParams(r.q)) {
        expect(s.includes(`'${v}'`) || s.includes(`"${v}"`) || s.includes(`\`${v}\``), `${r.p}?${r.q}：${f} 找不到 ${k}=${v}`).toBe(true)
      }
    }
  })
  it('手冊章節代號都存在（面板的「看說明」連結不是死的）', () => {
    const ids = new Set(MANUAL_SECTIONS.map(s => s.id))
    for (const e of ALL) if (e.manual) expect(ids.has(e.manual), `${e.id} 的手冊章節 ${e.manual} 不存在`).toBe(true)
  })
  it('編號不重複（同一條不會登記兩次）', () => {
    const ids = ALL.map(e => e.id)
    expect(new Set(ids).size).toBe(ids.length)
  })
})

describe('設定頁：每個設定子頁都要登記，管理員限定跟 settings.vue 對得上', () => {
  const st = src('pages/v2/settings.vue')
  const regions = [
    st.slice(st.indexOf('const BASE_TABS'), st.indexOf('const GROUPS')),
    st.slice(st.indexOf('const SUBS'), st.indexOf('const q = (k: string)')),
    st.slice(st.indexOf('const subs = computed'), st.indexOf('const sub = computed')),
    st.slice(st.indexOf('const TABS = computed'), st.indexOf('const GROUPS')),
  ]
  const keys = new Set(regions.flatMap(r => [...r.matchAll(/\{\s*k:\s*'(\w+)'/g)].map(m => m[1])))
  const registered = new Set(RAW.entries.filter((r: any) => r.p === '/v2/settings').flatMap((r: any) => { const q = new URLSearchParams(r.q); return [q.get('st'), q.get('sub')].filter(Boolean) }))
  it('settings.vue 的頁籤與子頁籤（BASE_TABS／SUBS／外部整合子頁）每一個都登記了', () => {
    expect(keys.size).toBeGreaterThan(30)
    for (const k of keys) expect(registered.has(k), `設定頁籤 ${k} 沒登記到 content/featureIndex.json`).toBe(true)
  })
  it('管理員限定：跟 settings.vue 的 ADMIN_ONLY 一致（外部整合頁本身非管理員也能看，只開放中繼匯入與儲存設備）', () => {
    const admin = new Set([...(/ADMIN_ONLY = new Set\(\[([^\]]*)\]/.exec(st)![1].matchAll(/'(\w+)'/g))].map(m => m[1]))
    for (const e of ALL.filter(x => x.kind === 'setting')) {
      const q = qOf(e.to)
      if (q.has('sub')) continue
      const k = q.get('st')!
      expect(e.admin, `設定頁 ${k} 的管理員限定跟 settings.vue 不一致`).toBe(k === 'integrations' ? false : admin.has(k))
    }
  })
  it('功能模組代號跟 settings.vue 用的一致', () => {
    for (const f of new Set(ALL.map(e => e.flag).filter(Boolean))) expect(st.includes(`'${f}'`), `settings.vue 找不到功能模組 ${f}`).toBe(true)
  })
  it('子頁繼承設定頁的管理員限定與功能模組，不另寫', () => {
    const e = (id: string) => ALL.find(x => x.id === `/v2/settings?${id}`)!
    expect(e('st=identity&sub=schedule').admin).toBe(true)      // 收集身分整頁管理員限定 → 子頁繼承
    expect(e('st=notify&sub=teams').admin).toBe(false)
    expect(e('st=notify&sub=eosfollow').admin).toBe(true)       // 子頁自己標管理員
    expect(e('st=integrations&sub=relay').admin).toBe(false)
    expect(e('st=integrations&sub=vrops').flag).toBe('vrops_api')
  })
})

describe('頁籤正向檢查：新頁籤沒登記就紅（盡力抓：各頁 TABS 類常數裡的 k）', () => {
  // 刻意不收錄的頁籤（每個要寫理由）；清單只能減不能加
  const SKIP: Record<string, string[]> = {
    '/v2/hosts': ['all', 'physical', 'vm', 'stale', 'no_cia', 'mgmt', 'core', 'missing', 'onboarded', 'vip', 'more'],   // 主機清單的篩選頁籤（名稱與筆數由後端回傳）
    '/v2/datacenter': ['storage', 'excel'],      // 隱藏頁籤（舊網址轉進來用），不在畫面上
    '/v2/storage': ['more'],                     // 「更多」收合鈕，不是頁籤
  }
  const BLOCK = /^\s*(?:const|let)\s+(TABS|ALL_TABS|MORE_TABS|EXTRA_TABS|HIDDEN_TABS|EXTRA|RECORDS|MORE|VIEWS|FB_TABS)\b/
  function tabKeys(s: string): string[] {
    const lines = s.split('\n')
    const out: string[] = []
    for (let i = 0; i < lines.length; i++) {
      if (!BLOCK.test(lines[i])) continue
      let blk = lines[i]
      let depth = (lines[i].match(/\[/g) ?? []).length - (lines[i].match(/\]/g) ?? []).length
      let j = i
      while (depth > 0 && j + 1 < lines.length && j - i < 25) { j++; blk += `\n${lines[j]}`; depth += (lines[j].match(/\[/g) ?? []).length - (lines[j].match(/\]/g) ?? []).length }
      for (const m of blk.matchAll(/\{\s*k:\s*'([\w-]+)'\s*,\s*label:/g)) out.push(m[1])
      i = j
    }
    return out
  }
  const navItems = V2_NAV.flatMap(g => g.items)
  it('選單各頁的頁籤（TABS 類常數）都在索引裡（或明列為刻意不收）', () => {
    const missing: string[] = []
    for (const it of navItems) {
      if (it.to === '/v2/settings') continue
      const f = pageFile(it.to)
      if (!f) continue
      const registeredVals = new Set(ALL.filter(e => e.kind === 'tab' && e.parent === it.to).flatMap(e => [...qOf(e.to).values()]))
      for (const k of tabKeys(src(f))) {
        if (!registeredVals.has(k) && !(SKIP[it.to] ?? []).includes(k)) missing.push(`${it.to} ${k}`)
      }
    }
    expect(missing, `這些頁籤還沒登記到 content/featureIndex.json：\n${missing.join('\n')}`).toEqual([])
  })
})

describe('關鍵字品質與機敏：不放泛用詞、不放真實位址', () => {
  const all = [...RAW.entries.map((e: any) => ({ id: `${e.p}?${e.q}`, kw: e.k ?? [], d: e.d ?? '', n: e.n })), ...Object.entries(RAW.pages).map(([to, m]: any) => ({ id: to, kw: m.k ?? [], d: m.d ?? '', n: to }))]
  it('關鍵字不可以是泛用詞（查詢、管理、設定、報表、清單、資料、系統…）', () => {
    for (const x of all) for (const k of x.kw) expect(GENERIC_WORDS.includes(norm(k)), `${x.id} 的關鍵字「${k}」是泛用詞，會污染排序`).toBe(false)
    for (const g of (FEATURE_SYNONYMS as any).groups as string[][]) for (const w of g) expect(GENERIC_WORDS.includes(norm(w)), `同義詞「${w}」是泛用詞`).toBe(false)
  })
  it('關鍵字、用途、名稱不含 IP、網址、主機名樣子、帳號或維運細節', () => {
    const bad = /\d{1,3}(\.\d{1,3}){3}|https?:\/\/|\.(com|net|org|local|corp|lan)\b|[\w.-]+@[\w.-]+|password\s*[:=]|secret|token/i
    const blob = [...all.flatMap(x => [x.n, x.d, ...x.kw]), ...((FEATURE_SYNONYMS as any).groups as string[][]).flat()]
    for (const s of blob) expect(bad.test(s), `「${s}」像真實位址或機敏字串`).toBe(false)
  })
  it('每條至少有名稱；頁籤與設定子頁的名稱不為空', () => {
    for (const e of ALL) expect(e.label.trim().length, e.id).toBeGreaterThan(0)
  })
})

describe('同義詞與比對規則（設計檔列的試用輸入）', () => {
  it('「密碼」→ 收集憑證', () => { expect(names('密碼', 3)).toContain('收集憑證') })
  it('「到期」→ 到期預警在最前面幾名；憑證盤點、EOS 也找得到', () => {
    const n = names('到期', 12)
    expect(n).toContain('到期預警')
    expect(n.some(x => x.includes('憑證'))).toBe(true)
  })
  it('「匯入 CIA」→ 資料匯入排第一（兩個詞都要命中，不限順序）', () => {
    expect(names('匯入 CIA', 1)).toEqual(['資料匯入'])
    expect(names('cia 匯入', 1)).toEqual(['資料匯入'])
  })
  it('「靜默」「盤中」→ Teams 通知（含盤中靜默時段）', () => {
    expect(names('靜默', 2).join()).toContain('Teams 通知')
    expect(names('盤中', 3).join()).toContain('Teams 通知')
  })
  it('「合規」→ 第一列是帳號合規矩陣（頁籤）', () => { expect(top('合規')[0].e.label).toBe('帳號合規矩陣') })
  it('「rvtools」「匯入」→ 資料匯入', () => {
    expect(names('rvtools', 2)).toContain('資料匯入')
    expect(names('匯入', 2)).toContain('資料匯入')
  })
  it('名稱完全相同 > 名稱開頭 > 名稱包含 > 關鍵字 > 脈絡', () => {
    const hits = top('資料匯入')
    expect(hits[0].tier).toBe(1)
    const t = (q: string, label: string) => top(q).find(h => h.e.label === label)!.tier
    expect(t('每日', '每日檢查')).toBe(2)
    expect(t('合規', '帳號合規矩陣')).toBe(3)
    expect(t('晨檢', '每日檢查')).toBe(4)
    expect(t('xserve', '每日檢查')).toBe(5)
  })
  it('功能編號完全相同 → 該頁置頂（7.2 帳號盤點在第一列）', () => {
    const h = top('7.2')
    expect(h[0].e.label).toBe('帳號盤點')
    expect(h[0].tier).toBe(0)
  })
  it('大小寫、全半形、多餘空白先正規化；多詞倒序也找得到', () => {
    expect(names('ＲＶＴＯＯＬＳ', 2)).toContain('資料匯入')
    expect(names('  Teams   通知  ', 2).join()).toContain('Teams 通知')
    expect(names('矩陣 合規', 1)).toEqual(['帳號合規矩陣'])
  })
  it('完全不相干的詞＝0 筆；不做模糊比對（打錯字找不到）', () => {
    expect(top('zzzqqq')).toEqual([])
    expect(top('匯人')).toEqual([])
  })
  it('同義詞只做整詞展開：加詞改資料檔就好，不用改程式', () => {
    const m = buildSynonymMap({ groups: [['茄子', '資料匯入']] })
    expect(searchFeatureEntries('茄子', ALL, m)[0].e.label).toBe('資料匯入')
  })
})

describe('排序：誰排前面', () => {
  it('輸入像 IP（三個點以上）或網段：功能不插隊', () => {
    expect(looksLikeIp('10.99.1.18')).toBe(true)
    expect(looksLikeIp('10.99.1.')).toBe(true)
    expect(looksLikeIp('10.99.0.0/24')).toBe(true)
    expect(looksLikeIp('7.2')).toBe(false)
    expect(looksLikeIp('10.99.1')).toBe(false)
    expect(looksLikeIp('web01')).toBe(false)
    const hits = top('10.99.1.18')
    expect(splitFeatureHits(hits, { ip: true }).strong).toEqual([])
  })
  it('全部模式：只有編號／名稱完全相同／名稱開頭相同才置頂，最多 3 筆；關鍵字命中排在後面', () => {
    const { strong, weak } = splitFeatureHits(top('每日'), { ip: false })
    expect(strong.length).toBeLessThanOrEqual(3)
    expect(strong.every(h => h.tier <= 2)).toBe(true)
    expect(weak.every(h => h.tier >= 3 || strong.length >= 3)).toBe(true)
    const kwOnly = splitFeatureHits(top('晨檢'), { ip: false })
    expect(kwOnly.strong).toEqual([])
  })
})

describe('權限與頁面開關：看不到的跟查無一樣', () => {
  it('頁面開關藏起來的頁（含它的頁籤、屬於它的設定子頁）不出現在搜尋結果', () => {
    const ctx = ctxOf({ admin: true, hidden: ['/v2/dailycheck'] })
    const v = visibleFeatures(ALL, ctx)
    expect(v.some(e => e.to === '/v2/dailycheck')).toBe(false)
    expect(v.some(e => e.to.startsWith('/v2/dailycheck?'))).toBe(false)
    expect(v.some(e => e.id.startsWith('/v2/settings?st=dailycheck'))).toBe(false)     // 屬於 1.5 的設定子頁一起藏
    expect(names('每日檢查', 10, ctx).some(n => n.includes('每日檢查'))).toBe(false)
    expect(v.some(e => e.id === '/v2/settings?st=notify')).toBe(true)                   // 其他設定頁不受影響
  })
  it('沒藏的時候打「每日檢查」找得到頁與它的設定子頁', () => {
    expect(names('每日檢查', 10, ctxOf({ admin: true })).join()).toContain('每日檢查')
  })
  it('頁面開關設定還沒載入／讀不到（canSee 全 false）→ 一條都不出現，不當成全部顯示', () => {
    const none: FeatureCtx = { ...ctxOf({ admin: true }), canSee: () => false }
    expect(visibleFeatures(ALL, none)).toEqual([])
  })
  it('一般同仁看不到管理員限定的頁與設定子頁；管理員看得到', () => {
    const user = ctxOf()
    const adm = ctxOf({ admin: true, flags: [] })
    expect(names('收集憑證', 3, user)).not.toContain('收集憑證')
    expect(names('密碼', 5, user)).not.toContain('收集憑證')
    expect(names('收集憑證', 3, adm)).toContain('收集憑證')
    expect(top('趨勢預警（影子）', user).some(h => h.e.to === '/v2/forecast')).toBe(false)
    expect(top('開發協作', user)).toEqual([])
    expect(top('開發協作', adm)[0].e.to).toBe('/v2/devkit')
  })
  it('設定頁籤要的功能模組沒開（例：外部整合的 Aria）→ 整條不出現', () => {
    expect(names('aria', 5, ctxOf({ admin: true, flags: [] })).join()).not.toContain('Aria Operations')
    expect(names('aria', 5, ctxOf({ admin: true, flags: ['vrops_api'] })).join()).toContain('Aria Operations')
  })
  it('功能模組停用（例：憑證盤點用的憑證模組沒有、資料匯入模組 off）→ 搜尋不出現；管理員在面板看得到「模組停用」', () => {
    const ctx = ctxOf({ admin: true, off: ['import'] })
    expect(visibleFeatures(ALL, ctx).some(e => e.id === '/v2/settings?st=import')).toBe(false)
    const row = panelRows(ALL, ctx).find(r => r.key === '/v2/settings?st=import')!
    expect(row.state_t).toBe('模組停用')
  })
  it('索引全部條目逐條過判斷：沒有任何一條會丟錯、狀態只會是 ok／hidden／off／null', () => {
    for (const c of [ctxOf(), ctxOf({ admin: true }), ctxOf({ admin: true, hidden: V2_NAV.flatMap(g => g.items.map(i => i.to)), off: ['import', 'documents', 'segments', 'activity', 'dashboard', 'assets', 'golive'] })]) {
      for (const e of ALL) expect([ 'ok', 'hidden', 'off', null ]).toContain(featureState(e, c))
    }
  })
})

describe('「全部功能」面板的列＝這個人看得到的列（匯出就是這份）', () => {
  const rowsOf = (c: FeatureCtx, q = '') => panelRows(ALL, c, q)
  it('一般同仁：沒有管理員限定、沒有被藏的、沒有停用的', () => {
    const c = ctxOf({ hidden: ['/v2/track'], off: ['import'] })
    const r = rowsOf(c)
    expect(r.length).toBeGreaterThan(100)
    expect(r.some(x => x.key.startsWith('/v2/track'))).toBe(false)
    expect(r.some(x => x.key === '/v2/devkit' || x.key === '/v2/forecast')).toBe(false)
    expect(r.some(x => x.key === '/v2/settings?st=cred')).toBe(false)
    expect(r.every(x => x.state === 'ok' && x.state_t === '')).toBe(true)
  })
  it('管理員：多看到被藏的（標「已隱藏」）與管理員限定的（標「管理員限定」）', () => {
    const c = ctxOf({ admin: true, hidden: ['/v2/track'], flags: [] })
    const r = rowsOf(c)
    expect(r.find(x => x.key === '/v2/track')!.state_t).toBe('已隱藏')
    expect(r.find(x => x.key === '/v2/devkit')!.state_t).toBe('管理員限定')
    expect(r.find(x => x.key === '/v2/hosts')!.state_t).toBe('')
  })
  it('搜尋後的列＝同一批裡比對到的（有輸入依命中強度排序）；沒輸入照選單順序', () => {
    const c = ctxOf()
    const q = rowsOf(c, '通知')
    expect(q.length).toBeGreaterThan(0)
    expect(q.length).toBeLessThan(rowsOf(c).length)
    const base = rowsOf(c)
    expect(base[0].key).toBe('/v2/night')                         // 釘在最上面的夜間速查先，其後 1.1…
    expect(base[1].key).toBe('/v2')
  })
  it('編號欄可排序：10.1 排在 2.1 後面（不是字串排序）', () => {
    const r = rowsOf(ctxOf())
    const k = (key: string) => r.find(x => x.key === key)!.noKey
    expect(k('/v2/hosts') < k('/v2/report')).toBe(true)
    expect(k('/v2/dist') > k('/v2/report')).toBe(true)
  })
  it('有說明章節的列才有「看說明」', () => {
    const r = rowsOf(ctxOf())
    expect(r.find(x => x.key === '/v2/hosts')!.manual_t).toBe('看說明')
    expect(r.find(x => x.key === '/v2/forecast')).toBeUndefined()
  })
})

describe('資料檔結構', () => {
  it('同義詞每組至少兩個詞', () => {
    for (const g of (FEATURE_SYNONYMS as any).groups as string[][]) expect(g.length).toBeGreaterThanOrEqual(2)
  })
  it('頁籤與設定子頁的條目數與設計相符（頁 37、其餘登記在索引檔）', () => {
    const pages = ALL.filter((e: FeatureEntry) => e.kind === 'page')
    expect(pages.length).toBe(V2_NAV.flatMap(g => g.items).length + 1)
    expect(ALL.length).toBeGreaterThan(pages.length + 100)
  })
})
