// U103 功能搜尋：功能索引（頁＋頁籤＋設定子頁）、同義詞比對、排序、這個人看不看得到。純函式（不碰 Nuxt），方便測試。
// 邊界（裁判 2026-12-16）：索引是前端靜態資料，只有功能名稱、路徑、中性關鍵字；權限以後端 API 為準。
// 日後若選單改由後端下發，索引（content/featureIndex.json、content/featureSynonyms.json）一起搬。
// 提醒：頁面開關只藏入口、不是停用；要真的停用敏感功能請用功能模組開關（後端會擋）。
import { V2_NAV, V2_PINNED } from '~/composables/useNavV2'
import { navItemFor } from '~/utils/navVisibility'
import { moduleForRoute } from '~/utils/featureRoutes'
import FEATURE_INDEX from '~/content/featureIndex.json'
import FEATURE_SYNONYMS from '~/content/featureSynonyms.json'

export type FeatureKind = 'page' | 'tab' | 'setting'
export const KIND_LABEL: Record<FeatureKind, string> = { page: '頁', tab: '頁籤', setting: '設定子頁' }

export interface FeatureEntry {
  id: string; no: string; label: string; to: string; group: string; kind: FeatureKind
  kw: string[]; desc: string; manual: string
  /** 管理員限定（頁：選單的 admin；設定子頁：索引檔標的，子頁沒標就繼承同一個設定頁） */
  admin: boolean
  /** 要先開的功能模組代號（設定頁籤）；沒開就整條不出現 */
  flag: string
  /** 所屬頁（選單項目的路徑）；那頁被頁面開關藏起來就一起不出現 */
  parent: string
  parentLabel: string
  follows: string
  /** 名稱以外還能比對的脈絡：所屬頁名、組名、上層設定頁名 */
  ctx: string
}

interface RawEntry { p: string; q: string; n: string; k?: string[]; d?: string; m?: string; a?: boolean; f?: string; fo?: string }
interface RawIndex { pages: Record<string, { k?: string[]; d?: string; m?: string }>; entries: RawEntry[] }

/** 泛用詞：放進關鍵字會讓幾乎每條都命中、把排序污染掉（測試會擋） */
export const GENERIC_WORDS = ['查詢', '管理', '設定', '報表', '清單', '資料', '系統', '功能', '頁面', '列表', '查看', '檢視', '總覽']

/** 全半形、大小寫、多餘空白一律先正規化（NFKC：全形英數、全形空白都變半形） */
export function norm(s: string): string {
  return (s ?? '').normalize('NFKC').toLowerCase().replace(/\s+/g, ' ').trim()
}

/** 選單（含釘在最上面的夜間速查）＋索引檔 → 全部功能。「頁」這一層完全由選單產生。 */
export function buildFeatureIndex(raw: RawIndex = FEATURE_INDEX as unknown as RawIndex): FeatureEntry[] {
  const out: FeatureEntry[] = []
  const groupOf = new Map<string, string>()
  const addPage = (no: string, label: string, to: string, group: string, admin: boolean) => {
    const meta = raw.pages[to] ?? {}
    groupOf.set(to, group)
    out.push({ id: to, no, label, to, group, kind: 'page', kw: meta.k ?? [], desc: meta.d ?? '', manual: meta.m ?? '', admin, flag: '', parent: to, parentLabel: label, follows: to, ctx: `${group}` })
  }
  addPage(V2_PINNED.no, V2_PINNED.label, V2_PINNED.to, V2_PINNED.label, !!V2_PINNED.admin)
  for (const g of V2_NAV) for (const it of g.items) addPage(it.no, it.label, it.to, g.label, !!it.admin)
  const navLabel = new Map<string, string>(V2_NAV.flatMap(g => g.items.map(it => [it.to, it.label] as [string, string])))
  navLabel.set(V2_PINNED.to, V2_PINNED.label)
  // 設定頁（st=xxx）的條目，給子頁（st=xxx&sub=yyy）繼承管理員限定／功能模組／說明
  const baseOf = new Map<string, FeatureEntry>()
  const pending: FeatureEntry[] = []
  for (const r of raw.entries) {
    const item = navItemFor(r.p)
    const parent = item?.to ?? r.p
    const parentPage = out.find(e => e.id === parent)
    const sp = new URLSearchParams(r.q)
    const isSub = r.p === '/v2/settings' && sp.has('sub')
    const base = isSub ? baseOf.get(`st=${sp.get('st')}`) : undefined
    const e: FeatureEntry = {
      id: `${r.p}?${r.q}`, no: parentPage?.no ?? item?.no ?? '', label: r.n, to: `${r.p}?${r.q}`,
      group: parentPage?.group ?? '', kind: r.p === '/v2/settings' ? 'setting' : 'tab',
      kw: r.k ?? [], desc: r.d ?? '', manual: r.m ?? base?.manual ?? parentPage?.manual ?? '',
      admin: r.a === true || (r.a === undefined && !!base?.admin) || !!parentPage?.admin,
      flag: r.f ?? base?.flag ?? '', parent, parentLabel: navLabel.get(parent) ?? '', follows: r.fo ?? parent,
      ctx: [navLabel.get(parent) ?? '', parentPage?.group ?? '', base?.label ?? ''].filter(Boolean).join(' '),
    }
    if (r.p === '/v2/settings' && !isSub) baseOf.set(r.q, e)
    pending.push(e)
  }
  return [...out, ...pending]
}

// ===== 同義詞 =====
type SynGroups = { groups: string[][] }
export function buildSynonymMap(raw: SynGroups = FEATURE_SYNONYMS as SynGroups): Map<string, string[]> {
  const m = new Map<string, string[]>()
  for (const g of raw.groups) {
    const all = g.map(norm)
    for (const w of all) m.set(w, [...new Set([...(m.get(w) ?? []), ...all])])
  }
  return m
}
const DEFAULT_SYN = buildSynonymMap()

// ===== 這個人看不看得到 =====
export interface FeatureCtx {
  isAdmin: boolean
  /** 頁面開關：跟選單、路由守門同一支（useNavVisibility().canSee）；設定沒載入／讀不到＝不能看 */
  canSee: (to: string) => boolean
  /** 功能模組開著嗎（useFeatureFlags().isEnabled） */
  moduleOn: (key: string) => boolean
  /** 設定頁籤要的功能模組有沒有明確開著 */
  flagOn: (key: string) => boolean
}
/** ok＝看得到；hidden＝被頁面開關藏起來；off＝功能模組停用；null＝這個人完全看不到（管理員限定、模組沒開），跟查無一樣 */
export type FeatureState = 'ok' | 'hidden' | 'off' | null

function moduleOf(to: string): string | null {
  const u = new URL(to, 'http://x.invalid')
  return moduleForRoute(u.pathname, Object.fromEntries(u.searchParams))
}

export function featureState(e: FeatureEntry, ctx: FeatureCtx): FeatureState {
  if (e.admin && !ctx.isAdmin) return null
  if (e.flag && !ctx.flagOn(e.flag)) return null
  if (!ctx.canSee(e.to) || !ctx.canSee(e.follows)) return 'hidden'
  for (const t of [e.to, e.follows]) {
    const k = moduleOf(t)
    if (k && !ctx.moduleOn(k)) return 'off'
  }
  return 'ok'
}

/** 搜尋框用：只留「現在點得進去」的 */
export function visibleFeatures(entries: FeatureEntry[], ctx: FeatureCtx): FeatureEntry[] {
  return entries.filter(e => featureState(e, ctx) === 'ok')
}

// ===== 比對與排序 =====
/** 命中強度（小＝強）：0 編號完全相同、1 名稱完全相同、2 名稱開頭相同、3 名稱包含、4 關鍵字完全相同、5 關鍵字包含、6 所屬頁／組名包含 */
export const TIER = { NO: 0, NAME_EQ: 1, NAME_START: 2, NAME_HAS: 3, KW_EQ: 4, KW_HAS: 5, CTX: 6 } as const
export interface FeatureHit { e: FeatureEntry; tier: number; sum: number }

function tierOf(t: string, p: { no: string; name: string; kw: string[]; ctx: string }): number {
  if (p.no === t) return TIER.NO
  if (p.name === t) return TIER.NAME_EQ
  if (p.name.startsWith(t)) return TIER.NAME_START
  if (p.name.includes(t)) return TIER.NAME_HAS
  if (p.kw.some(k => k === t)) return TIER.KW_EQ
  if (p.kw.some(k => k.includes(t))) return TIER.KW_HAS
  if (p.ctx.includes(t)) return TIER.CTX
  return Infinity
}

const KIND_ORDER: Record<FeatureKind, number> = { page: 0, tab: 1, setting: 2 }

/** 空白拆詞，每個詞都要命中（不限順序）；同義詞整組展開；只做子字串，不做模糊比對。 */
export function searchFeatureEntries(q: string, entries: FeatureEntry[], syn: Map<string, string[]> = DEFAULT_SYN): FeatureHit[] {
  const tokens = norm(q).split(' ').filter(Boolean)
  if (!tokens.length) return []
  // 使用者打的字原樣比對；同義詞只算「關鍵字」那一層（最強也只到 KW_EQ），不會比使用者打的原字更靠前
  const alts = tokens.map(t => ({ lit: t, syn: (syn.get(t) ?? []).filter(w => w !== t) }))
  const hits: (FeatureHit & { i: number })[] = []
  entries.forEach((e, i) => {
    const p = { no: norm(e.no), name: norm(e.label), kw: e.kw.map(norm), ctx: norm(e.ctx) }
    let worst = 0
    let sum = 0
    for (const a of alts) {
      const best = Math.min(tierOf(a.lit, p), ...a.syn.map(w => Math.max(tierOf(w, p), TIER.KW_EQ)))
      if (best === Infinity) return
      worst = Math.max(worst, best)
      sum += best
    }
    hits.push({ e, tier: worst, sum, i })
  })
  hits.sort((x, y) => x.tier - y.tier || x.sum - y.sum || KIND_ORDER[x.e.kind] - KIND_ORDER[y.e.kind] || x.i - y.i)
  return hits.map(({ e, tier, sum }) => ({ e, tier, sum }))
}

/** 輸入看起來是 IP（三個點以上）或網段（CIDR）：這時主機與網段一律在前，功能不插隊（半夜查告警 IP） */
export function looksLikeIp(q: string): boolean {
  const v = norm(q)
  return /^\d{1,3}(\.\d{0,3}){3,}/.test(v) || /^\d{1,3}(\.\d{1,3}){0,3}\/\d{1,2}$/.test(v)
}

/** 全部模式：只有「編號完全相同／名稱完全相同／名稱開頭相同」才置頂，最多 3 筆；其餘排在主機、系統後面 */
export const TOP_MAX = 3
export const FEATURE_MAX = 8
export function splitFeatureHits(hits: FeatureHit[], opts: { ip: boolean }): { strong: FeatureHit[]; weak: FeatureHit[] } {
  if (opts.ip) return { strong: [], weak: hits }
  const strong = hits.filter(h => h.tier <= TIER.NAME_START).slice(0, TOP_MAX)
  const weak = hits.filter(h => !strong.includes(h))
  return { strong, weak }
}

// ===== 全部功能面板 =====
export interface PanelRow {
  key: string; no: string; noKey: string; name: string; to: string; kind: FeatureKind; kind_t: string
  desc: string; group: string; manual: string; manual_t: string; state: string; state_t: string
}
const STATE_T: Record<string, string> = { hidden: '已隱藏', off: '模組停用' }

function noKey(no: string): string {
  const m = /^(\d+)(?:\.(\d+))?$/.exec(no)
  return m ? `${m[1].padStart(3, '0')}.${(m[2] ?? '0').padStart(3, '0')}` : `999.${no}`
}

/** 面板的列：一般同仁只有「現在點得進去」的；管理員多看到被藏／停用的（加標記）。匯出就是這份列，所以匯出不會多出這個人看不到的東西。
 *  有輸入就依比對強度排序，沒有就照選單順序。 */
export function panelRows(entries: FeatureEntry[], ctx: FeatureCtx, q = ''): PanelRow[] {
  const pool: { e: FeatureEntry; st: FeatureState }[] = entries
    .map(e => ({ e, st: featureState(e, ctx) }))
    .filter(x => x.st !== null && (ctx.isAdmin || x.st === 'ok'))
  const order = norm(q)
    ? searchFeatureEntries(q, pool.map(x => x.e)).map(h => h.e)
    : pool.map(x => x.e)
  const stOf = new Map(pool.map(x => [x.e.id, x.st as string]))
  return order.map(e => {
    const st = stOf.get(e.id) ?? 'ok'
    const stText = STATE_T[st] ?? (e.admin ? '管理員限定' : '')
    return {
      key: e.id, no: e.no, noKey: noKey(e.no), name: e.label, to: e.to, kind: e.kind, kind_t: KIND_LABEL[e.kind],
      desc: e.desc, group: e.group, manual: e.manual, manual_t: e.manual ? '看說明' : '', state: st, state_t: stText,
    }
  })
}
