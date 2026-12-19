/** 6.2 設備收集共用（U121，2026-12-17）：連線狀況字樣、收集失敗分類、一批收完的結果句。
 *  失敗分類跟後端 device_reach.fail_kind 同一份規則，兩邊都用 tests/fixtures/ssh_fail_kinds.json 釘住（一把尺）。
 *  畫面只寫觀測到的事實（可連／沒回應／回拒絕…），不寫「被防火牆擋」這種結論。 */

export const REACH_LABEL: Record<string, string> = {
  ok: '可連', timeout: '目的埠沒回應', refused: '目的埠回拒絕', unreach: '路由不通', dns: '名稱解析不到', other: '其他錯誤（見原文）',
}
export const NOT_TESTED = '尚未測'
/** 篩選鈕的順序（尚未測放最後） */
export const REACH_ORDER = ['ok', 'timeout', 'refused', 'unreach', 'dns', 'other', 'none'] as const

export const FAIL_LABEL: Record<string, string> = {
  ok: '成功', timeout: '連不到（逾時）', refused: '回拒絕', unreach: '路由不通', dns: '名稱解析不到',
  auth: '帳號或密碼不對', hostkey: '主機金鑰不符', cipher: '加密方式不相容', cmd_timeout: '指令逾時', other: '其他（見原文）',
}
const FAIL_RULES: [string, RegExp][] = [
  ['cipher', /主機金鑰類型談不攏|金鑰交換\/加密演算法不相容/i],
  ['hostkey', /Host key verification failed|主機金鑰/i],
  ['cmd_timeout', /秒沒有完成，已強制中止|收集逾時/i],
  ['other', /SSH 連線中斷/],
  ['timeout', /Connection timed out|timed out/i],
  ['refused', /Connection refused/i],
  ['unreach', /No route to host|Network is unreachable/i],
  ['dns', /Could not resolve hostname/i],
  ['auth', /Permission denied|No supported authentication methods|Authentication failed|認證失敗|帳號或密碼/i],
]

export function failKind(msg: string | null | undefined): string {
  const m = msg ?? ''
  for (const [k, rx] of FAIL_RULES) if (rx.test(m)) return k
  return 'other'
}
export const failLabel = (msg: string | null | undefined) => FAIL_LABEL[failKind(msg)]
/** 連線類失敗用統一字樣；分不出來（指令被拒、解析失敗…）時沿用頁籤自己的分類字（kindLabel），再沒有才寫「其他」 */
export function failText(msg: string | null | undefined, kindLabel?: string | null): string {
  const k = failKind(msg)
  return k === 'other' && kindLabel ? kindLabel : FAIL_LABEL[k]
}

/** 依網址 rc（連線狀況）篩選；沒給＝全部 */
export const byReach = <T>(rows: T[], rc: string) => (rc ? rows.filter((r: any) => reachKey(r) === rc) : rows)

/** 列上「連線狀況」欄的文字：字樣＋（等了幾秒・測的時間）；沒測過＝尚未測 */
export function reachText(r: any): string {
  if (!r?.reach_status) return NOT_TESTED
  const lab = REACH_LABEL[r.reach_status] ?? r.reach_status
  const sec = r.reach_elapsed_s == null ? '' : `${Number(r.reach_elapsed_s).toFixed(1)} 秒`
  const at = r.reach_at ? String(r.reach_at).slice(5, 16) : ''
  const tail = [sec, at].filter(Boolean).join('・')
  return tail ? `${lab}（${tail}）` : lab
}
export const reachKey = (r: any) => (r?.reach_status ? String(r.reach_status) : 'none')
/** V2Table 的 tone：可連＝綠、測過沒連上＝紅、沒測過＝一般文字 */
export const reachTone = (r: any) => (r?.reach_status === 'ok' ? 'dr' : r?.reach_status ? 'bad' : '')

/** 一批收完的結果句：有失敗就不是綠色「收集完成」 */
export function batchSummary(ok: number, fail: number): { text: string; tone: 'success' | 'error' } {
  if (fail > 0) return { text: `完成 ${ok} 台、失敗 ${fail} 台`, tone: 'error' }
  return { text: `收集完成：${ok} 台`, tone: 'success' }
}

/** 收集中等了幾秒的句子（上限由後端清單 API 的 connect_timeout_s 帶來，前端不寫死） */
export function waitText(sec: number, limit: number | null | undefined): string {
  return `已等 ${sec} 秒` + (limit ? `・連上上限 ${limit} 秒` : '')
}
