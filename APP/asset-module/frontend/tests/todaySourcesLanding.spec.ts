// U140 X09 守門：首頁「N 個來源沒更新」按鈕上的數字＝點「看哪一個」展開後列出的筆數（匯出也是同一份）。
// 起因：12-20 實測首頁寫「11 個來源沒更新」，點進去 1.5 每日檢查的資料來源頁籤只列 2 個（兩邊是不同的清單）。
// 數字與展開表由 utils/todayFocus.ts 同一組函式算；頁面不准另寫一份。
import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { describe, expect, it } from 'vitest'
import { EXPECTED_SOURCE_STATES, isStaleSource, sourceTableRows, staleSourceCount } from '../utils/todayFocus'

// 照 12-20 首頁實況：15 個來源、4 個正常（含預期的「尚未匯入」）、11 個沒更新
const S = (key: string, label: string, state: string | null, as_of: string | null = null) => ({ key, label, state, as_of })
const SOURCES = [
  S('alert', '告警（WhatsUp）', '資料中斷', '2026-12-20 00:30:41'), S('incident', '事件', null, '2026-12-21 07:21:00'),
  S('assetchg', '資產異動快照', '未收集'), S('track', '追蹤處理', null, '2026-12-21 07:21:00'), S('opening', '開盤尖峰（Aria）', '尚未匯入'),
  S('relay:wug_perf', 'WhatsUp Gold 效能・中繼', '沒收到'), S('relay:unity', '儲存設備（Dell Unity）・中繼', '沒收到'),
  S('relay:cert', '憑證到期探測・中繼', '沒收到'), S('relay:wug_state', 'WhatsUp 告警狀態・中繼', null, '2026-12-20 00:30:00'),
  S('relay:aria_esxi', 'Aria ESXi 主機效能・中繼', '沒收到'), S('relay:aria_vm', 'Aria VM 清單・中繼', '沒收到'),
  S('relay:ad', 'AD 人員名單・中繼', '沒收到'), S('relay:adtime', 'AD 對時・中繼', '沒收到'),
  S('relay:wug_poll', 'WhatsUp 上次輪循・中繼', '沒收到'), S('relay:vmware', 'VMware 每日檢查（vROps）・中繼', '過期', '2026-12-13 07:45:00'),
]

describe('首頁資料來源：按鈕數字＝展開後的筆數', () => {
  it('11 個沒更新：按鈕的 N 與「沒更新」表的列數同一個數字', () => {
    expect(staleSourceCount(SOURCES)).toBe(11)
    expect(sourceTableRows(SOURCES, 'stale')).toHaveLength(staleSourceCount(SOURCES))
    expect(sourceTableRows(SOURCES, 'all')).toHaveLength(SOURCES.length)
  })
  it('預期的狀態（休市、尚未匯入）與正常的都不列進沒更新', () => {
    const keys = sourceTableRows(SOURCES, 'stale').map(r => r.key)
    expect(keys).not.toContain('opening')
    expect(keys).not.toContain('incident')
    for (const st of EXPECTED_SOURCE_STATES) expect(isStaleSource({ state: st })).toBe(false)
  })
  it('項次在篩選前編好：同一個來源在「沒更新」與「全部」兩種看法裡是同一個號碼', () => {
    const all = sourceTableRows(SOURCES, 'all'); const stale = sourceTableRows(SOURCES, 'stale')
    for (const r of stale) expect(all.find(a => a.key === r.key)!.__no).toBe(r.__no)
  })
  it('沒資料的來源最後收到寫「—」，不留白；狀態空的寫「正常」', () => {
    const rows = sourceTableRows(SOURCES, 'all')
    expect(rows.find(r => r.key === 'assetchg')!.at).toBe('—')
    expect(rows.find(r => r.key === 'incident')!.status).toBe('正常')
  })
  it('全部都正常時：0 個沒更新、沒更新表是空的（不會硬湊）', () => {
    const ok = [S('a', 'A', null, '2026-12-21 07:00:00'), S('b', 'B', '休市')]
    expect(staleSourceCount(ok)).toBe(0)
    expect(sourceTableRows(ok, 'stale')).toEqual([])
  })
  it('首頁用的就是這兩支函式，且「看哪一個」不連到別頁', () => {
    const src = readFileSync(resolve(process.cwd(), 'pages/v2/index.vue'), 'utf-8')
    expect(src).toMatch(/sourceTableRows\(allSources\.value, srcMode\.value\)/)
    expect(src).toMatch(/\{\{ staleSourceCount\(allSources\) \}\} 個來源沒更新/)
    expect(src).not.toMatch(/to="\/v2\/dailycheck\?tab=sources"[^>]*>看哪一個/)
  })
})
