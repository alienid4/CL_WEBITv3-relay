import { describe, expect, it } from 'vitest'
import { MANUAL_SECTIONS } from '../content/manual'
import { MANUAL_QUICK, historyVer, quickSteps, splitHistory, verKey } from '../content/manualQuick'

describe('使用手冊快速步驟（B6：每節預設不超過約 2 個螢幕）', () => {
  it('每一節都有 3～5 步快速步驟，且每步不長', () => {
    for (const s of MANUAL_SECTIONS) {
      const q = MANUAL_QUICK[s.id]
      expect(q, `${s.id} 沒有快速步驟`).toBeTruthy()
      expect(q.length).toBeGreaterThanOrEqual(3)
      expect(q.length).toBeLessThanOrEqual(5)
      for (const t of q) expect(t.length, `${s.id}：${t}`).toBeLessThanOrEqual(60)
    }
  })
  it('沒有對不到章節的快速步驟（改了 id 要跟著改）', () => {
    const ids = new Set(MANUAL_SECTIONS.map(s => s.id))
    for (const k of Object.keys(MANUAL_QUICK)) expect(ids.has(k), k).toBe(true)
  })
  it('快速步驟不含真實網段或公司識別字', () => {
    const banned = [/10\.9\d\./, new RegExp('cat' + 'hay', 'i'), new RegExp('國' + '泰'), new RegExp('secan' + 'sible', 'i')]
    for (const t of Object.values(MANUAL_QUICK).flat()) for (const b of banned) expect(t).not.toMatch(b)
  })
  it('沒登記的節退回完整步驟前 5 步', () => {
    expect(quickSteps('nope', ['a', 'b', 'c', 'd', 'e', 'f'])).toEqual(['a', 'b', 'c', 'd', 'e'])
  })
})

describe('更新歷程抽取', () => {
  it('開頭就寫版本的句子算更新歷程', () => {
    expect(historyVer('1.6 到期預警（2.079.0）：三種到期合成一份清單')).toBe('2.079.0')
    expect(historyVer('2.074.0 起，作業系統 EOS 一律用主機頁的作業系統')).toBe('2.074.0')
    expect(historyVer('訊息格式（2.060.x）：每一則第一行')).toBe('2.060.x')
  })
  it('操作句後段順帶提到版本的，留在原處', () => {
    expect(historyVer('匯入屬於不可逆操作，執行前先確認有備份。「清空盤點資料」已下架（2.051.0）')).toBeNull()
    expect(historyVer('點選單裡的「1.1 今日概況」。')).toBeNull()
  })
  it('分堆不掉句子、順序不變', () => {
    for (const s of MANUAL_SECTIONS) {
      const r = splitHistory(s.steps, 'steps')
      expect(r.keep.length + r.history.length).toBe(s.steps.length)
      expect(r.keep.length, `${s.id} 抽完沒剩操作步驟`).toBeGreaterThan(0)
    }
  })
  it('現有手冊至少抽出 10 筆更新歷程（2.079.0 那幾句不再混在操作步驟）', () => {
    const all = MANUAL_SECTIONS.flatMap(s => [...splitHistory(s.steps, 'steps').history, ...splitHistory(s.notes, 'notes').history])
    expect(all.length).toBeGreaterThanOrEqual(10)
    const daily = MANUAL_SECTIONS.find(s => s.id === 'daily')!
    expect(splitHistory(daily.steps, 'steps').keep.join('|')).not.toContain('（2.079.0）')
  })
  it('版本排序鍵：2.066.29 > 2.066.17 > 2.060.x', () => {
    expect(verKey('2.066.29') > verKey('2.066.17')).toBe(true)
    expect(verKey('2.066.17') > verKey('2.060.x')).toBe(true)
  })
})
