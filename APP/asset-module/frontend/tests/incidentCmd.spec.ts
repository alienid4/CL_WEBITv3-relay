/**
 * U5 過渡版（2.106.0）：事故檢查「產生指令」。參數全過白名單，壞日期／壞時間不產生指令（檢核 9）；
 * 盤中預設 -B 由畫面帶入（檢核 4）；結束時間太近要提醒（檢核 14）；時區看不出 +8 要提醒（檢核 14）。
 */
import { describe, expect, it } from 'vitest'
import { buildCmd, cmdError, endTooRecent, realDate, tzIsTaipei } from '../utils/incidentCmd'

const T = '2026-12-11'
const base = { date: '2026-12-10', start: '10:00', end: '10:15', noBase: false }

describe('產生指令', () => {
  it('AIX：時段＋日期，-B 照勾選', () => {
    expect(buildCmd(base, T)).toBe('ksh aix_check.ksh -s 10:00 -e 10:15 -d 20261210')
    expect(buildCmd({ ...base, noBase: true }, T)).toBe('ksh aix_check.ksh -s 10:00 -e 10:15 -d 20261210 -B')
  })
  it('Linux 用 linux_check.sh', () => {
    expect(buildCmd({ ...base, os: 'LNX' }, T)).toMatch(/^bash linux_check\.sh -s 10:00/)
  })
  it('沒填時段＝只帶日期', () => {
    expect(buildCmd({ ...base, start: '', end: '' }, T)).toBe('ksh aix_check.ksh -d 20261210')
  })
  it.each([
    [{ ...base, date: '2026-02-30' }, '日期不對'],
    [{ ...base, date: '2026-12-12' }, '日期不對'],                      // 未來
    [{ ...base, date: '20261210' }, '日期不對'],
    [{ ...base, date: '1999-12-31' }, '日期不對'],
    [{ ...base, end: '' }, '一起填'],
    [{ ...base, start: '24:00' }, 'HH:MM'],
    [{ ...base, start: '10:00; rm -rf /' }, 'HH:MM'],                   // 不可帶進任何別的字
    [{ ...base, start: '10:15', end: '10:00' }, '晚於開始'],
  ])('擋掉不合法輸入 %#', (i, msg) => {
    expect(cmdError(i as any, T)).toContain(msg)
    expect(buildCmd(i as any, T)).toBe('')
  })
  it('realDate 認真日子', () => {
    expect(realDate('2024-02-29', T)).toBe(true)
    expect(realDate('2026-02-29', T)).toBe(false)
  })
})

describe('提醒', () => {
  it('結束時間距現在不到 10 分鐘才提醒，而且只看今天', () => {
    const now = new Date(2026, 11, 11, 10, 20)
    expect(endTooRecent({ ...base, date: '2026-12-11', end: '10:15' }, now)).toBe(true)
    expect(endTooRecent({ ...base, date: '2026-12-11', end: '10:05' }, now)).toBe(false)
    expect(endTooRecent({ ...base, date: '2026-12-10', end: '10:15' }, now)).toBe(false)
  })
  it.each([['Asia/Taipei', true], ['CST-8', true], ['CST+0800', true], ['UTC', false], ['', false], ['CST-80', false], ['EST5EDT', false]])(
    '時區 %s → %s', (tz, ok) => { expect(tzIsTaipei(tz)).toBe(ok) })
})
