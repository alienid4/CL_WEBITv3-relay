// 事故檢查「產生指令」（U5 過渡版，2.106.0）：填事故時段 → 一行指令讓同仁貼到主機上跑。戰情室不連線。
// 抽成純函式給 IncidentReport.vue 用，判斷有單元測試（tests/incidentCmd.spec.ts）。

const pad = (n: number) => String(n).padStart(2, '0')
export const ymd = (d: Date) => `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`
const HHMM = /^([01]\d|2[0-3]):[0-5]\d$/

/** 真的日子、而且不是未來（2026-02-30、2026-19-39 擋掉）。 */
export function realDate(s: string, today: string): boolean {
  const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(s)
  if (!m || +m[1] < 2000) return false   // 工具只收 20xx
  const d = new Date(+m[1], +m[2] - 1, +m[3])
  return d.getFullYear() === +m[1] && d.getMonth() === +m[2] - 1 && d.getDate() === +m[3] && s <= today
}

export interface CmdIn { date: string; start: string; end: string; noBase: boolean; os?: 'AIX' | 'LNX' }

/** 不能產生的原因；空字串＝可以。 */
export function cmdError(i: CmdIn, today: string): string {
  if (!realDate(i.date, today)) return '日期不對（不能是未來）'
  if (!!i.start !== !!i.end) return '開始、結束要一起填（或都不填）'
  if (i.start && (!HHMM.test(i.start) || !HHMM.test(i.end))) return '時間要 HH:MM'
  if (i.start && i.start >= i.end) return '結束要晚於開始'
  return ''
}

/** 一行指令；有錯回空字串。參數全部先過白名單，不會帶進任何使用者打的其他字。 */
export function buildCmd(i: CmdIn, today: string): string {
  if (cmdError(i, today)) return ''
  const tool = i.os === 'LNX' ? 'bash linux_check.sh' : 'ksh aix_check.ksh'
  return [tool, i.start && `-s ${i.start} -e ${i.end}`, `-d ${i.date.replace(/-/g, '')}`, i.noBase && '-B']
    .filter(Boolean).join(' ')
}

/** 結束時間離現在不到 10 分鐘（只看今天）：系統錄製檔可能還沒寫齊。 */
export function endTooRecent(i: CmdIn, now: Date): boolean {
  if (!i.end || i.date !== ymd(now) || !HHMM.test(i.end)) return false
  const [h, m] = i.end.split(':').map(Number)
  return (now.getHours() * 60 + now.getMinutes()) - (h * 60 + m) < 10
}

/** 報告裡的時區看得出是台灣時間（+8）嗎。AIX 給 $TZ（Asia/Taipei、CST-8…），Linux 給 date +%Z%z（CST+0800）。 */
export function tzIsTaipei(tz: unknown): boolean {
  return /(\+0800|Taipei|^[A-Z]{3,4}-8(?![0-9]))/i.test(String(tz ?? ''))
}
