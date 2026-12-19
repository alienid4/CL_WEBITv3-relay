// W-B122-FE-R1（2.122.0 出版前檢核）：6.1 納管作業頁的樣式不可有同名規則互相疊加。
// 起因：原本 `.sep { width: 12px }` 是頁籤列裡的空白間隔，2.122.0 又新增一條同名 `.sep { display: inline-flex; margin-left… }`
// 給「另有收集方式」分隔標籤——兩條合併後，標籤被鎖成 12px 寬、六個字折成直的蓋到按鈕，原本的空白也多了 margin。
// 元件測試（jsdom 不排版）驗不到這種錯，所以直接讀原始碼釘住：同一個 style 區塊內，同一個選擇器只能定義一次。
import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { describe, expect, it } from 'vitest'

const SRC = readFileSync(resolve(__dirname, '../pages/v2/onboard.vue'), 'utf-8')

function styleSelectors(src: string): string[] {
  const out: string[] = []
  for (const m of src.matchAll(/<style[^>]*>([\s\S]*?)<\/style>/g)) {
    const css = m[1].replace(/\/\*[\s\S]*?\*\//g, '')
    for (const r of css.matchAll(/([^{}]+)\{[^{}]*\}/g)) {
      for (const s of r[1].split(',')) {
        const sel = s.trim().replace(/\s+/g, ' ')
        if (sel && !sel.startsWith('@')) out.push(sel)
      }
    }
  }
  return out
}

describe('6.1 納管作業頁樣式沒有撞名', () => {
  it('同一個選擇器在 style 區塊內只定義一次', () => {
    const sels = styleSelectors(SRC)
    expect(sels.length).toBeGreaterThan(20)
    const seen = new Map<string, number>()
    for (const s of sels) seen.set(s, (seen.get(s) ?? 0) + 1)
    const dup = [...seen].filter(([, n]) => n > 1).map(([s]) => s)
    expect(dup).toEqual([])
  })

  it('.sep（頁籤列裡的空白間隔）只有一條規則、只設寬度', () => {
    const rules = [...SRC.matchAll(/(^|\n)\s*\.sep\s*\{([^}]*)\}/g)].map(m => m[2].trim())
    expect(rules).toEqual(['width: 12px;'])
  })

  it('「另有收集方式」分隔標籤用自己的 class', () => {
    expect(SRC).toMatch(/class="route-sep" data-test="pend-sep"/)
    expect(SRC).toMatch(/\.route-sep\s*\{[^}]*white-space: nowrap/)
  })
})
