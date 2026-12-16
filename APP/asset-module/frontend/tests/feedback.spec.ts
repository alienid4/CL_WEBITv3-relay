// 意見回饋（2.088.0）：頁籤篩選、許願池排序、截圖檢查（假資料）
import { describe, expect, it } from 'vitest'
import { fbCheckImage, fbSorted, fbTabRows } from '../utils/feedback'

const rows = [
  { id: 1, kind: 'bug', reporter: 'amy', pending: true, handled: false, votes: 1 },
  { id: 2, kind: 'wish', reporter: 'bob', pending: false, handled: true, votes: 3 },
  { id: 3, kind: 'wish', reporter: 'amy', pending: true, handled: false, votes: 3 },
  { id: 4, kind: 'wish', reporter: 'cat', pending: true, handled: false, votes: 5 },
]

describe('意見回饋', () => {
  it('頁籤：我提的、待處理、已處理、類型', () => {
    expect(fbTabRows(rows, 'mine', 'amy').map(r => r.id)).toEqual([1, 3])
    expect(fbTabRows(rows, 'pending', 'amy').map(r => r.id)).toEqual([1, 3, 4])
    expect(fbTabRows(rows, 'done', 'amy').map(r => r.id)).toEqual([2])
    expect(fbTabRows(rows, 'bug', 'amy').map(r => r.id)).toEqual([1])
    expect(fbTabRows(rows, 'all', 'amy')).toHaveLength(4)
  })
  it('許願池照我也要多到少、同票早提的在前；其他頁籤新到舊', () => {
    expect(fbSorted(fbTabRows(rows, 'wish', ''), 'wish').map(r => r.id)).toEqual([4, 2, 3])
    expect(fbSorted(rows, 'all').map(r => r.id)).toEqual([4, 3, 2, 1])
  })
  it('截圖只收 PNG、JPG，大小與張數有上限', () => {
    expect(fbCheckImage({ type: 'image/png', size: 100 }, 0)).toBeNull()
    expect(fbCheckImage({ type: 'image/gif', size: 100 }, 0)).toContain('PNG')
    expect(fbCheckImage({ type: 'image/jpeg', size: 4 * 1024 * 1024 }, 0)).toContain('MB')
    expect(fbCheckImage({ type: 'image/png', size: 1 }, 5)).toContain('5 張')
  })
})
