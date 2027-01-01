// 意見回饋（BUG 回報＋許願池，2.088.0）：頁籤篩選、預設排序、截圖檢查。純函式。
export const FB_TABS = [
  { k: 'all', label: '全部' }, { k: 'mine', label: '我提的' }, { k: 'bug', label: '系統 BUG' },
  { k: 'wish', label: '許願池' }, { k: 'pending', label: '待處理' }, { k: 'done', label: '已處理' },
] as const
export type FbTab = typeof FB_TABS[number]['k']
export const FB_KINDS = [
  { k: 'bug', label: '系統 BUG：功能壞了、數字錯了、畫面出錯' },
  { k: 'wish', label: '系統許願：想要新功能或改善現有功能' },
]
export const FB_MAX_IMAGES = 5
export const FB_MAX_MB = 3

export function fbTabRows<T extends { kind: string; reporter: string; pending: boolean; handled: boolean }>(rows: T[], tab: string, me: string): T[] {
  return rows.filter(r => tab === 'all' || (tab === 'mine' ? r.reporter === me : tab === 'pending' ? r.pending : tab === 'done' ? r.handled : r.kind === tab))
}

/** 許願池預設照「我也要」多→少，同票早提的在前；其他頁籤照編號新→舊。 */
export function fbSorted<T extends { id: number; votes: number }>(rows: T[], tab: string): T[] {
  if (tab !== 'wish') return [...rows].sort((a, b) => b.id - a.id)
  return [...rows].sort((a, b) => (b.votes - a.votes) || (a.id - b.id))
}

/** 貼上／拖放／選檔的截圖：只收 PNG、JPG，每張上限、總張數上限。回傳錯誤訊息或 null。 */
export function fbCheckImage(file: { type: string; size: number }, count: number): string | null {
  if (!/^image\/(png|jpeg)$/.test(file.type)) return '截圖只收 PNG、JPG'
  if (file.size > FB_MAX_MB * 1024 * 1024) return `每張截圖最大 ${FB_MAX_MB} MB`
  if (count >= FB_MAX_IMAGES) return `截圖最多 ${FB_MAX_IMAGES} 張`
  return null
}
